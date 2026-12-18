"""Idempotent sample catalog seeding and first-deployment platform initialization."""

from __future__ import annotations

import logging
import os
from typing import Any, Mapping

from werkzeug.security import generate_password_hash

from app.repositories.base import RepositoryContainer, utc_now_iso
from app.services.settings_service import (
    CATEGORIES_SETTING_KEY,
    PRICING_SETTING_KEY,
    get_food_categories,
)
from app.utils.validators import FOOD_CATEGORIES, SOUTH_INDIAN_CATEGORIES

_logger = logging.getLogger(__name__)

SAMPLE_RESTAURANTS: list[dict[str, Any]] = [
    {
        "name": "Forno & Basil",
        "cuisine": "Pizza",
        "description": "Wood-fired Neapolitan pizzas crafted with 48-hour fermented sourdough and imported mozzarella.",
        "image_url": "https://images.unsplash.com/photo-1513104890138-7c749659a591?auto=format&fit=crop&w=900&q=80",
        "address": "410 Mercer St, Downtown",
        "phone": "+1 555-0110",
        "delivery_time_mins": 22,
        "rating": 4.9,
        "items": [
            {
                "name": "Margherita Classica",
                "category": "Pizza",
                "description": "San Marzano tomato sauce, fior di latte mozzarella, fresh sweet basil, and extra-virgin olive oil.",
                "price": 15.50,
                "image_url": "https://images.unsplash.com/photo-1574071318508-1cdbab80d002?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Truffle Mushroom Bianca",
                "category": "Pizza",
                "description": "Roasted cremini mushrooms, white truffle cream, caramelized shallots, and aged parmesan.",
                "price": 18.25,
                "image_url": "https://images.unsplash.com/photo-1565299624946-b28f40a0ae38?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Spicy Diavola Pepperoni",
                "category": "Pizza",
                "description": "Crispy cup-and-char pepperoni, Calabrian chili oil, smoked provolone, and wild oregano.",
                "price": 17.75,
                "image_url": "https://images.unsplash.com/photo-1628840042765-356cda07504e?auto=format&fit=crop&w=800&q=80",
                "is_veg": False,
            },
            {
                "name": "Garlic Rosemary Knots",
                "category": "Sides",
                "description": "Warm oven-baked dough knots brushed with roasted garlic herb butter and marinara dip.",
                "price": 7.50,
                "image_url": "https://images.unsplash.com/photo-1573140401552-3fab0b24306f?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Iron Grill Smashhouse",
        "cuisine": "Burgers",
        "description": "Double-seared dry-aged smash burgers on toasted brioche with house pickles and hand-cut fries.",
        "image_url": "https://images.unsplash.com/photo-1550547660-d9450f859349?auto=format&fit=crop&w=900&q=80",
        "address": "88 Foundry Lane, Midtown",
        "phone": "+1 555-0124",
        "delivery_time_mins": 20,
        "rating": 4.8,
        "items": [
            {
                "name": "Double Truffle Smash",
                "category": "Burgers",
                "description": "Two lacy-edged beef patties, aged cheddar, black truffle aioli, and crispy shallots.",
                "price": 14.99,
                "image_url": "https://images.unsplash.com/photo-1568901346375-23c9450c58cd?auto=format&fit=crop&w=800&q=80",
                "is_veg": False,
            },
            {
                "name": "Crispy Plant-Based Deluxe",
                "category": "Burgers",
                "description": "Chargrilled plant patty, avocado smash, pickled red onions, and smoky chipotle glaze.",
                "price": 13.75,
                "image_url": "https://images.unsplash.com/photo-1520072959219-c595dc870360?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Parmesan Herb Fries",
                "category": "Sides",
                "description": "Twice-fried Idaho potatoes tossed in grated aged parmesan, parsley, and sea salt.",
                "price": 5.99,
                "image_url": "https://images.unsplash.com/photo-1573080496219-bb080dd4f877?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Salted Caramel Shake",
                "category": "Beverages",
                "description": "Thick hand-spun vanilla bean custard blended with sea-salted burnt caramel.",
                "price": 6.50,
                "image_url": "https://images.unsplash.com/photo-1572490122747-3968b75cc699?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Saffron & Tandoor",
        "cuisine": "Indian",
        "description": "Contemporary regional Indian kitchen featuring slow-simmered curries, charcoal tikkas, and flaky naan.",
        "image_url": "https://images.unsplash.com/photo-1585937421612-70a008356fbe?auto=format&fit=crop&w=900&q=80",
        "address": "214 Spicewood Blvd, West End",
        "phone": "+1 555-0136",
        "delivery_time_mins": 28,
        "rating": 4.9,
        "items": [
            {
                "name": "Smoked Butter Chicken",
                "category": "Indian",
                "description": "Chargrilled chicken thighs folded into velvety spiced tomato fenugreek cream sauce with basmati rice.",
                "price": 16.95,
                "image_url": "https://images.unsplash.com/photo-1603894584373-5ac82b2ae398?auto=format&fit=crop&w=800&q=80",
                "is_veg": False,
            },
            {
                "name": "Paneer Tikka Masala Bowl",
                "category": "Indian",
                "description": "Tandoor-roasted cottage cheese cubes simmered in aromatic spiced masala with saffron pulao.",
                "price": 15.50,
                "image_url": "https://images.unsplash.com/photo-1631452180519-c014fe946bc7?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Garlic Butter Naan Duo",
                "category": "Sides",
                "description": "Hand-stretched clay-oven flatbreads glazed with charred garlic butter and cilantro.",
                "price": 4.95,
                "image_url": "https://images.unsplash.com/photo-1626074353765-517a681e40be?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Alphonso Mango Lassi",
                "category": "Beverages",
                "description": "Chilled whipped yogurt smoothie infused with sweet Alphonso mango puree and green cardamom.",
                "price": 5.25,
                "image_url": "https://images.unsplash.com/photo-1527661591475-527312dd65f5?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Kuro Ramen & Bao",
        "cuisine": "Asian",
        "description": "18-hour tonkotsu broths, pillowy steamed bao buns, and wok-tossed street noodles.",
        "image_url": "https://images.unsplash.com/photo-1569718212165-3a8278d5f624?auto=format&fit=crop&w=900&q=80",
        "address": "19 Lantern Way, Arts District",
        "phone": "+1 555-0149",
        "delivery_time_mins": 26,
        "rating": 4.7,
        "items": [
            {
                "name": "Black Garlic Tonkotsu Ramen",
                "category": "Asian",
                "description": "Rich pork bone broth, charred chashu, ajitama soft egg, scallions, and black garlic oil.",
                "price": 16.50,
                "image_url": "https://images.unsplash.com/photo-1557872943-16a5ac26437e?auto=format&fit=crop&w=800&q=80",
                "is_veg": False,
            },
            {
                "name": "Crispy Shiitake Miso Ramen",
                "category": "Asian",
                "description": "Umami red-and-white miso broth with roasted shiitake, bok choy, sesame corn, and nori.",
                "price": 15.25,
                "image_url": "https://images.unsplash.com/photo-1617093727343-374698b1b08d?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Gochujang Crispy Tofu Bao",
                "category": "Sides",
                "description": "Two fluffy lotus-leaf steamed buns stuffed with sweet-spicy crispy tofu and pickled slaw.",
                "price": 9.50,
                "image_url": "https://images.unsplash.com/photo-1563245372-f21724e3856d?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Yuzu Sparkling Matcha",
                "category": "Beverages",
                "description": "Ceremonial-grade iced matcha layered over sparkling citrus yuzu tonic.",
                "price": 5.75,
                "image_url": "https://images.unsplash.com/photo-1515823064-d6e0c04616a7?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Verdant Harvest Kitchen",
        "cuisine": "Healthy Bowls",
        "description": "Seasonal nutrient-dense grain bowls, herb-grilled proteins, and cold-pressed juices.",
        "image_url": "https://images.unsplash.com/photo-1512621776951-a57141f2eefd?auto=format&fit=crop&w=900&q=80",
        "address": "305 Greenway Plaza, Uptown",
        "phone": "+1 555-0162",
        "delivery_time_mins": 18,
        "rating": 4.8,
        "items": [
            {
                "name": "Mediterranean Falafel Bowl",
                "category": "Healthy Bowls",
                "description": "Herbed chickpea falafel, tri-color quinoa, roasted zucchini, hummus, and lemon tahini drizzle.",
                "price": 13.95,
                "image_url": "https://images.unsplash.com/photo-1546069901-ba9599a7e63c?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Miso Glazed Salmon Bowl",
                "category": "Healthy Bowls",
                "description": "Wild roasted salmon fillet, forbidden black rice, edamame, avocado, and ginger sesame dressing.",
                "price": 17.50,
                "image_url": "https://images.unsplash.com/photo-1467003909585-2f8a72700288?auto=format&fit=crop&w=800&q=80",
                "is_veg": False,
            },
            {
                "name": "Berry Chia Parfait",
                "category": "Desserts",
                "description": "Coconut-vanilla chia pudding layered with macerated blackberries and toasted almond granola.",
                "price": 7.25,
                "image_url": "https://images.unsplash.com/photo-1488477181946-6428a0291777?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Velvet Crumb Patisserie",
        "cuisine": "Desserts",
        "description": "Small-batch pastries, warm molten desserts, and artisanal specialty coffee drinks.",
        "image_url": "https://images.unsplash.com/photo-1551024601-bec78aea704b?auto=format&fit=crop&w=900&q=80",
        "address": "72 Rosemont Row, Harbor",
        "phone": "+1 555-0177",
        "delivery_time_mins": 20,
        "rating": 4.9,
        "items": [
            {
                "name": "Belgian Dark Chocolate Fondant",
                "category": "Desserts",
                "description": "Warm 70% dark chocolate lava cake dusted with cacao nibs and vanilla bean crème.",
                "price": 9.95,
                "image_url": "https://images.unsplash.com/photo-1624353365286-3f8d62daad51?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Pistachio Rose Tiramisu",
                "category": "Desserts",
                "description": "Espresso-soaked savoiardi layered with whipped mascarpone and roasted Bronte pistachios.",
                "price": 10.50,
                "image_url": "https://images.unsplash.com/photo-1571877227200-a0d98ea607e9?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
            {
                "name": "Iced Madagascar Vanilla Latte",
                "category": "Beverages",
                "description": "Double ristretto espresso poured over cold oat milk and house-steeped vanilla syrup.",
                "price": 5.50,
                "image_url": "https://images.unsplash.com/photo-1461023058943-07fcbe16d735?auto=format&fit=crop&w=800&q=80",
                "is_veg": True,
            },
        ],
    },
]

SOUTH_INDIAN_RESTAURANTS: list[dict[str, Any]] = [
    {
        "name": "Dakshin Tiffin Express",
        "cuisine": "South Indian",
        "currency": "INR",
        "description": "Authentic stone-ground dosa batters, fluffy steamed idlis, crisp medu vadas, and hot tiffin sambar crafted fresh every morning.",
        "image_url": "/static/img/south_indian/masala_dosa.jpg",
        "address": "18 Tank Bund Rd, Madhapur, Hyderabad",
        "phone": "+91 40-4812-3100",
        "delivery_time_mins": 22,
        "rating": 4.9,
        "items": [
            {
                "name": "Idli",
                "category": "Breakfast & Tiffins",
                "description": "Three pillowy steamed rice-lentil cakes served with piping hot tiffin sambar, fresh coconut chutney, and tomato-ginger chutney.",
                "price": 65.00,
                "prep_time_mins": 12,
                "is_featured": True,
                "image_url": "/static/img/south_indian/idli_vada.jpg",
                "is_veg": True,
            },
            {
                "name": "Masala Dosa",
                "category": "Breakfast & Tiffins",
                "description": "Golden crispy fermented crepe filled with tempered potato-onion masala, served with drumstick sambar and two chutneys.",
                "price": 120.00,
                "prep_time_mins": 15,
                "is_featured": True,
                "image_url": "/static/img/south_indian/masala_dosa.jpg",
                "is_veg": True,
            },
            {
                "name": "Plain Dosa",
                "category": "Breakfast & Tiffins",
                "description": "Paper-crisp fermented rice and urad dal dosa roasted in pure cow ghee, served with sambar and coconut chutney.",
                "price": 90.00,
                "prep_time_mins": 12,
                "image_url": "/static/img/south_indian/masala_dosa.jpg",
                "is_veg": True,
            },
            {
                "name": "Pesarattu",
                "category": "Breakfast & Tiffins",
                "description": "Classic Andhra whole green moong gram crepe topped with cumin, green chilies, and finely chopped onions with allam chutney.",
                "price": 115.00,
                "prep_time_mins": 16,
                "image_url": "/static/img/south_indian/pesarattu_pongal.jpg",
                "is_veg": True,
            },
            {
                "name": "Upma",
                "category": "Breakfast & Tiffins",
                "description": "Warm roasted Bombay rava semolina tempered with mustard seeds, roasted cashews, ginger, and curry leaves.",
                "price": 75.00,
                "prep_time_mins": 14,
                "image_url": "/static/img/south_indian/pesarattu_pongal.jpg",
                "is_veg": True,
            },
            {
                "name": "Pongal",
                "category": "Breakfast & Tiffins",
                "description": "Comforting moong dal and rice khichdi tempered with crushed black pepper, cumin, curry leaves, and golden ghee cashews.",
                "price": 95.00,
                "prep_time_mins": 15,
                "image_url": "/static/img/south_indian/pesarattu_pongal.jpg",
                "is_veg": True,
            },
            {
                "name": "Mysore Bonda",
                "category": "Breakfast & Tiffins",
                "description": "Light, crisp-crusted yogurt and spiced batter dumplings seasoned with crushed pepper and paired with peanut chutney.",
                "price": 80.00,
                "prep_time_mins": 14,
                "image_url": "/static/img/south_indian/punugulu_bonda.jpg",
                "is_veg": True,
            },
            {
                "name": "Medu Vada",
                "category": "Breakfast & Tiffins",
                "description": "Crisp golden urad dal lentil doughnuts spiced with black pepper and curry leaves, served with hot sambar and coconut chutney.",
                "price": 85.00,
                "prep_time_mins": 14,
                "image_url": "/static/img/south_indian/idli_vada.jpg",
                "is_veg": True,
            },
            {
                "name": "Punugulu",
                "category": "Breakfast & Tiffins",
                "description": "Vijayawada breakfast-favorite crisp fermented batter fritters tempered with cumin, paired with spicy peanut and tomato chutneys.",
                "price": 75.00,
                "prep_time_mins": 12,
                "image_url": "/static/img/south_indian/punugulu_bonda.jpg",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Godavari & Rayalaseema Kitchen",
        "cuisine": "Andhra",
        "currency": "INR",
        "description": "Bold Guntur chilies, tangy gongura curries, traditional Andhra banana-leaf meals, and wholesome Rayalaseema millet classics.",
        "image_url": "/static/img/south_indian/andhra_meals.jpg",
        "address": "45 Jubilee Hills Checkpost, Hyderabad",
        "phone": "+91 40-4812-3200",
        "delivery_time_mins": 30,
        "rating": 4.9,
        "items": [
            {
                "name": "Andhra Meals",
                "category": "Andhra Specials",
                "description": "Traditional Andhra feast with steamed rice, ghee mudda pappu, gutti vankaya, pappu charu, gongura pachadi, curd, and crisp appadam.",
                "price": 240.00,
                "prep_time_mins": 22,
                "is_featured": True,
                "image_url": "/static/img/south_indian/andhra_meals.jpg",
                "is_veg": True,
            },
            {
                "name": "Rayalaseema Ragi Sangati",
                "category": "Andhra Specials",
                "description": "Authentic Rayalaseema finger-millet and rice balls finished with melted ghee, served with spicy peanut pachadi and pappu charu.",
                "price": 210.00,
                "prep_time_mins": 24,
                "image_url": "/static/img/south_indian/ragi_sangati_mudde.jpg",
                "is_veg": True,
            },
            {
                "name": "Gongura Chicken",
                "category": "Andhra Specials",
                "description": "Signature fiery Guntur chicken cooked with tangy fresh red sorrel (gongura) leaves, garlic, and freshly ground chili spices.",
                "price": 310.00,
                "prep_time_mins": 28,
                "is_featured": True,
                "image_url": "/static/img/south_indian/gongura_chicken.jpg",
                "is_veg": False,
            },
            {
                "name": "Andhra Chicken Curry",
                "category": "Andhra Specials",
                "description": "Coastal homestyle kodi kura slow-simmered with stone-ground coriander, green chilies, poppy seeds, and crisp curry leaves.",
                "price": 285.00,
                "prep_time_mins": 26,
                "image_url": "/static/img/south_indian/gongura_chicken.jpg",
                "is_veg": False,
            },
            {
                "name": "Gutti Vankaya",
                "category": "Andhra Specials",
                "description": "Baby purple brinjals stuffed with roasted peanut, sesame, desiccated coconut, and tangy tamarind spice paste.",
                "price": 195.00,
                "prep_time_mins": 25,
                "image_url": "/static/img/south_indian/andhra_meals.jpg",
                "is_veg": True,
            },
            {
                "name": "Pappu Charu",
                "category": "Andhra Specials",
                "description": "Comforting velvety toor dal stew simmered with tart tamarind pulp, shallots, drumsticks, and aromatic garlic-ghee tempering.",
                "price": 145.00,
                "prep_time_mins": 18,
                "image_url": "/static/img/south_indian/andhra_meals.jpg",
                "is_veg": True,
            },
            {
                "name": "Pulihora",
                "category": "Andhra Specials",
                "description": "Temple-style Andhra tamarind rice tempered with roasted peanuts, chana dal, dried red chilies, hing, and crisp curry leaves.",
                "price": 135.00,
                "prep_time_mins": 16,
                "image_url": "/static/img/south_indian/south_indian_rice.jpg",
                "is_veg": True,
            },
            {
                "name": "Ulavacharu",
                "category": "Andhra Specials",
                "description": "Slow-reduced Krishna-district horse gram broth infused with tamarind, cumin, and curry leaves, served alongside steamed rice and cream.",
                "price": 175.00,
                "prep_time_mins": 22,
                "image_url": "/static/img/south_indian/ragi_sangati_mudde.jpg",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Nizam & Deccan Biryani House",
        "cuisine": "Biryani",
        "currency": "INR",
        "description": "Copper-handi saffron dum biryanis, coastal fry-piece spice biryanis, and royal Deccan desserts prepared to order.",
        "image_url": "/static/img/south_indian/hyderabadi_biryani.jpg",
        "address": "102 Banjara Hills Rd No. 12, Hyderabad",
        "phone": "+91 40-4812-3300",
        "delivery_time_mins": 32,
        "rating": 4.9,
        "items": [
            {
                "name": "Hyderabadi Chicken Biryani",
                "category": "Biryani",
                "description": "Kacchi dum basmati rice layered with saffron-marinated chicken, fried birista, fresh mint, and ghee, served with mirchi salan and raita.",
                "price": 320.00,
                "prep_time_mins": 30,
                "is_featured": True,
                "image_url": "/static/img/south_indian/hyderabadi_biryani.jpg",
                "is_veg": False,
            },
            {
                "name": "Andhra Chicken Biryani",
                "category": "Biryani",
                "description": "Bold spicy coastal Andhra fry-piece biryani layered with crisp masala chicken, green chilies, cashews, and fragrant rice.",
                "price": 335.00,
                "prep_time_mins": 30,
                "image_url": "/static/img/south_indian/hyderabadi_biryani.jpg",
                "is_veg": False,
            },
            {
                "name": "Mutton Biryani",
                "category": "Biryani",
                "description": "Slow-braised succulent goat cuts sealed in a copper lagan with saffron basmati, caramelized onions, and burani raita.",
                "price": 410.00,
                "prep_time_mins": 35,
                "image_url": "/static/img/south_indian/hyderabadi_biryani.jpg",
                "is_veg": False,
            },
            {
                "name": "Egg Biryani",
                "category": "Biryani",
                "description": "Spiced pan-seared masala eggs steamed with aromatic saffron basmati dum rice, fried shallots, and tangy gravy.",
                "price": 230.00,
                "prep_time_mins": 24,
                "image_url": "/static/img/south_indian/egg_veg_biryani.jpg",
                "is_veg": False,
            },
            {
                "name": "Veg Biryani",
                "category": "Biryani",
                "description": "Seasonal vegetables, paneer cubes, green peas, and roasted cashews slow-cooked under dum with fragrant basmati and raita.",
                "price": 220.00,
                "prep_time_mins": 24,
                "image_url": "/static/img/south_indian/egg_veg_biryani.jpg",
                "is_veg": True,
            },
            {
                "name": "Double Ka Meetha",
                "category": "Desserts",
                "description": "Royal Hyderabadi saffron-cardamom milk bread pudding crafted in pure ghee and garnished with toasted almonds and pistachios.",
                "price": 130.00,
                "prep_time_mins": 15,
                "image_url": "/static/img/south_indian/double_ka_meetha.jpg",
                "is_veg": True,
            },
            {
                "name": "Pootharekulu",
                "category": "Desserts",
                "description": "Handcrafted Atreyapuram paper-thin rice-starch wafer rolls layered with organic jaggery, pure ghee, and crushed dry fruits.",
                "price": 150.00,
                "prep_time_mins": 10,
                "image_url": "/static/img/south_indian/pootharekulu.jpg",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Madras & Coastal Curry House",
        "cuisine": "Tamil & Kerala",
        "currency": "INR",
        "description": "Heritage Karaikudi pepper roasts, Madurai tawa kothu parottas, flaky Malabar parottas, lacy appams, and coastal curries.",
        "image_url": "/static/img/south_indian/parotta_appam_puttu.jpg",
        "address": "77 Cathedral Rd, Gopalapuram, Chennai",
        "phone": "+91 44-4201-5400",
        "delivery_time_mins": 28,
        "rating": 4.8,
        "items": [
            {
                "name": "Chettinad Chicken",
                "category": "Tamil Nadu Specials",
                "description": "Karaikudi pepper chicken roasted in freshly ground kalpasi, star anise, black peppercorns, shallots, and fragrant curry leaves.",
                "price": 295.00,
                "prep_time_mins": 26,
                "is_featured": True,
                "image_url": "/static/img/south_indian/gongura_chicken.jpg",
                "is_veg": False,
            },
            {
                "name": "Sambar Idli",
                "category": "Tamil Nadu Specials",
                "description": "Steamed Madurai soft idlis immersed in hot spiced lentil drumstick sambar with a generous drizzle of melted ghee.",
                "price": 95.00,
                "prep_time_mins": 12,
                "image_url": "/static/img/south_indian/idli_vada.jpg",
                "is_veg": True,
            },
            {
                "name": "Kothu Parotta",
                "category": "Tamil Nadu Specials",
                "description": "Flaky layered parotta minced on an iron tawa with spiced egg, sautéed onions, curry leaves, and rich pepper salna.",
                "price": 220.00,
                "prep_time_mins": 20,
                "image_url": "/static/img/south_indian/parotta_appam_puttu.jpg",
                "is_veg": False,
            },
            {
                "name": "Pongal",
                "category": "Tamil Nadu Specials",
                "description": "Classic Tamil temple Ven Pongal enriched with pure cow ghee, black peppercorns, and roasted cashews with brinjal gothsu.",
                "price": 105.00,
                "prep_time_mins": 15,
                "image_url": "/static/img/south_indian/pesarattu_pongal.jpg",
                "is_veg": True,
            },
            {
                "name": "Kerala Parotta",
                "category": "Kerala Specials",
                "description": "Two flaky, multi-layered hand-spun Malabar parottas crisp outside and soft inside, paired with aromatic veg salna.",
                "price": 95.00,
                "prep_time_mins": 15,
                "image_url": "/static/img/south_indian/parotta_appam_puttu.jpg",
                "is_veg": True,
            },
            {
                "name": "Appam",
                "category": "Kerala Specials",
                "description": "Two fermented rice-and-coconut-milk hoppers with pillowy centers and lacy edges, served with coconut vegetable stew.",
                "price": 120.00,
                "prep_time_mins": 16,
                "image_url": "/static/img/south_indian/parotta_appam_puttu.jpg",
                "is_veg": True,
            },
            {
                "name": "Puttu",
                "category": "Kerala Specials",
                "description": "Traditional steamed rice-flour and grated coconut logs served hot with hearty spiced black chickpea kadala curry.",
                "price": 115.00,
                "prep_time_mins": 16,
                "image_url": "/static/img/south_indian/parotta_appam_puttu.jpg",
                "is_veg": True,
            },
            {
                "name": "Kerala Fish Curry",
                "category": "Kerala Specials",
                "description": "Earthen-pot Malabar fish curry simmered with smoky kudampuli (kokum), Kashmiri red chili, fenugreek, and coconut oil.",
                "price": 340.00,
                "prep_time_mins": 28,
                "is_featured": True,
                "image_url": "/static/img/south_indian/kerala_fish_curry.jpg",
                "is_veg": False,
            },
        ],
    },
    {
        "name": "Kaveri Tiffin & Bhavan",
        "cuisine": "Karnataka",
        "currency": "INR",
        "description": "Old-Bengaluru darshini classics, ghee-rich Bisi Bele Bath, Mysore Masala Dosa, and traditional South Indian variety rice bowls.",
        "image_url": "/static/img/south_indian/bisi_bele_bath.jpg",
        "address": "14 Basavanagudi Gandhi Bazaar, Bengaluru",
        "phone": "+91 80-4115-6700",
        "delivery_time_mins": 24,
        "rating": 4.8,
        "items": [
            {
                "name": "Bisi Bele Bath",
                "category": "Karnataka Specials",
                "description": "Authentic Karnataka spiced rice and lentil medley slow-simmered with vegetables, tamarind, ghee, cashews, and khara boondi.",
                "price": 145.00,
                "prep_time_mins": 18,
                "is_featured": True,
                "image_url": "/static/img/south_indian/bisi_bele_bath.jpg",
                "is_veg": True,
            },
            {
                "name": "Ragi Mudde",
                "category": "Karnataka Specials",
                "description": "Steamed Old Mysore finger millet balls served warm with rustic bassaru greens lentil curry and melted ghee.",
                "price": 135.00,
                "prep_time_mins": 20,
                "image_url": "/static/img/south_indian/ragi_sangati_mudde.jpg",
                "is_veg": True,
            },
            {
                "name": "Mysore Masala Dosa",
                "category": "Karnataka Specials",
                "description": "Crisp golden buttered dosa smeared inside with fiery red garlic-chili chutney and stuffed with savory potato palya.",
                "price": 145.00,
                "prep_time_mins": 16,
                "image_url": "/static/img/south_indian/masala_dosa.jpg",
                "is_veg": True,
            },
            {
                "name": "Maddur Vada",
                "category": "Karnataka Specials",
                "description": "Crispy savory semolina and rice-flour flat patties loaded with caramelized onions, curry leaves, and fresh chutney.",
                "price": 85.00,
                "prep_time_mins": 14,
                "image_url": "/static/img/south_indian/punugulu_bonda.jpg",
                "is_veg": True,
            },
            {
                "name": "Lemon Rice",
                "category": "South Indian Rice",
                "description": "Bright chitranna rice tossed with fresh lemon juice, turmeric, crunchy roasted peanuts, mustard seeds, and green chilies.",
                "price": 115.00,
                "prep_time_mins": 14,
                "image_url": "/static/img/south_indian/south_indian_rice.jpg",
                "is_veg": True,
            },
            {
                "name": "Curd Rice",
                "category": "South Indian Rice",
                "description": "Cooling creamy yogurt rice finished with fresh milk, grated ginger, juicy pomegranate arils, and mustard-curry leaf tadka.",
                "price": 110.00,
                "prep_time_mins": 12,
                "image_url": "/static/img/south_indian/south_indian_rice.jpg",
                "is_veg": True,
            },
            {
                "name": "Tomato Rice",
                "category": "South Indian Rice",
                "description": "Fragrant ripe tomato masala bath tempered with whole spices, caramelized onions, mint leaves, and roasted cashews.",
                "price": 125.00,
                "prep_time_mins": 15,
                "image_url": "/static/img/south_indian/south_indian_rice.jpg",
                "is_veg": True,
            },
            {
                "name": "Sambar Rice",
                "category": "South Indian Rice",
                "description": "Wholesome one-pot lentil and rice stew packed with drumsticks, carrots, shallots, pure ghee, and freshly ground sambar spice.",
                "price": 135.00,
                "prep_time_mins": 16,
                "image_url": "/static/img/south_indian/bisi_bele_bath.jpg",
                "is_veg": True,
            },
            {
                "name": "Tamarind Rice",
                "category": "South Indian Rice",
                "description": "Aged tamarind-jaggery puliyodharai cooked with sesame oil, roasted peanuts, chana dal, and crispy curry leaves.",
                "price": 125.00,
                "prep_time_mins": 14,
                "image_url": "/static/img/south_indian/south_indian_rice.jpg",
                "is_veg": True,
            },
        ],
    },
    {
        "name": "Guntur Mirchi & Mithai Adda",
        "cuisine": "South Indian Snacks",
        "currency": "INR",
        "description": "Hot evening bajjis, fiery Chicken 65 & Gobi 65 platters, crispy street punugulu, and pure-ghee South Indian sweets.",
        "image_url": "/static/img/south_indian/chicken_gobi_65.jpg",
        "address": "58 Benz Circle, MG Road, Vijayawada",
        "phone": "+91 866-248-9900",
        "delivery_time_mins": 22,
        "rating": 4.8,
        "items": [
            {
                "name": "Mirchi Bajji",
                "category": "Snacks",
                "description": "Plump green chilies battered and fried crisp golden, slit and stuffed with tangy spiced onions, roasted peanuts, and lime.",
                "price": 75.00,
                "prep_time_mins": 12,
                "is_featured": True,
                "image_url": "/static/img/south_indian/mirchi_bajji.jpg",
                "is_veg": True,
            },
            {
                "name": "Onion Pakoda",
                "category": "Snacks",
                "description": "Crunchy street-style crisp fried onion ribbons spiced with carom seeds, green chilies, cashews, and curry leaves.",
                "price": 80.00,
                "prep_time_mins": 12,
                "image_url": "/static/img/south_indian/onion_pakoda.jpg",
                "is_veg": True,
            },
            {
                "name": "Gobi 65",
                "category": "Snacks",
                "description": "Crispy spiced cauliflower florets tossed in South Indian curry-leaf garlic tempering with green chilies and lime wedges.",
                "price": 165.00,
                "prep_time_mins": 18,
                "image_url": "/static/img/south_indian/chicken_gobi_65.jpg",
                "is_veg": True,
            },
            {
                "name": "Chicken 65",
                "category": "Snacks",
                "description": "Iconic fiery boneless chicken morsels marinated with spiced curd, ginger-garlic, and finished with blistered chilies and curry leaves.",
                "price": 240.00,
                "prep_time_mins": 20,
                "is_featured": True,
                "image_url": "/static/img/south_indian/chicken_gobi_65.jpg",
                "is_veg": False,
            },
            {
                "name": "Punugulu",
                "category": "Snacks",
                "description": "Hot evening street-style crisp fried batter bites dusted with roasted podi spice and served with peanut & ginger chutneys.",
                "price": 75.00,
                "prep_time_mins": 12,
                "image_url": "/static/img/south_indian/punugulu_bonda.jpg",
                "is_veg": True,
            },
            {
                "name": "Payasam",
                "category": "Desserts",
                "description": "Velvety warm vermicelli and milk payasam infused with green cardamom, saffron threads, ghee-roasted cashews, and raisins.",
                "price": 120.00,
                "prep_time_mins": 14,
                "image_url": "/static/img/south_indian/payasam.jpg",
                "is_veg": True,
            },
            {
                "name": "Mysore Pak",
                "category": "Desserts",
                "description": "Melt-in-the-mouth classic South Indian roasted besan fudge prepared slowly with aromatic pure cow ghee.",
                "price": 140.00,
                "prep_time_mins": 10,
                "image_url": "/static/img/south_indian/mysore_pak.jpg",
                "is_veg": True,
            },
        ],
    },
]


def _ensure_env_admin(repos: RepositoryContainer) -> int:
    """Create initial admin user from ADMIN_EMAIL/ADMIN_PASSWORD env vars if absent."""
    admin_email = os.getenv("ADMIN_EMAIL", "").strip().lower()
    admin_password = os.getenv("ADMIN_PASSWORD", "").strip()
    if not admin_email or not admin_password:
        return 0
    if len(admin_password) < 8:
        _logger.warning("Skipping env admin bootstrap: ADMIN_PASSWORD must be at least 8 characters.")
        return 0
    if repos.users.get_user_by_email(admin_email) is not None:
        return 0
    repos.users.create_user(
        {
            "email": admin_email,
            "full_name": "Platform Administrator",
            "phone": "+1 555-0100",
            "address": "Savorya HQ",
            "password_hash": generate_password_hash(admin_password),
            "role": "admin",
        }
    )
    return 1


def _sync_catalog_categories(repos: RepositoryContainer) -> None:
    """Ensure all South Indian categories are present alongside any admin-added categories."""
    existing = get_food_categories(repos.settings)
    merged: list[str] = []
    seen: set[str] = set()
    for cat in list(SOUTH_INDIAN_CATEGORIES) + list(existing) + list(FOOD_CATEGORIES):
        norm = str(cat).strip()
        if norm and norm.lower() not in seen:
            seen.add(norm.lower())
            merged.append(norm)
    repos.settings.put_setting(CATEGORIES_SETTING_KEY, {"items": merged})


def _seed_restaurant_group(
    repos: RepositoryContainer, restaurant_specs: list[dict[str, Any]]
) -> tuple[int, int]:
    """Idempotently populate restaurants and dishes from a seed specification list."""
    existing_restaurants = {r["name"].lower(): r for r in repos.restaurants.list_restaurants()}
    created_restaurants = 0
    created_items = 0

    for rest_spec in restaurant_specs:
        rest_name_key = rest_spec["name"].lower()
        rest = existing_restaurants.get(rest_name_key)
        currency = str(rest_spec.get("currency") or "USD").strip().upper() or "USD"
        if rest is None:
            rest = repos.restaurants.create_restaurant(
                {
                    "name": rest_spec["name"],
                    "cuisine": rest_spec["cuisine"],
                    "currency": currency,
                    "description": rest_spec["description"],
                    "image_url": rest_spec["image_url"],
                    "address": rest_spec["address"],
                    "phone": rest_spec["phone"],
                    "delivery_time_mins": rest_spec["delivery_time_mins"],
                    "rating": rest_spec["rating"],
                    "is_active": True,
                }
            )
            created_restaurants += 1

        existing_items = {
            (item["name"].lower(), item["category"].lower())
            for item in repos.food_items.list_food_items(restaurant_id=rest["restaurant_id"])
        }
        for idx, item_spec in enumerate(rest_spec["items"]):
            item_key = (item_spec["name"].lower(), item_spec["category"].lower())
            if item_key in existing_items:
                continue
            repos.food_items.create_food_item(
                {
                    "restaurant_id": rest["restaurant_id"],
                    "name": item_spec["name"],
                    "category": item_spec["category"],
                    "description": item_spec["description"],
                    "price": item_spec["price"],
                    "currency": item_spec.get("currency", currency),
                    "discounted_price": item_spec.get("discounted_price"),
                    "prep_time_mins": item_spec.get("prep_time_mins", 18 + (idx * 3)),
                    "is_featured": item_spec.get("is_featured", idx == 0),
                    "image_url": item_spec["image_url"],
                    "is_veg": item_spec["is_veg"],
                    "is_available": True,
                }
            )
            created_items += 1

    return created_restaurants, created_items


def seed_south_indian_catalog(repos: RepositoryContainer) -> dict[str, int]:
    """Idempotently add the South Indian food catalog and categories."""
    _sync_catalog_categories(repos)
    created_restaurants, created_items = _seed_restaurant_group(repos, SOUTH_INDIAN_RESTAURANTS)
    return {
        "restaurants_created": created_restaurants,
        "items_created": created_items,
    }


def seed_sample_catalog(repos: RepositoryContainer) -> dict[str, int]:
    """Idempotently populate restaurants, South Indian + sample dishes, SAVE10 coupon, and env admin."""
    _sync_catalog_categories(repos)
    created_base_r, created_base_i = _seed_restaurant_group(repos, SAMPLE_RESTAURANTS)
    created_si_r, created_si_i = _seed_restaurant_group(repos, SOUTH_INDIAN_RESTAURANTS)
    created_restaurants = created_base_r + created_si_r
    created_items = created_base_i + created_si_i

    if not repos.coupons.list_coupons():
        repos.coupons.create_coupon(
            {
                "code": "SAVE10",
                "description": "10% off orders of 20 or more (up to 10 discount)",
                "discount_type": "percent",
                "discount_value": 10.0,
                "min_order_amount": 20.0,
                "max_discount": 10.0,
                "is_active": True,
            }
        )

    admin_created = _ensure_env_admin(repos)
    return {
        "restaurants_created": created_restaurants,
        "items_created": created_items,
        "admin_created": admin_created,
    }


def bootstrap_first_deployment(
    repos: RepositoryContainer,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Safely seed initial catalog, South Indian upgrade, pricing defaults, coupon, and env admin."""
    cfg = config or {}
    if repos.settings.get_setting(PRICING_SETTING_KEY) is None:
        repos.settings.put_setting(
            PRICING_SETTING_KEY,
            {
                "tax_rate": float(cfg.get("TAX_RATE", 0.05)),
                "delivery_fee": float(cfg.get("DELIVERY_FEE", 2.99)),
                "free_delivery_threshold": float(cfg.get("FREE_DELIVERY_THRESHOLD", 35.0)),
                "inr_delivery_fee": float(cfg.get("INR_DELIVERY_FEE", 29.00)),
                "inr_free_delivery_threshold": float(
                    cfg.get("INR_FREE_DELIVERY_THRESHOLD", 299.00)
                ),
            },
        )
    if repos.settings.get_setting(CATEGORIES_SETTING_KEY) is None:
        repos.settings.put_setting(CATEGORIES_SETTING_KEY, {"items": list(FOOD_CATEGORIES)})
    else:
        get_food_categories(repos.settings)

    marker = repos.settings.get_setting("initial_seed")
    si_marker = repos.settings.get_setting("south_indian_seed_v1")
    has_restaurants = bool(repos.restaurants.list_restaurants())

    if marker and marker.get("completed"):
        if si_marker and si_marker.get("completed"):
            admin_created = _ensure_env_admin(repos)
            return {
                "already_seeded": True,
                "restaurants_created": 0,
                "items_created": 0,
                "admin_created": admin_created,
            }
        si_summary = seed_south_indian_catalog(repos)
        repos.settings.put_setting(
            "south_indian_seed_v1",
            {"completed": True, "seeded_at": utc_now_iso()},
        )
        admin_created = _ensure_env_admin(repos)
        return {
            "already_seeded": False,
            "restaurants_created": si_summary["restaurants_created"],
            "items_created": si_summary["items_created"],
            "admin_created": admin_created,
        }

    if has_restaurants:
        repos.settings.put_setting(
            "initial_seed",
            {"completed": True, "seeded_at": utc_now_iso()},
        )
        if not (si_marker and si_marker.get("completed")):
            si_summary = seed_south_indian_catalog(repos)
            repos.settings.put_setting(
                "south_indian_seed_v1",
                {"completed": True, "seeded_at": utc_now_iso()},
            )
            admin_created = _ensure_env_admin(repos)
            return {
                "already_seeded": False,
                "restaurants_created": si_summary["restaurants_created"],
                "items_created": si_summary["items_created"],
                "admin_created": admin_created,
            }
        admin_created = _ensure_env_admin(repos)
        return {
            "already_seeded": True,
            "restaurants_created": 0,
            "items_created": 0,
            "admin_created": admin_created,
        }

    summary = seed_sample_catalog(repos)
    repos.settings.put_setting(
        "initial_seed",
        {"completed": True, "seeded_at": utc_now_iso()},
    )
    repos.settings.put_setting(
        "south_indian_seed_v1",
        {"completed": True, "seeded_at": utc_now_iso()},
    )
    return {
        "already_seeded": False,
        **summary,
    }
