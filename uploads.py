"""Secure image upload validation using extension and magic-byte inspection."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from werkzeug.utils import secure_filename

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MB per image


def _detect_image_extension(header: bytes) -> str | None:
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp"
    return None


def save_uploaded_image(file_storage: Any, subdir: str, upload_root: str) -> str | None:
    """Validate and save an uploaded image safely, returning its /static/uploads/... URL."""
    if file_storage is None or not getattr(file_storage, "filename", ""):
        return None

    safe_name = secure_filename(file_storage.filename)
    if "." not in safe_name:
        raise ValueError("Uploaded image must have a valid file extension (.png, .jpg, .webp, .gif).")
    ext = safe_name.rsplit(".", 1)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Unsupported image format. Allowed: PNG, JPG, JPEG, WEBP, GIF.")

    raw_bytes = file_storage.read(MAX_IMAGE_BYTES + 1)
    if not raw_bytes:
        raise ValueError("Uploaded image file is empty.")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("Uploaded image exceeds the 2 MB maximum file size.")

    detected = _detect_image_extension(raw_bytes[:16])
    if detected is None:
        raise ValueError("Uploaded file content is not a valid PNG, JPEG, WEBP, or GIF image.")

    clean_subdir = secure_filename(subdir) or "general"
    target_dir = Path(upload_root) / clean_subdir
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = f"{uuid.uuid4().hex}.{detected}"
    target_path = target_dir / filename
    target_path.write_bytes(raw_bytes)

    default_static_uploads = (
        Path(__file__).resolve().parent.parent / "static" / "uploads"
    ).resolve()
    if Path(upload_root).resolve() == default_static_uploads:
        return f"/static/uploads/{clean_subdir}/{filename}"
    return f"/uploads/{clean_subdir}/{filename}"
