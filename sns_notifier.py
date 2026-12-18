"""Configurable Amazon SNS order notification publisher with failure handling."""

from __future__ import annotations

import logging
from typing import Any, Callable, Mapping

from botocore.exceptions import BotoCoreError, ClientError

from app.aws.clients import create_sns_client
from app.repositories.base import utc_now_iso
from app.utils.validators import SNS_NOTIFICATION_STATUSES

logger = logging.getLogger(__name__)

_EVENT_TITLES: dict[str, str] = {
    "Placed": "Order Placed",
    "Pending": "Order Placed",
    "Confirmed": "Order Confirmed",
    "Ready for Pickup": "Order Ready for Pickup",
    "Out for Delivery": "Order Dispatched",
    "Delivered": "Order Delivered",
    "Cancelled": "Order Cancelled",
    "Refunded": "Order Refunded",
}


class SNSNotifier:
    """Publishes lifecycle order notifications to Amazon SNS safely."""

    def __init__(
        self,
        *,
        enabled: bool,
        topic_arn: str,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.topic_arn = topic_arn.strip()
        self._client_factory = client_factory
        self._client: Any | None = None

    def __call__(self, order: Mapping[str, Any], status: str) -> dict[str, Any]:
        return self.notify(order, status)

    def _get_client(self) -> Any:
        if self._client is None:
            if self._client_factory is None:
                raise RuntimeError("SNS client factory is not configured.")
            self._client = self._client_factory()
        return self._client

    @staticmethod
    def build_message(order: Mapping[str, Any], status: str) -> tuple[str, str]:
        """Format a clear subject and body for customer/ops SNS subscribers."""
        order_ref = str(order.get("order_id", ""))[:8].upper()
        event_title = _EVENT_TITLES.get(status, f"Order {status}")
        subject = f"Savorya {event_title} (#{order_ref})"[:100]

        body_lines = [
            f"Event: {event_title} ({status})",
            f"Order ID: {order.get('order_id', '')}",
            f"Restaurant: {order.get('restaurant_name', '')}",
            f"Customer: {order.get('customer_name', '')} ({order.get('customer_phone', '')})",
            f"Delivery Address: {order.get('delivery_address', '')}",
            f"Order Total: ${float(order.get('total_amount', 0.0)):.2f}",
        ]
        return subject, "\n".join(body_lines)

    def notify(self, order: Mapping[str, Any], status: str) -> dict[str, Any]:
        """Attempt SNS publication for key lifecycle statuses without throwing on AWS error."""
        now = utc_now_iso()
        if status not in SNS_NOTIFICATION_STATUSES:
            return {
                "event": status,
                "provider": "aws_sns" if self.enabled else "disabled",
                "status": "ignored",
                "detail": f"Status '{status}' is not configured for SNS broadcast.",
                "timestamp": now,
            }

        if not self.enabled:
            return {
                "event": status,
                "provider": "disabled",
                "status": "skipped",
                "detail": "SNS notifications disabled (SNS_ENABLED=false).",
                "timestamp": now,
            }

        if not self.topic_arn:
            logger.warning(
                "SNS_ENABLED is true but SNS_TOPIC_ARN is missing; skipped %s notification for order %s.",
                status,
                order.get("order_id"),
            )
            return {
                "event": status,
                "provider": "aws_sns",
                "status": "misconfigured",
                "detail": "SNS_ENABLED is true but SNS_TOPIC_ARN is empty.",
                "timestamp": now,
            }

        subject, message = self.build_message(order, status)
        try:
            client = self._get_client()
            response = client.publish(
                TopicArn=self.topic_arn,
                Subject=subject,
                Message=message,
                MessageAttributes={
                    "order_status": {"DataType": "String", "StringValue": status},
                    "order_id": {
                        "DataType": "String",
                        "StringValue": str(order.get("order_id", "")),
                    },
                    "restaurant_id": {
                        "DataType": "String",
                        "StringValue": str(order.get("restaurant_id", "")),
                    },
                },
            )
            message_id = response.get("MessageId", "")
            logger.info(
                "Published SNS notification for order %s (%s), MessageId=%s",
                order.get("order_id"),
                status,
                message_id,
            )
            return {
                "event": status,
                "provider": "aws_sns",
                "status": "sent",
                "message_id": message_id,
                "detail": f"Published to SNS topic (MessageId: {message_id}).",
                "timestamp": now,
            }
        except (ClientError, BotoCoreError, Exception) as exc:
            logger.exception(
                "Failed to publish SNS notification for order %s (%s): %s",
                order.get("order_id"),
                status,
                exc,
            )
            return {
                "event": status,
                "provider": "aws_sns",
                "status": "failed",
                "detail": f"SNS publish error: {exc}",
                "timestamp": now,
            }


def create_order_notifier(config: Mapping[str, Any]) -> Callable[[Mapping[str, Any], str], dict[str, Any]]:
    """Build the configured order notification callback for Flask extensions."""
    notifier = SNSNotifier(
        enabled=bool(config.get("SNS_ENABLED", False)),
        topic_arn=str(config.get("SNS_TOPIC_ARN", "")),
        client_factory=lambda: create_sns_client(config),
    )
    return notifier.notify
