import os
import json
import uuid
import base64
import random
import smtplib
import tempfile
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
import requests
from flask import Flask, request, jsonify, render_template_string

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORAGE_DIR = "/tmp" if (os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME")) else BASE_DIR

DATA_FILE = os.path.join(STORAGE_DIR, "yexora_data.json")
DELETED_PRODUCTS_FILE = os.path.join(STORAGE_DIR, "yexora_deleted_products.json")
ORDERS_FILE = os.path.join(STORAGE_DIR, "yexora_orders.json")
ARCHIVE_ORDERS_FILE = os.path.join(STORAGE_DIR, "yexora_orders_archive.json")
INSPECTIONS_FILE = os.path.join(STORAGE_DIR, "yexora_inspections.json")
SETTINGS_FILE = os.path.join(STORAGE_DIR, "yexora_settings.json")
USERS_FILE = os.path.join(STORAGE_DIR, "yexora_users.json")

PENDING_VERIFICATIONS = {}

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "").strip()
SUPABASE_BUCKET = os.environ.get("SUPABASE_BUCKET", "product-images").strip()


def supabase_enabled() -> bool:
    return bool(SUPABASE_URL and SUPABASE_KEY)


def supabase_headers(prefer: str = "") -> dict:
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    return headers


def normalize_product_row(row: dict) -> dict:
    def _as_list(val):
        if isinstance(val, list):
            return val
        if isinstance(val, str) and val.strip():
            try:
                parsed = json.loads(val)
                return parsed if isinstance(parsed, list) else []
            except Exception:
                return []
        return []

    def _as_dict(val):
        if isinstance(val, dict):
            return val
        if isinstance(val, str) and val.strip():
            try:
                parsed = json.loads(val)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}

    return {
        "id": row.get("id", ""),
        "name": row.get("name", ""),
        "brand": row.get("brand") or "YEXORA",
        "category": row.get("category") or "إلكترونيات",
        "original_price": float(row.get("original_price") or 0),
        "price": float(row.get("price") or 0),
        "in_stock": bool(row.get("in_stock", True)),
        "is_flash_deal": bool(row.get("is_flash_deal", False)),
        "is_hero_banner": bool(row.get("is_hero_banner", False)),
        "available_colors": _as_list(row.get("available_colors")),
        "sizes": _as_list(row.get("sizes")),
        "rating": float(row.get("rating") or 5.0),
        "reviews_count": int(row.get("reviews_count") or 1),
        "images": _as_list(row.get("images")),
        "description": row.get("description") or "",
        "specs": _as_dict(row.get("specs")),
    }


def upload_image_if_data_uri(img_str: str) -> str:
    if not isinstance(img_str, str) or not img_str.startswith("data:image/"):
        return img_str
    if not supabase_enabled():
        return img_str
    try:
        header, b64_data = img_str.split(",", 1)
        mime = header.split(";")[0].replace("data:", "").strip().lower()
        ext_map = {
            "image/jpeg": "jpg",
            "image/jpg": "jpg",
            "image/png": "png",
            "image/webp": "webp",
            "image/gif": "gif",
        }
        ext = ext_map.get(mime, "png")
        raw_bytes = base64.b64decode(b64_data)
        object_path = f"products/{uuid.uuid4().hex}.{ext}"
        upload_url = f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_BUCKET}/{object_path}"
        resp = requests.post(
            upload_url,
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {SUPABASE_KEY}",
                "Content-Type": mime or "application/octet-stream",
                "x-upsert": "true",
            },
            data=raw_bytes,
            timeout=25,
        )
        if resp.status_code in (200, 201):
            return f"{SUPABASE_URL}/storage/v1/object/public/{SUPABASE_BUCKET}/{object_path}"
    except Exception:
        pass
    return img_str


def delete_supabase_storage_images(images: list):
    if not supabase_enabled() or not images:
        return
    prefix = f"{SUPABASE_URL}/storage/v1/object/public/{SUPABASE_BUCKET}/"
    paths = []
    for img in images:
        if isinstance(img, str) and img.startswith(prefix):
            paths.append(img[len(prefix):])
    if not paths:
        return
    try:
        requests.delete(
            f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_BUCKET}",
            headers=supabase_headers(),
            json={"prefixes": paths},
            timeout=15,
        )
    except Exception:
        pass


def sb_fetch_products() -> list:
    url = f"{SUPABASE_URL}/rest/v1/products?select=*&order=created_at.desc"
    resp = requests.get(url, headers=supabase_headers(), timeout=15)
    resp.raise_for_status()
    rows = resp.json() or []
    return [normalize_product_row(r) for r in rows]


def sb_upsert_product(product: dict) -> dict:
    url = f"{SUPABASE_URL}/rest/v1/products?on_conflict=id"
    resp = requests.post(
        url,
        headers=supabase_headers("resolution=merge-duplicates,return=representation"),
        json=product,
        timeout=15,
    )
    resp.raise_for_status()
    rows = resp.json() or []
    return normalize_product_row(rows[0]) if rows else normalize_product_row(product)


def sb_delete_product(prod_id: str):
    url = f"{SUPABASE_URL}/rest/v1/products?id=eq.{prod_id}"
    resp = requests.get(url, headers=supabase_headers(), timeout=15)
    images = []
    if resp.ok:
        rows = resp.json() or []
        if rows:
            images = rows[0].get("images") or []
    del_resp = requests.delete(url, headers=supabase_headers(), timeout=15)
    del_resp.raise_for_status()
    delete_supabase_storage_images(images)


DEFAULT_PRODUCTS = [
    {
        "id": "prod_1",
        "name": "لابتوب ألعاب احترافي ASUS ROG Strix G16 - معالج Core i9 ورام 32GB وكارت RTX 4070",
        "brand": "ASUS",
        "category": "إلكترونيات",
        "original_price": 82000,
        "price": 71500,
        "in_stock": True,
        "rating": 4.9,
        "reviews_count": 318,
        "is_flash_deal": True,
        "is_hero_banner": True,
        "sizes": [],
        "available_colors": [],
        "images": [
            "https://images.unsplash.com/photo-1603302576837-37561b2e2302?w=800&q=80",
            "https://images.unsplash.com/photo-1593642632823-8f785ba67e45?w=800&q=80",
            "https://images.unsplash.com/photo-1525547719571-a2d4ac8945e2?w=800&q=80"
        ],
        "description": "أداء فائق للألعاب والتصميم الهندسي والمونتاج مع شاشة 16 بوصة بتردد 240Hz ونظام تبريد ثلاثي المراوح.",
        "specs": {
            "المعالج": "Intel Core i9-13980HX",
            "الذاكرة العشوائية": "32GB DDR5",
            "التخزين": "1TB NVMe Gen4 SSD",
            "كرت الشاشة": "NVIDIA GeForce RTX 4070 8GB",
            "الشاشة": "16 بوصة QHD+ 240Hz"
        }
    },
    {
        "id": "prod_2",
        "name": "هاتف iPhone 15 Pro Max سعة 256 جيجابايت - دعم 5G",
        "brand": "Apple",
        "category": "موبايلات",
        "original_price": 68000,
        "price": 61900,
        "in_stock": True,
        "rating": 4.8,
        "reviews_count": 542,
        "is_flash_deal": True,
        "is_hero_banner": True,
        "sizes": [],
        "available_colors": ["تيتانيوم طبيعي", "أسود", "أزرق", "أبيض"],
        "images": [
            "https://images.unsplash.com/photo-1695048133142-1a20484d2569?w=800&q=80",
            "https://images.unsplash.com/photo-1696446701796-da61225697cc?w=800&q=80"
        ],
        "description": "تصميم من التيتانيوم فائق المتانة وخفيف الوزن مع شريحة A17 Pro وكاميرا تقريب بصري 5x.",
        "specs": {
            "الشاشة": "6.7 بوصة Super Retina XDR",
            "المعالج": "Apple A17 Pro",
            "الكاميرا": "48MP رئيسية + 12MP تقريب 5x",
            "السعة": "256 جيجابايت"
        }
    },
    {
        "id": "prod_3",
        "name": "تيشيرت رياضي فاخر YEXORA قطن 100% - تشكيلة الأزياء",
        "brand": "YEXORA",
        "category": "أزياء وساعات",
        "original_price": 1450,
        "price": 990,
        "in_stock": True,
        "rating": 4.9,
        "reviews_count": 195,
        "is_flash_deal": False,
        "is_hero_banner": False,
        "sizes": ["S", "M", "L", "XL", "2XL", "3XL", "4XL"],
        "available_colors": [],
        "images": [
            "https://images.unsplash.com/photo-1521572163474-6864f9cf17ab?w=800&q=80",
            "https://images.unsplash.com/photo-1583743814966-8936f5b7be1a?w=800&q=80"
        ],
        "description": "خامة قطنية مريحة عالية التحمل مناسبة للاستخدام اليومي مع توفر جميع المقاسات.",
        "specs": {
            "الخامة": "قطن 100%",
            "المقاسات": "سمول حتى 4XL"
        }
    },
    {
        "id": "prod_4",
        "name": "شقة تشطيب فاخر 185 متر - 3 غرف وريسبشن - إطلالة مفتوحة",
        "brand": "YEXORA Estates",
        "category": "عقارات",
        "original_price": 4200000,
        "price": 3950000,
        "in_stock": True,
        "rating": 4.9,
        "reviews_count": 28,
        "is_flash_deal": False,
        "is_hero_banner": True,
        "sizes": [],
        "available_colors": [],
        "images": [
            "https://images.unsplash.com/photo-1600596542815-ffad4c1539a9?w=800&q=80"
        ],
        "description": "وحدة سكنية جاهزة للمعاينة الفورية في موقع مميز - الحجز والمعاينة بموعد مسبق.",
        "specs": {
            "المساحة": "185 متر مربع",
            "الغرف": "3 غرف + 3 حمام",
            "الاستلام": "فوري"
        }
    },
    {
        "id": "prod_5",
        "name": "سيارة SUV عائلية موديل حديث - ناقل حركة أوتوماتيك - فبريكا",
        "brand": "YEXORA Auto",
        "category": "سيارات",
        "original_price": 1650000,
        "price": 1580000,
        "in_stock": True,
        "rating": 4.8,
        "reviews_count": 41,
        "is_flash_deal": False,
        "is_hero_banner": False,
        "sizes": [],
        "available_colors": [],
        "images": [
            "https://images.unsplash.com/photo-1549399542-7e3f8b79c341?w=800&q=80"
        ],
        "description": "حالة ممتازة قابلة للفحص والمعاينة المباشرة مع إمكانية تحديد موعد معاينة.",
        "specs": {
            "الناقل": "أوتوماتيك",
            "الحالة": "فبريكا",
            "المعاينة": "متاحة يومياً"
        }
    },
    {
        "id": "prod_6",
        "name": "ماكينة تحضير قهوة الإسبريسو الاحترافية DeLonghi Dedica مع مضخة 15 بار",
        "brand": "DeLonghi",
        "category": "منزل ومطبخ",
        "original_price": 14500,
        "price": 11200,
        "in_stock": True,
        "rating": 4.7,
        "reviews_count": 412,
        "is_flash_deal": True,
        "is_hero_banner": True,
        "sizes": [],
        "available_colors": [],
        "images": [
            "https://images.unsplash.com/photo-1517668808822-9ebb02f2a0e6?w=800&q=80",
            "https://images.unsplash.com/photo-1495474472287-4d71bcdd2085?w=800&q=80"
        ],
        "description": "استمتع بإسبريسو غني وكابتشينو بكريمة مثالية في منزلك خلال 40 ثانية فقط بفضل نظام التسخين السريع.",
        "specs": {
            "الضغط": "15 بار",
            "القدرة": "1300 واط"
        }
    }
]

DEFAULT_SETTINGS = {
    "admin_password": "1",
    "banner_duration_sec": 5
}


def load_json(filepath, default_data, seed_if_missing=True):
    if not os.path.exists(filepath):
        if seed_if_missing:
            try:
                save_json(filepath, default_data)
            except Exception:
                pass
        return default_data
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default_data


def save_json(filepath, data):
    parent = os.path.dirname(filepath)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent or ".", prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, filepath)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        raise


def load_products_persistent():
    if supabase_enabled():
        try:
            return sb_fetch_products()
        except Exception:
            pass
    deleted_ids = set(load_json(DELETED_PRODUCTS_FILE, [], seed_if_missing=False))
    if not os.path.exists(DATA_FILE):
        initial = [p for p in DEFAULT_PRODUCTS if p["id"] not in deleted_ids]
        save_json(DATA_FILE, initial)
        return initial
    products = load_json(DATA_FILE, [], seed_if_missing=False)
    filtered = [p for p in products if p.get("id") not in deleted_ids]
    if len(filtered) != len(products):
        save_json(DATA_FILE, filtered)
    return filtered


try:
    if not supabase_enabled():
        load_products_persistent()
    load_json(ORDERS_FILE, [])
    load_json(ARCHIVE_ORDERS_FILE, [])
    load_json(INSPECTIONS_FILE, [])
    load_json(SETTINGS_FILE, DEFAULT_SETTINGS)
    load_json(USERS_FILE, [])
except Exception:
    pass


def send_gmail_verification_code(to_email: str, code: str):
    smtp_email = os.environ.get("YEXORA_GMAIL_USER", "").strip()
    smtp_app_password = os.environ.get("YEXORA_GMAIL_APP_PASSWORD", "").strip()

    if not smtp_email or not smtp_app_password:
        return False, "لم يتم ضبط YEXORA_GMAIL_USER أو YEXORA_GMAIL_APP_PASSWORD في إعدادات الخادم (تم عرض كود معاينة للتجربة)."

    msg = MIMEMultipart("alternative")
    msg["Subject"] = "تأكيد ملكية حساب Gmail - متجر YEXORA"
    msg["From"] = smtp_email
    msg["To"] = to_email

    text_body = f"مرحباً بك في متجر YEXORA\nهل هذا حسابك؟ أدخل كود التأكيد التالي: {code}"
    html_body = f"""
    <div dir="rtl" style="font-family: Arial, sans-serif; padding: 20px; background: #f8fafc;">
        <div style="max-width: 480px; margin: auto; background: #070d1f; color: #ffffff; padding: 24px; border-radius: 12px;">
            <h2 style="margin-top: 0; color: #f97316;">YEXORA ONLINE STORE</h2>
            <p>تم إرسال هذه الرسالة للتأكد من أن هذا حساب Gmail يخصك.</p>
            <div style="font-size: 28px; font-weight: bold; letter-spacing: 6px; background: #0d1736; padding: 14px; text-align: center; border-radius: 8px; color: #38bdf8;">
                {code}
            </div>
            <p style="font-size: 12px; color: #cbd5e1; margin-top: 16px;">إذا لم تطلب الدخول فتجاهل الرسالة.</p>
        </div>
    </div>
    """
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as server:
            server.login(smtp_email, smtp_app_password)
            server.sendmail(smtp_email, [to_email], msg.as_string())
        return True, "تم إرسال رسالة التحقق إلى حساب Gmail الخاص بك. تأكد من أنه حسابك ثم أدخل الكود."
    except Exception as exc:
        return False, f"تعذر الإرسال عبر SMTP: {exc}"


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>YEXORA | متجر التسوق الإلكتروني المتكامل</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700;800;900&display=swap" rel="stylesheet">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css">
    <style>
        body {
            font-family: 'Cairo', sans-serif;
            background-color: #f1f5f9;
            color: #0f172a;
        }
        :root {
            --yex-dark: #070d1f;
            --yex-navy: #0d1736;
            --yex-blue: #0284c7;
            --yex-orange: #f97316;
        }
        .yex-header { background-color: var(--yex-dark); }
        .yex-subnav { background-color: var(--yex-navy); }
        .btn-orange {
            background: linear-gradient(135deg, #f97316 0%, #ea580c 100%);
            color: white;
            transition: all 0.2s;
        }
        .btn-orange:hover {
            background: linear-gradient(135deg, #ea580c 0%, #c2410c 100%);
            transform: translateY(-1px);
        }
        .btn-blue {
            background: linear-gradient(135deg, #0284c7 0%, #0369a1 100%);
            color: white;
            transition: all 0.2s;
        }
        .btn-blue:hover {
            background: linear-gradient(135deg, #0369a1 0%, #075985 100%);
        }
        .product-card {
            transition: transform 0.22s ease, box-shadow 0.22s ease;
        }
        .product-card:hover {
            transform: translateY(-4px);
            box-shadow: 0 14px 28px rgba(7, 13, 31, 0.12);
        }
        .no-select { user-select: none; }
        ::-webkit-scrollbar { width: 8px; height: 8px; }
        ::-webkit-scrollbar-track { background: #e2e8f0; }
        ::-webkit-scrollbar-thumb { background: #0d1736; border-radius: 4px; }
        ::-webkit-scrollbar-thumb:hover { background: #f97316; }
    </style>
</head>
<body class="min-h-screen flex flex-col">

    <!-- واجهة المتجر الكاملة -->
    <div id="storefrontView" class="flex-1 flex flex-col">
        <!-- الشريط العلوي -->
        <header class="yex-header text-white sticky top-0 z-40 shadow-lg border-b border-slate-800">
            <div class="max-w-[1500px] mx-auto px-3 py-2.5 flex flex-wrap items-center justify-between gap-3">

                <!-- الشعار (LTR ثابت حتى لا ينعكس في RTL + 12 ضغطة لفتح الإدارة) -->
                <div id="yexoraLogo" dir="ltr" onclick="handleLogoClick()" title="YEXORA Online Store"
                     class="flex items-center gap-2.5 cursor-pointer no-select px-2 py-1 rounded-lg hover:ring-1 hover:ring-sky-500 transition shrink-0">
                    <svg width="44" height="44" viewBox="0 0 120 120" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <defs>
                            <linearGradient id="bagBlue" x1="0" y1="0" x2="100" y2="100" gradientUnits="userSpaceOnUse">
                                <stop offset="0%" stop-color="#00d2ff"/>
                                <stop offset="100%" stop-color="#1d4ed8"/>
                            </linearGradient>
                            <linearGradient id="bagOrange" x1="40" y1="30" x2="100" y2="110" gradientUnits="userSpaceOnUse">
                                <stop offset="0%" stop-color="#fbbf24"/>
                                <stop offset="100%" stop-color="#f97316"/>
                            </linearGradient>
                        </defs>
                        <path d="M44 36V26C44 17.163 51.163 10 60 10C68.837 10 76 17.163 76 26V36" stroke="url(#bagBlue)" stroke-width="6" stroke-linecap="round"/>
                        <path d="M76 26V36" stroke="url(#bagOrange)" stroke-width="6" stroke-linecap="round"/>
                        <path d="M26 36H94L100 104C100.5 108.5 97 112 92.5 112H27.5C23 112 19.5 108.5 20 104L26 36Z" fill="url(#bagBlue)"/>
                        <path d="M60 66L84 36H94L100 104C100.5 108.5 97 112 92.5 112H60V66Z" fill="url(#bagOrange)"/>
                        <path d="M36 44L60 72L84 44" stroke="#070d1f" stroke-width="9" stroke-linecap="round" stroke-linejoin="round"/>
                        <path d="M60 72V104" stroke="#070d1f" stroke-width="9" stroke-linecap="round"/>
                        <path d="M14 68C28 88 86 86 106 46" stroke="#38bdf8" stroke-width="6" stroke-linecap="round"/>
                    </svg>
                    <div class="leading-tight text-left">
                        <div class="text-2xl font-black tracking-wider text-white flex items-center">
                            YEX<span class="text-orange-500">O</span>RA
                        </div>
                        <div class="text-[10px] font-bold tracking-[0.22em] text-amber-400">ONLINE STORE</div>
                    </div>
                </div>

                <!-- شريط البحث -->
                <div class="flex-1 min-w-[230px] max-w-2xl flex items-stretch rounded-lg overflow-hidden ring-2 ring-transparent focus-within:ring-orange-500 bg-white">
                    <select id="searchCategory" onchange="applyFilters()"
                            class="bg-slate-100 text-slate-800 text-xs sm:text-sm font-bold px-3 border-l border-slate-300 outline-none cursor-pointer">
                        <option value="الكل">الكل</option>
                        <option value="إلكترونيات">إلكترونيات</option>
                        <option value="موبايلات">موبايلات</option>
                        <option value="أزياء وساعات">أزياء وساعات</option>
                        <option value="عقارات">عقارات</option>
                        <option value="سيارات">سيارات</option>
                        <option value="منزل ومطبخ">منزل ومطبخ</option>
                        <option value="عطور وعناية">عطور وعناية</option>
                        <option value="رياضة ولياقة">رياضة ولياقة</option>
                    </select>
                    <input type="text" id="searchInput" oninput="applyFilters()"
                           placeholder="ابحث في YEXORA عن لابتوب، موبايل، ملابس، عقارات، سيارات..."
                           class="flex-1 px-4 py-2.5 text-slate-900 text-sm outline-none">
                    <button onclick="applyFilters()" class="btn-orange px-4 flex items-center justify-center text-base">
                        <i class="fa-solid fa-magnifying-glass"></i>
                    </button>
                </div>

                <!-- تتبع طلبك + حساب جوجل + المفضلة + العربة -->
                <div class="flex items-center gap-2 sm:gap-3">
                    <button onclick="openSupportModal()"
                            class="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-emerald-900/70 hover:bg-emerald-800 border border-emerald-400/40 transition text-xs font-bold text-emerald-200">
                        <i class="fa-solid fa-headset text-orange-400"></i>
                        <span>خدمة العملاء</span>
                    </button>

                    <button onclick="openTrackModal()"
                            class="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-sky-900/70 hover:bg-sky-800 border border-sky-400/40 transition text-xs font-bold text-sky-200">
                        <i class="fa-solid fa-box-open text-orange-400"></i>
                        <span>تتبع طلبك</span>
                    </button>

                    <button onclick="openAuthModal()" id="authNavBtn"
                            class="flex items-center gap-2 px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 transition text-xs font-bold">
                        <i class="fa-brands fa-google text-orange-400 text-sm"></i>
                        <span id="authNavLabel">دخول بحساب جوجل</span>
                    </button>

                    <button onclick="openWishlistModal()" title="المفضلة"
                            class="relative flex items-center gap-1 px-2.5 py-2 rounded-lg hover:bg-slate-800 transition">
                        <i class="fa-solid fa-heart text-orange-500 text-lg"></i>
                        <span id="wishlistBadge"
                              class="bg-sky-500 text-white text-[11px] font-black w-5 h-5 rounded-full flex items-center justify-center">0</span>
                    </button>

                    <button onclick="openCartModal()" title="عربة التسوق"
                            class="relative flex items-center gap-2 px-3 py-2 rounded-lg bg-slate-900 border border-slate-700 hover:border-orange-500 transition">
                        <div class="relative">
                            <i class="fa-solid fa-cart-shopping text-xl text-sky-400"></i>
                            <span id="cartBadge"
                                  class="absolute -top-2 -right-2 bg-orange-500 text-white text-xs font-black w-5 h-5 rounded-full flex items-center justify-center">0</span>
                        </div>
                        <span class="hidden sm:inline text-xs font-bold text-orange-400">العربة</span>
                    </button>
                </div>
            </div>

            <!-- شريط الأقسام الفرعي -->
            <nav class="yex-subnav text-xs sm:text-sm px-4 py-2 border-t border-slate-800 overflow-x-auto">
                <div class="max-w-[1500px] mx-auto flex items-center gap-5 whitespace-nowrap">
                    <button onclick="filterByCategory('الكل')" class="font-bold text-orange-400 hover:text-white">
                        <i class="fa-solid fa-bars ml-1"></i> جميع الأقسام
                    </button>
                    <button onclick="filterByFlashDeals()" class="text-amber-300 font-bold hover:text-white">
                        <i class="fa-solid fa-bolt ml-1"></i> عروض البرق اليومية
                    </button>
                    <button onclick="filterByCategory('إلكترونيات')" class="hover:text-sky-400">إلكترونيات ولابتوب</button>
                    <button onclick="filterByCategory('موبايلات')" class="hover:text-sky-400">موبايلات وتابلت</button>
                    <button onclick="filterByCategory('أزياء وساعات')" class="hover:text-sky-400">أزياء وملابس</button>
                    <button onclick="filterByCategory('عقارات')" class="text-emerald-300 font-bold hover:text-white">
                        <i class="fa-solid fa-building ml-1"></i> عقارات
                    </button>
                    <button onclick="filterByCategory('سيارات')" class="text-emerald-300 font-bold hover:text-white">
                        <i class="fa-solid fa-car ml-1"></i> سيارات
                    </button>
                    <button onclick="filterByCategory('منزل ومطبخ')" class="hover:text-sky-400">المنزل والمطبخ</button>
                    <button onclick="filterByCategory('عطور وعناية')" class="hover:text-sky-400">عطور وعناية</button>
                    <button onclick="filterInStockOnly()" class="mr-auto text-emerald-400 font-semibold">
                        <i class="fa-solid fa-circle-check ml-1"></i> المتوفر فقط
                    </button>
                </div>
            </nav>
        </header>

        <!-- شاشة بنر علوية تفاعلية لمنتجات العروض القوية -->
        <section class="bg-gradient-to-l from-[#070d1f] via-[#0d1f49] to-[#0369a1] text-white border-b border-sky-900/50">
            <div class="max-w-[1500px] mx-auto px-4 py-6">
                <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
                    <div class="flex items-center gap-2">
                        <span class="bg-orange-500 text-white text-xs font-black px-3 py-1 rounded-full">
                            <i class="fa-solid fa-fire ml-1"></i> عروض YEXORA القوية
                        </span>
                        <span id="bannerDurationNote" class="text-xs text-sky-200">اسحب يميناً أو يساراً أو انتظر التبديل التلقائي (5 ثوانٍ)</span>
                    </div>
                    <div class="flex items-center gap-2 text-xs">
                        <span class="text-sky-200 font-bold">ينتهي عرض اليوم خلال:</span>
                        <span id="flashCountdown" class="font-mono font-black text-orange-400 bg-slate-950/70 px-2.5 py-1 rounded">05:42:19</span>
                    </div>
                </div>

                <div id="heroBannerViewport"
                     onpointerdown="onBannerPointerDown(event)"
                     onpointerup="onBannerPointerUp(event)"
                     class="relative overflow-hidden rounded-2xl bg-slate-950/65 border border-sky-400/25 shadow-2xl cursor-grab active:cursor-grabbing select-none">
                    <div id="heroBannerTrack" class="flex transition-transform duration-500 ease-out"></div>

                    <button type="button" onclick="prevBannerSlide()" title="السابق"
                            class="hidden sm:flex absolute right-3 top-1/2 -translate-y-1/2 w-10 h-10 rounded-full bg-slate-900/80 hover:bg-orange-500 text-white items-center justify-center shadow-lg transition">
                        <i class="fa-solid fa-chevron-right"></i>
                    </button>
                    <button type="button" onclick="nextBannerSlide()" title="التالي"
                            class="hidden sm:flex absolute left-3 top-1/2 -translate-y-1/2 w-10 h-10 rounded-full bg-slate-900/80 hover:bg-orange-500 text-white items-center justify-center shadow-lg transition">
                        <i class="fa-solid fa-chevron-left"></i>
                    </button>
                </div>

                <div id="heroBannerDots" class="flex items-center justify-center gap-2 mt-3"></div>
            </div>
        </section>

        <!-- المحتوى الرئيسي وشبكة المنتجات -->
        <main class="max-w-[1500px] w-full mx-auto px-4 py-6 flex-1">
            <div class="bg-white rounded-xl p-3.5 mb-6 shadow-sm border border-slate-200 flex flex-wrap items-center justify-between gap-3">
                <div class="flex items-center gap-2 text-sm">
                    <span class="font-bold text-slate-700">النتائج المعروضة:</span>
                    <span id="resultsCount" class="bg-sky-100 text-sky-800 font-extrabold px-2.5 py-0.5 rounded-full">0 منتج</span>
                    <span id="activeFilterLabel" class="text-xs text-orange-600 font-bold"></span>
                </div>
                <div class="flex items-center gap-2">
                    <label class="text-xs font-bold text-slate-600">ترتيب حسب:</label>
                    <select id="sortSelect" onchange="applyFilters()"
                            class="bg-slate-50 border border-slate-300 rounded-lg px-3 py-1.5 text-xs sm:text-sm font-bold text-slate-800 outline-none">
                        <option value="featured">الأكثر تميزاً</option>
                        <option value="discount">أعلى نسبة خصم</option>
                        <option value="price_asc">السعر: من الأقل للأعلى</option>
                        <option value="price_desc">السعر: من الأعلى للأقل</option>
                        <option value="rating">الأعلى تقييماً</option>
                    </select>
                </div>
            </div>

            <div id="productsGrid" class="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-5"></div>

            <div id="emptyState" class="hidden text-center py-16 bg-white rounded-2xl border border-slate-200">
                <i class="fa-solid fa-box-open text-5xl text-slate-300 mb-3"></i>
                <h3 class="text-lg font-bold text-slate-700">لا توجد منتجات مطابقة لبحثك</h3>
                <button onclick="resetAllFilters()" class="btn-blue mt-4 px-5 py-2 rounded-lg text-sm font-bold">
                    عرض جميع المنتجات
                </button>
            </div>
        </main>

        <footer class="bg-[#070d1f] text-slate-300 mt-12 border-t border-slate-800">
            <div class="max-w-[1500px] mx-auto px-4 py-6 flex flex-wrap items-center justify-between gap-4 text-xs">
                <div dir="ltr" class="text-lg font-black text-white">YEX<span class="text-orange-500">O</span>RA <span class="text-xs font-normal text-slate-400">ONLINE STORE</span></div>
                <div class="flex flex-wrap items-center gap-4">
                    <button type="button" onclick="openSupportModal()" class="text-emerald-300 hover:text-white font-bold flex items-center gap-1.5">
                        <i class="fa-solid fa-headset text-orange-400"></i>
                        <span>خدمة العملاء والشكاوى: 01156994919</span>
                    </button>
                    <div class="text-slate-400">© 2026 YEXORA Online Store. جميع الحقوق محفوظة.</div>
                </div>
            </div>
        </footer>
    </div>

    <!-- صفحة الإدارة الكاملة -->
    <section id="adminFullPage" style="display: none;" class="min-h-screen w-full bg-slate-900 text-white">
        <div class="bg-[#070d1f] px-4 sm:px-8 py-4 flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 sticky top-0 z-30">
            <div class="flex items-center gap-3">
                <span class="bg-orange-500 text-white text-xs font-black px-2.5 py-1 rounded">ADMIN MODE</span>
                <h2 class="text-lg sm:text-xl font-black text-sky-400">لوحة تحكم إدارة متجر YEXORA</h2>
            </div>
            <div class="flex flex-wrap items-center gap-2">
                <button type="button" id="adminTabBtnProducts" onclick="switchAdminTab('products')" class="px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-sky-600 text-white">
                    الأصناف والخصومات
                </button>
                <button type="button" id="adminTabBtnOrders" onclick="switchAdminTab('orders')" class="px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-slate-300 hover:bg-slate-700">
                    طلبات العملاء (<span id="adminOrdersCount">0</span>)
                </button>
                <button type="button" id="adminTabBtnArchive" onclick="switchAdminTab('archive')" class="px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-orange-300 hover:bg-slate-700">
                    الأرشيف (<span id="adminArchiveCount">0</span>)
                </button>
                <button type="button" id="adminTabBtnInspections" onclick="switchAdminTab('inspections')" class="px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-emerald-300 hover:bg-slate-700">
                    طلبات المعاينة (<span id="adminInspectionsCount">0</span>)
                </button>
                <button type="button" id="adminTabBtnSecurity" onclick="switchAdminTab('security')" class="px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-amber-300 hover:bg-slate-700">
                    إعدادات البنر وكلمة المرور
                </button>
                <button type="button" onclick="exitAdminFullPage()" class="mr-2 bg-red-600 hover:bg-red-500 text-white px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold">
                    العودة للمتجر
                </button>
            </div>
        </div>

        <div class="max-w-[1500px] mx-auto p-5 sm:p-8">
            <div id="adminTabProducts" class="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
                <div class="lg:col-span-5 bg-slate-800/80 p-5 rounded-xl border border-slate-700 space-y-3">
                    <h3 id="adminFormTitle" class="text-base font-extrabold text-orange-400 border-b border-slate-700 pb-2">
                        إضافة صنف جديد
                    </h3>
                    <input type="hidden" id="editProductId">
                    <div>
                        <label class="block text-xs font-bold text-slate-300 mb-1">اسم الصنف *</label>
                        <input type="text" id="admName" class="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-white outline-none">
                    </div>
                    <div class="grid grid-cols-2 gap-3">
                        <div>
                            <label class="block text-xs font-bold text-slate-300 mb-1">الماركة</label>
                            <input type="text" id="admBrand" class="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-white outline-none">
                        </div>
                        <div>
                            <label class="block text-xs font-bold text-slate-300 mb-1">القسم</label>
                            <select id="admCategory" onchange="toggleAdminCategoryFields()" class="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-white outline-none">
                                <option value="إلكترونيات">إلكترونيات</option>
                                <option value="موبايلات">موبايلات</option>
                                <option value="أزياء وساعات">أزياء وساعات</option>
                                <option value="عقارات">عقارات</option>
                                <option value="سيارات">سيارات</option>
                                <option value="منزل ومطبخ">منزل ومطبخ</option>
                                <option value="عطور وعناية">عطور وعناية</option>
                                <option value="رياضة ولياقة">رياضة ولياقة</option>
                            </select>
                        </div>
                    </div>

                    <div id="admMobileColorsBox" class="hidden bg-slate-900 p-3 rounded-lg border border-sky-500/40 space-y-2">
                        <label class="block text-xs font-extrabold text-sky-400">تحديد لون الموبايل المتوفر:</label>
                        <div class="flex flex-wrap gap-2 text-xs">
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-mobile-color" value="أسود"> أسود</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-mobile-color" value="أبيض"> أبيض</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-mobile-color" value="تيتانيوم طبيعي"> تيتانيوم طبيعي</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-mobile-color" value="أزرق"> أزرق</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-mobile-color" value="فضي"> فضي</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-mobile-color" value="ذهبي"> ذهبي</label>
                        </div>
                        <input type="text" id="admCustomMobileColor" placeholder="لون إضافي (اختياري) مثل: أخضر تيتانيوم"
                               class="w-full bg-slate-800 border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-white outline-none">
                    </div>

                    <div id="admClothingSizesBox" class="hidden bg-slate-900 p-3 rounded-lg border border-amber-500/40 space-y-2">
                        <label class="block text-xs font-extrabold text-amber-400">المقاسات المتاحة للملابس:</label>
                        <div class="flex flex-wrap gap-2 text-xs">
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-size-opt" value="S" checked> سمول (S)</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-size-opt" value="M" checked> مديوم (M)</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-size-opt" value="L" checked> لارج (L)</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-size-opt" value="XL" checked> XL</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-size-opt" value="2XL" checked> 2XL</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-size-opt" value="3XL" checked> 3XL</label>
                            <label class="flex items-center gap-1 cursor-pointer"><input type="checkbox" class="adm-size-opt" value="4XL" checked> 4XL</label>
                        </div>
                    </div>

                    <div class="grid grid-cols-2 gap-3 bg-slate-900 p-3 rounded-lg border border-orange-500/30">
                        <div>
                            <label class="block text-[11px] text-slate-400 mb-1">السعر الأصلي</label>
                            <input type="number" id="admOriginalPrice" class="w-full bg-slate-800 border border-slate-700 rounded-lg px-3 py-1.5 text-sm text-white outline-none">
                        </div>
                        <div>
                            <label class="block text-[11px] text-emerald-400 font-bold mb-1">السعر الحالي *</label>
                            <input type="number" id="admPrice" class="w-full bg-slate-800 border border-emerald-500/50 rounded-lg px-3 py-1.5 text-sm text-white outline-none">
                        </div>
                    </div>
                    <div class="space-y-2">
                        <label class="block text-xs font-bold text-sky-400">صور الصنف من الجهاز أو رابط</label>
                        <input type="file" id="admImageFiles" accept="image/*" multiple onchange="handleAdminImageUpload(event)"
                               class="w-full text-xs text-slate-300 file:ml-3 file:py-1.5 file:px-3 file:rounded-lg file:border-0 file:bg-sky-600 file:text-white">
                        <div class="flex gap-2">
                            <input type="text" id="admImageUrl" placeholder="رابط صورة https://..."
                                   class="flex-1 bg-slate-900 border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-white outline-none">
                            <button type="button" onclick="addImageUrlToPreview()" class="bg-slate-700 px-3 py-1.5 rounded-lg text-xs font-bold">+</button>
                        </div>
                        <div id="admImagesPreview" class="flex flex-wrap gap-2"></div>
                    </div>
                    <div>
                        <label class="block text-xs font-bold text-slate-300 mb-1">الوصف</label>
                        <textarea id="admDesc" rows="2" class="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-xs text-white outline-none"></textarea>
                    </div>
                    <div class="flex flex-wrap items-center gap-4 text-xs font-bold">
                        <label class="flex items-center gap-1.5 cursor-pointer">
                            <input type="checkbox" id="admInStock" checked class="accent-emerald-500"> متوفر
                        </label>
                        <label class="flex items-center gap-1.5 cursor-pointer">
                            <input type="checkbox" id="admFlashDeal" class="accent-orange-500"> عرض برق
                        </label>
                        <label class="flex items-center gap-1.5 cursor-pointer">
                            <input type="checkbox" id="admHeroBanner" class="accent-sky-400"> عرض قوي بالبنر العلوي
                        </label>
                    </div>
                    <div class="flex gap-2 pt-1">
                        <button type="button" onclick="saveAdminProduct()" class="btn-orange flex-1 py-2.5 rounded-lg font-extrabold text-sm">
                            حفظ ونشر الصنف
                        </button>
                        <button type="button" onclick="resetAdminForm()" class="bg-slate-700 px-4 py-2.5 rounded-lg text-xs font-bold">
                            تفريغ
                        </button>
                    </div>
                </div>

                <div class="lg:col-span-7 space-y-3">
                    <div class="flex items-center justify-between gap-2">
                        <h3 class="text-base font-extrabold text-sky-400">الأصناف الحالية</h3>
                        <span id="adminTotalProducts" class="text-xs bg-slate-800 px-3 py-1 rounded-full">0 صنف</span>
                    </div>
                    <input type="text" id="adminProductSearch" oninput="renderAdminProducts()"
                           placeholder="ابحث باسم الصنف أو القسم أو الماركة للتعديل أو الحذف..."
                           class="w-full bg-slate-800 border border-slate-700 rounded-xl px-4 py-2.5 text-sm text-white outline-none focus:border-sky-500">
                    <div id="adminProductsList" class="space-y-2.5"></div>
                </div>
            </div>

            <div id="adminTabOrders" style="display: none;" class="space-y-4">
                <h3 class="text-base font-extrabold text-orange-400">إدارة طلبات العملاء وحالات التوصيل</h3>
                <div id="adminOrdersList" class="space-y-3"></div>
            </div>

            <div id="adminTabArchive" style="display: none;" class="space-y-4">
                <h3 class="text-base font-extrabold text-orange-400">أرشيف الطلبات (سيصلك اليوم)</h3>
                <div id="adminArchiveList" class="space-y-3"></div>
            </div>

            <div id="adminTabInspections" style="display: none;" class="space-y-4">
                <h3 class="text-base font-extrabold text-emerald-400">طلبات معاينة العقارات والسيارات</h3>
                <div id="adminInspectionsList" class="space-y-3"></div>
            </div>

            <div id="adminTabSecurity" style="display: none;" class="grid grid-cols-1 md:grid-cols-2 gap-6">
                <div class="bg-slate-800 p-5 rounded-xl border border-slate-700 space-y-4">
                    <h3 class="text-base font-extrabold text-sky-400">مدة عرض عروض البنر العلوي</h3>
                    <div>
                        <label class="block text-xs font-bold text-slate-300 mb-1">المدة بين كل عرض وآخر (بالثواني)</label>
                        <input type="number" id="admBannerDuration" min="2" max="120" value="5"
                               class="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-white outline-none">
                    </div>
                    <button type="button" onclick="saveBannerDuration()" class="btn-blue px-5 py-2.5 rounded-lg font-extrabold text-sm">
                        حفظ مدة البنر
                    </button>
                </div>

                <div class="bg-slate-800 p-5 rounded-xl border border-slate-700 space-y-4">
                    <h3 class="text-base font-extrabold text-amber-400">تغيير كلمة مرور لوحة الإدارة</h3>
                    <div>
                        <label class="block text-xs font-bold text-slate-300 mb-1">كلمة المرور الحالية</label>
                        <input type="password" id="secCurrentPass" class="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-white outline-none">
                    </div>
                    <div>
                        <label class="block text-xs font-bold text-slate-300 mb-1">كلمة المرور الجديدة</label>
                        <input type="password" id="secNewPass" class="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-white outline-none">
                    </div>
                    <button type="button" onclick="updateAdminPassword()" class="btn-orange px-5 py-2.5 rounded-lg font-extrabold text-sm">
                        حفظ كلمة المرور الجديدة
                    </button>
                </div>
            </div>
        </div>
    </section>

    <!-- نافذة طلب معاينة -->
    <div id="inspectionModal" class="fixed inset-0 bg-black/80 z-50 hidden items-center justify-center p-4 overflow-y-auto">
        <div class="bg-white rounded-2xl max-w-lg w-full overflow-hidden shadow-2xl my-auto">
            <div class="bg-[#070d1f] text-white px-5 py-3.5 flex items-center justify-between">
                <h3 class="font-extrabold text-sm flex items-center gap-2">
                    <i class="fa-solid fa-calendar-check text-emerald-400"></i> طلب معاينة
                </h3>
                <button onclick="closeModal('inspectionModal')" class="text-slate-300 hover:text-orange-400 text-xl">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
            <div id="inspectionModalBody" class="p-5 space-y-3">
                <input type="hidden" id="inspItemId">
                <div class="bg-slate-50 border rounded-xl p-3">
                    <div class="text-[11px] text-slate-500 font-bold">العنصر المطلوب معاينته:</div>
                    <div id="inspItemName" class="font-black text-sm text-slate-900"></div>
                </div>
                <div>
                    <label class="block text-xs font-bold text-slate-700 mb-1">الاسم بالكامل *</label>
                    <input type="text" id="inspName" class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm outline-none">
                </div>
                <div>
                    <label class="block text-xs font-bold text-slate-700 mb-1">رقم الهاتف *</label>
                    <input type="tel" id="inspPhone" placeholder="01xxxxxxxxx" class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm outline-none">
                </div>
                <div>
                    <label class="block text-xs font-bold text-slate-700 mb-1">الموعد المناسب للمعاينة *</label>
                    <input type="datetime-local" id="inspDate" class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm outline-none">
                </div>
                <div>
                    <label class="block text-xs font-bold text-slate-700 mb-1">ملاحظات إضافية</label>
                    <textarea id="inspNotes" rows="2" class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm outline-none"></textarea>
                </div>
                <button onclick="submitInspectionRequest()" class="btn-blue w-full py-2.5 rounded-xl font-black text-sm">
                    إرسال طلب المعاينة
                </button>
            </div>
        </div>
    </div>

    <!-- نافذة تتبع طلبك -->
    <div id="trackModal" class="fixed inset-0 bg-black/75 z-50 hidden items-center justify-center p-4 overflow-y-auto">
        <div class="bg-white rounded-2xl max-w-2xl w-full overflow-hidden shadow-2xl my-auto">
            <div class="bg-[#070d1f] text-white px-5 py-3.5 flex items-center justify-between">
                <h3 class="font-extrabold text-sm flex items-center gap-2">
                    <i class="fa-solid fa-route text-orange-400"></i> تتبع طلبك في YEXORA
                </h3>
                <button onclick="closeModal('trackModal')" class="text-slate-300 hover:text-orange-400 text-xl">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
            <div class="p-5 space-y-4">
                <div class="flex gap-2">
                    <input type="text" id="trackOrderIdInput" placeholder="أدخل رقم الطلب (مثال: YEX-1A2B3C) أو اتركه لعرض طلباتك"
                           class="flex-1 border border-slate-300 rounded-lg px-3 py-2 text-sm outline-none focus:border-sky-500">
                    <button onclick="runOrderTracking()" class="btn-blue px-5 py-2 rounded-lg text-sm font-bold">بحث</button>
                </div>
                <div id="trackResultsArea" class="space-y-3 max-h-[60vh] overflow-y-auto"></div>
            </div>
        </div>
    </div>

    <!-- نافذة تسجيل الدخول -->
    <div id="authModal" class="fixed inset-0 bg-black/80 z-50 hidden items-center justify-center p-4">
        <div class="bg-white rounded-2xl max-w-md w-full overflow-hidden shadow-2xl">
            <div class="bg-[#070d1f] text-white px-5 py-3.5 flex items-center justify-between">
                <h3 class="font-extrabold text-sm flex items-center gap-2">
                    <i class="fa-brands fa-google text-orange-400"></i> تسجيل الدخول بحساب جوجل (Gmail)
                </h3>
                <button onclick="closeModal('authModal')" class="text-slate-300 hover:text-orange-400 text-xl">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
            <div id="authModalBody" class="p-5 space-y-4">
                <div id="authStepCredentials" class="space-y-3">
                    <p class="text-xs text-slate-600 bg-amber-50 border border-amber-200 p-2.5 rounded-lg font-bold">
                        الدخول متاح بحساب جوجل فقط، وسيتم إرسال رسالة تحقق للتأكد من أنه حسابك.
                    </p>
                    <div>
                        <label class="block text-xs font-bold text-slate-700 mb-1">حساب جوجل (@gmail.com) *</label>
                        <input type="email" id="authGoogleEmail" placeholder="name@gmail.com"
                               class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm outline-none focus:border-sky-500">
                    </div>
                    <div>
                        <label class="block text-xs font-bold text-slate-700 mb-1">كلمة مرور خاصة بالمتجر *</label>
                        <input type="password" id="authStorePassword" placeholder="أدخل كلمة مرور خاصة بحسابك في المتجر"
                               class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm outline-none focus:border-sky-500">
                    </div>
                    <button onclick="requestEmailVerificationCode()" class="btn-orange w-full py-2.5 rounded-lg font-extrabold text-sm">
                        إرسال رسالة التأكيد إلى Gmail
                    </button>
                </div>

                <div id="authStepCode" class="hidden space-y-3">
                    <p id="authCodeNotice" class="text-xs bg-sky-50 text-sky-900 border border-sky-200 p-3 rounded-lg font-bold"></p>
                    <label class="flex items-start gap-2 text-xs font-bold text-slate-700 bg-slate-50 p-2.5 rounded-lg border cursor-pointer">
                        <input type="checkbox" id="authConfirmOwnership" class="mt-0.5 accent-orange-500">
                        <span>أؤكد أن هذا حساب Gmail يخصني وقد راجعت رسالة التحقق المرسلة إليه.</span>
                    </label>
                    <div>
                        <label class="block text-xs font-bold text-slate-700 mb-1">أدخل كود التأكيد (6 أرقام) *</label>
                        <input type="text" id="authVerificationInput" maxlength="6" placeholder="123456"
                               class="w-full border border-slate-300 rounded-lg px-3 py-2 text-center font-mono text-lg tracking-widest outline-none focus:border-orange-500">
                    </div>
                    <button onclick="verifyEmailCodeAndLogin()" class="btn-blue w-full py-2.5 rounded-lg font-extrabold text-sm">
                        تأكيد أنه حسابي وتسجيل الدخول
                    </button>
                </div>
            </div>
        </div>
    </div>

    <!-- نافذة كلمة مرور الإدارة -->
    <div id="adminPassModal" class="fixed inset-0 bg-black/85 z-50 hidden items-center justify-center p-4">
        <div class="bg-slate-900 text-white rounded-2xl max-w-sm w-full border border-orange-500/50 overflow-hidden shadow-2xl">
            <div class="bg-[#070d1f] px-5 py-3.5 flex items-center justify-between border-b border-slate-800">
                <h3 class="font-extrabold text-sm text-orange-400">
                    <i class="fa-solid fa-lock ml-1"></i> دخول لوحة تحكم الإدارة
                </h3>
                <button onclick="closeModal('adminPassModal')" class="text-slate-400 hover:text-white text-xl">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
            <div class="p-5 space-y-3">
                <p class="text-xs text-slate-300">أدخل كلمة مرور الإدارة:</p>
                <input type="password" id="adminLoginPassInput" placeholder="كلمة المرور..."
                       onkeydown="if(event.key==='Enter') verifyAdminPassword()"
                       class="w-full bg-slate-800 border border-slate-700 rounded-lg px-3 py-2 text-sm text-white outline-none focus:border-orange-500">
                <button onclick="verifyAdminPassword()" class="btn-orange w-full py-2.5 rounded-lg font-extrabold text-sm">
                    دخول
                </button>
            </div>
        </div>
    </div>

    <!-- نافذة تفاصيل الصنف الكاملة -->
    <div id="productModal" class="fixed inset-0 bg-black/75 z-50 hidden items-center justify-center p-4 overflow-y-auto">
        <div class="bg-white rounded-2xl max-w-4xl w-full overflow-hidden shadow-2xl my-auto">
            <div class="bg-[#070d1f] text-white px-5 py-3.5 flex items-center justify-between">
                <span class="font-bold text-sm text-sky-400">تفاصيل الصنف والمواصفات</span>
                <button onclick="closeModal('productModal')" class="text-slate-300 hover:text-orange-500 text-xl"><i class="fa-solid fa-xmark"></i></button>
            </div>
            <div id="productModalBody" class="p-6 max-h-[82vh] overflow-y-auto"></div>
        </div>
    </div>

    <!-- نافذة عربة التسوق وإتمام الشراء -->
    <div id="cartModal" class="fixed inset-0 bg-black/75 z-50 hidden items-center justify-center p-4 overflow-y-auto">
        <div class="bg-white rounded-2xl max-w-4xl w-full overflow-hidden shadow-2xl my-auto">
            <div class="bg-[#070d1f] text-white px-5 py-3.5 flex items-center justify-between">
                <h2 class="font-extrabold text-base"><i class="fa-solid fa-cart-shopping text-orange-500 ml-1"></i> عربة التسوق وإتمام الشراء</h2>
                <button onclick="closeModal('cartModal')" class="text-slate-300 hover:text-orange-500 text-xl"><i class="fa-solid fa-xmark"></i></button>
            </div>
            <div id="cartModalBody" class="p-6 max-h-[82vh] overflow-y-auto"></div>
        </div>
    </div>

    <!-- نافذة المفضلة -->
    <div id="wishlistModal" class="fixed inset-0 bg-black/75 z-50 hidden items-center justify-center p-4 overflow-y-auto">
        <div class="bg-white rounded-2xl max-w-2xl w-full overflow-hidden shadow-2xl my-auto">
            <div class="bg-[#070d1f] text-white px-5 py-3.5 flex items-center justify-between">
                <h2 class="font-extrabold text-base"><i class="fa-solid fa-heart text-orange-500 ml-1"></i> المفضلة</h2>
                <button onclick="closeModal('wishlistModal')" class="text-slate-300 hover:text-orange-500 text-xl"><i class="fa-solid fa-xmark"></i></button>
            </div>
            <div id="wishlistModalBody" class="p-5 max-h-[80vh] overflow-y-auto"></div>
        </div>
    </div>

    <!-- نافذة خدمة العملاء والمشاكل والشكاوى -->
    <div id="supportModal" class="fixed inset-0 bg-black/80 z-50 hidden items-center justify-center p-4 overflow-y-auto">
        <div class="bg-white rounded-2xl max-w-md w-full overflow-hidden shadow-2xl my-auto">
            <div class="bg-[#070d1f] text-white px-5 py-3.5 flex items-center justify-between">
                <h3 class="font-extrabold text-sm flex items-center gap-2">
                    <i class="fa-solid fa-headset text-orange-400"></i> خدمة العملاء — المشاكل والشكاوى
                </h3>
                <button onclick="closeModal('supportModal')" class="text-slate-300 hover:text-orange-400 text-xl">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
            <div class="p-5 space-y-4">
                <div class="bg-slate-900 text-white rounded-xl p-4 space-y-2 border border-sky-500/30">
                    <div class="text-xs text-sky-300 font-bold">الخط الساخن للمشاكل والشكاوى</div>
                    <div class="flex items-center justify-between gap-2">
                        <span dir="ltr" class="text-2xl font-black tracking-wider text-orange-400">01156994919</span>
                        <button type="button" onclick="copySupportPhone()" class="bg-slate-800 hover:bg-slate-700 text-xs font-bold px-3 py-1.5 rounded-lg border border-slate-600">
                            <i class="fa-regular fa-copy ml-1"></i> نسخ
                        </button>
                    </div>
                    <div class="grid grid-cols-2 gap-2 pt-2">
                        <a href="tel:01156994919" class="btn-blue py-2.5 rounded-xl text-xs font-black text-center flex items-center justify-center gap-1.5">
                            <i class="fa-solid fa-phone"></i> اتصال مباشر
                        </a>
                        <a href="https://wa.me/201156994919" target="_blank" rel="noopener" class="bg-emerald-600 hover:bg-emerald-500 text-white py-2.5 rounded-xl text-xs font-black text-center flex items-center justify-center gap-1.5">
                            <i class="fa-brands fa-whatsapp text-base"></i> واتساب
                        </a>
                    </div>
                </div>
                <p class="text-xs text-slate-600 leading-relaxed">
                    في حال وجود أي مشكلة في الطلب، الشحن، الدفع، أو تقديم شكوى، يمكنك التواصل مباشرة مع فريق خدمة العملاء على الرقم <strong class="text-slate-900">01156994919</strong>.
                </p>
            </div>
        </div>
    </div>

    <!-- نافذة تفاصيل الطلب وحالته وإمكانية الإلغاء -->
    <div id="orderDetailsModal" class="fixed inset-0 bg-black/80 z-50 hidden items-center justify-center p-4 overflow-y-auto">
        <div class="bg-white rounded-2xl max-w-2xl w-full overflow-hidden shadow-2xl my-auto">
            <div class="bg-[#070d1f] text-white px-5 py-3.5 flex items-center justify-between">
                <h3 id="orderDetailsTitle" class="font-extrabold text-sm flex items-center gap-2">
                    <i class="fa-solid fa-receipt text-orange-400"></i> تفاصيل الطلب
                </h3>
                <button onclick="closeModal('orderDetailsModal')" class="text-slate-300 hover:text-orange-400 text-xl">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
            <div id="orderDetailsBody" class="p-5 space-y-4 max-h-[80vh] overflow-y-auto"></div>
        </div>
    </div>

    <div id="toast" class="fixed bottom-5 left-5 z-50 hidden bg-[#070d1f] text-white border-r-4 border-orange-500 px-5 py-3 rounded-xl shadow-2xl text-sm font-bold items-center gap-3">
        <i class="fa-solid fa-circle-check text-orange-400 text-lg"></i>
        <span id="toastMsg">تمت العملية بنجاح</span>
    </div>

    <script>
        const PAYMENT_PHONE = "01098132500";
        const SIZE_LABELS = {
            "S": "سمول (S)",
            "M": "مديوم (M)",
            "L": "لارج (L)",
            "XL": "إكس لارج (XL)",
            "2XL": "2XL",
            "3XL": "3XL",
            "4XL": "4XL"
        };
        const EGYPT_GOVERNORATES = [
            "القاهرة", "الجيزة", "الإسكندرية", "الدقهلية", "البحر الأحمر", "البحيرة",
            "الفيوم", "الغربية", "الإسماعيلية", "المنوفية", "المنيا", "القليوبية",
            "الوادي الجديد", "السويس", "أسوان", "أسيوط", "بني سويف", "بورسعيد",
            "دمياط", "جنوب سيناء", "كفر الشيخ", "مطروح", "الأقصر", "قنا", "شمال سيناء", "سوهاج"
        ];

        let products = [];
        let storeSettings = { banner_duration_sec: 5 };
        let cart = JSON.parse(localStorage.getItem('yexora_cart') || '[]');
        let wishlist = JSON.parse(localStorage.getItem('yexora_wishlist') || '[]');
        let currentUser = JSON.parse(localStorage.getItem('yexora_user') || 'null');
        let myOrderIds = JSON.parse(localStorage.getItem('yexora_my_orders') || '[]');
        let currentCategory = 'الكل';
        let onlyFlashDeals = false;
        let onlyInStock = false;
        let adminTempImages = [];

        let bannerItems = [];
        let bannerIndex = 0;
        let bannerTimer = null;
        let pointerStartX = null;

        let logoClickCount = 0;
        let logoClickTimer = null;

        function isInspectionCategory(category) {
            return category === "عقارات" || category === "سيارات";
        }

        function isClothingCategory(category) {
            return category === "أزياء وساعات";
        }

        function isMobileCategory(category) {
            return category === "موبايلات";
        }

        function handleLogoClick() {
            logoClickCount++;
            clearTimeout(logoClickTimer);
            if (logoClickCount >= 12) {
                logoClickCount = 0;
                document.getElementById('adminLoginPassInput').value = '';
                openModal('adminPassModal');
                return;
            }
            logoClickTimer = setTimeout(() => { logoClickCount = 0; }, 2500);
        }

        async function verifyAdminPassword() {
            const pass = document.getElementById('adminLoginPassInput').value;
            const res = await fetch('/api/admin/verify', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ password: pass })
            });
            const data = await res.json();
            if (data.valid) {
                closeModal('adminPassModal');
                openAdminPanel();
            } else {
                alert('كلمة مرور الإدارة غير صحيحة.');
            }
        }

        async function fetchSettings() {
            try {
                const res = await fetch('/api/settings');
                if (res.ok) {
                    storeSettings = await res.json();
                    const sec = Math.max(2, Number(storeSettings.banner_duration_sec || 5));
                    const inp = document.getElementById('admBannerDuration');
                    if (inp) inp.value = sec;
                    const note = document.getElementById('bannerDurationNote');
                    if (note) note.innerText = `اسحب يميناً أو يساراً أو انتظر التبديل التلقائي (${sec} ثوانٍ)`;
                }
            } catch (e) {}
        }

        async function saveBannerDuration() {
            const sec = Math.max(2, Math.min(120, parseInt(document.getElementById('admBannerDuration').value || 5)));
            const res = await fetch('/api/settings', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ banner_duration_sec: sec })
            });
            if (res.ok) {
                storeSettings.banner_duration_sec = sec;
                document.getElementById('bannerDurationNote').innerText = `اسحب يميناً أو يساراً أو انتظر التبديل التلقائي (${sec} ثوانٍ)`;
                restartBannerAutoPlay();
                showToast(`تم حفظ مدة عرض البنر (${sec} ثوانٍ)`);
            }
        }

        async function updateAdminPassword() {
            const currentPass = document.getElementById('secCurrentPass').value;
            const newPass = document.getElementById('secNewPass').value.trim();
            if (!newPass) {
                alert('أدخل كلمة المرور الجديدة.');
                return;
            }
            const res = await fetch('/api/admin/password', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ current_password: currentPass, new_password: newPass })
            });
            const data = await res.json();
            if (data.status === 'success') {
                document.getElementById('secCurrentPass').value = '';
                document.getElementById('secNewPass').value = '';
                showToast('تم تحديث كلمة مرور الإدارة بنجاح');
            } else {
                alert(data.message || 'تعذر تحديث كلمة المرور.');
            }
        }

        function showToast(msg) {
            const toast = document.getElementById('toast');
            document.getElementById('toastMsg').innerText = msg;
            toast.classList.remove('hidden');
            toast.classList.add('flex');
            setTimeout(() => {
                toast.classList.add('hidden');
                toast.classList.remove('flex');
            }, 3200);
        }

        function formatPrice(num) {
            return Number(num).toLocaleString('ar-EG');
        }

        function calcDiscountPercent(orig, curr) {
            if (!orig || orig <= curr) return 0;
            return Math.round(((orig - curr) / orig) * 100);
        }

        function getOrderStatusLabel(status) {
            if (status === 'out_for_delivery') return 'سيصلك اليوم';
            if (status === 'cancelled') return 'ملغي';
            if (status === 'prepared' || status === 'completed') return 'تم التحضير';
            return 'قيد المراجعة';
        }

        function isSameDayOrder(createdAt) {
            if (!createdAt) return true;
            const now = new Date();
            const yyyy = now.getFullYear();
            const mm = String(now.getMonth() + 1).padStart(2, '0');
            const dd = String(now.getDate()).padStart(2, '0');
            return String(createdAt).startsWith(`${yyyy}-${mm}-${dd}`);
        }

        function updateAuthButtonUI() {
            const label = document.getElementById('authNavLabel');
            if (currentUser && currentUser.email && currentUser.verified) {
                label.innerText = currentUser.email.split('@')[0];
            } else {
                label.innerText = 'دخول بحساب جوجل';
            }
        }

        function openAuthModal() {
            document.getElementById('authStepCredentials').classList.remove('hidden');
            document.getElementById('authStepCode').classList.add('hidden');
            if (currentUser && currentUser.email) {
                document.getElementById('authGoogleEmail').value = currentUser.email;
            }
            openModal('authModal');
        }

        function requireVerifiedGoogleLogin(actionText = 'إتمام الطلب') {
            if (!currentUser || !currentUser.email || !currentUser.verified) {
                alert(`يجب تسجيل الدخول وتأكيد حساب جوجل (Gmail) أولاً قبل ${actionText}.`);
                openAuthModal();
                return false;
            }
            return true;
        }

        async function requestEmailVerificationCode() {
            const email = document.getElementById('authGoogleEmail').value.trim().toLowerCase();
            const storePassword = document.getElementById('authStorePassword').value.trim();
            if (!email.endsWith('@gmail.com')) {
                alert('يرجى إدخال حساب جوجل صحيح ينتهي بـ @gmail.com.');
                return;
            }
            if (!storePassword) {
                alert('يرجى إدخال كلمة مرور خاصة بالمتجر.');
                return;
            }
            const res = await fetch('/api/auth/send-code', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email, store_password: storePassword })
            });
            const data = await res.json();
            if (data.status === 'success') {
                document.getElementById('authStepCredentials').classList.add('hidden');
                document.getElementById('authStepCode').classList.remove('hidden');
                document.getElementById('authConfirmOwnership').checked = false;
                let notice = data.message;
                if (data.preview_code) notice += ` | كود التجربة: ${data.preview_code}`;
                document.getElementById('authCodeNotice').innerText = notice;
            } else {
                alert(data.message || 'حدث خطأ أثناء إرسال الرسالة.');
            }
        }

        async function verifyEmailCodeAndLogin() {
            const email = document.getElementById('authGoogleEmail').value.trim().toLowerCase();
            const code = document.getElementById('authVerificationInput').value.trim();
            const confirmed = document.getElementById('authConfirmOwnership').checked;
            if (!confirmed) {
                alert('يرجى تأكيد أن هذا الحساب يخصك بعد مراجعة رسالة التحقق.');
                return;
            }
            const res = await fetch('/api/auth/verify-code', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email, code })
            });
            const data = await res.json();
            if (data.status === 'success') {
                currentUser = { email, verified: true };
                localStorage.setItem('yexora_user', JSON.stringify(currentUser));
                updateAuthButtonUI();
                closeModal('authModal');
                showToast('تم تأكيد حساب Gmail وتسجيل الدخول بنجاح');
            } else {
                alert(data.message || 'كود التأكيد غير صحيح.');
            }
        }

        async function fetchProducts() {
            await fetchSettings();
            try {
                const res = await fetch('/api/products');
                products = await res.json();
            } catch (e) {
                products = [];
            }
            renderHeroBanner();
            applyFilters();
            updateBadges();
            updateAuthButtonUI();
        }

        function renderHeroBanner() {
            const featured = products.filter(p => p.is_hero_banner || calcDiscountPercent(p.original_price, p.price) >= 15);
            bannerItems = featured.length ? featured : products.slice(0, 3);
            if (!bannerItems.length) return;
            if (bannerIndex >= bannerItems.length) bannerIndex = 0;

            const track = document.getElementById('heroBannerTrack');
            const dots = document.getElementById('heroBannerDots');

            track.innerHTML = bannerItems.map(p => {
                const disc = calcDiscountPercent(p.original_price, p.price);
                const img = (p.images && p.images[0]) || 'https://via.placeholder.com/400';
                const inspection = isInspectionCategory(p.category);
                return `
                <div class="w-full shrink-0 grid grid-cols-1 md:grid-cols-12 items-center gap-6 p-6 sm:p-8">
                    <div class="md:col-span-7 space-y-3">
                        <div class="flex items-center gap-2">
                            <span class="bg-orange-500 text-white text-xs font-black px-3 py-1 rounded-full">${inspection ? p.category : 'عرض قوي'}</span>
                            ${disc > 0 ? `<span class="bg-sky-500 text-white text-xs font-black px-2.5 py-1 rounded-full">خصم ${disc}%</span>` : ''}
                        </div>
                        <h2 class="text-xl sm:text-3xl font-black leading-snug line-clamp-2">${p.name}</h2>
                        <p class="text-xs sm:text-sm text-sky-100 line-clamp-2">${p.description || ''}</p>
                        <div class="flex items-baseline gap-3 pt-1">
                            <span class="text-2xl sm:text-3xl font-black text-amber-400">${formatPrice(p.price)} ج.م</span>
                            ${disc > 0 ? `<span class="text-sm text-slate-300 line-through">${formatPrice(p.original_price)} ج.م</span>` : ''}
                        </div>
                        <div class="flex flex-wrap gap-3 pt-2">
                            <button type="button" onclick="openProductDetails('${p.id}')" class="btn-orange px-5 py-2.5 rounded-xl text-xs sm:text-sm font-black shadow-lg">
                                تفاصيل ${inspection ? 'العرض' : 'المنتج'}
                            </button>
                            ${inspection
                                ? `<button type="button" onclick="openInspectionModal('${p.id}')" class="bg-emerald-500 hover:bg-emerald-400 text-white px-4 py-2.5 rounded-xl text-xs sm:text-sm font-black">طلب معاينة</button>`
                                : `<button type="button" onclick="addToCart('${p.id}', 1)" class="bg-white/15 hover:bg-white/25 border border-white/30 px-4 py-2.5 rounded-xl text-xs sm:text-sm font-bold">أضف للعربة فوراً</button>`
                            }
                        </div>
                    </div>
                    <div class="md:col-span-5 flex items-center justify-center">
                        <div class="bg-white rounded-2xl overflow-hidden w-full max-w-xs h-56 shadow-xl">
                            <img src="${img}" alt="${p.name}" class="w-full h-full object-cover pointer-events-none">
                        </div>
                    </div>
                </div>`;
            }).join('');

            dots.innerHTML = bannerItems.map((_, idx) => `
                <button type="button" onclick="goToBannerSlide(${idx})"
                        class="h-2.5 rounded-full transition-all ${idx === bannerIndex ? 'w-7 bg-orange-500' : 'w-2.5 bg-white/40'}"></button>
            `).join('');

            updateBannerTransform();
            restartBannerAutoPlay();
        }

        function updateBannerTransform() {
            const track = document.getElementById('heroBannerTrack');
            if (!track) return;
            track.style.transform = `translateX(${bannerIndex * 100}%)`;
            const dots = document.getElementById('heroBannerDots')?.children || [];
            for (let i = 0; i < dots.length; i++) {
                dots[i].className = `h-2.5 rounded-full transition-all ${i === bannerIndex ? 'w-7 bg-orange-500' : 'w-2.5 bg-white/40'}`;
            }
        }

        function goToBannerSlide(idx) {
            if (!bannerItems.length) return;
            bannerIndex = (idx + bannerItems.length) % bannerItems.length;
            updateBannerTransform();
            restartBannerAutoPlay();
        }

        function nextBannerSlide() { goToBannerSlide(bannerIndex + 1); }
        function prevBannerSlide() { goToBannerSlide(bannerIndex - 1); }

        function restartBannerAutoPlay() {
            clearInterval(bannerTimer);
            const sec = Math.max(2, Number(storeSettings.banner_duration_sec || 5));
            if (bannerItems.length > 1) {
                bannerTimer = setInterval(() => {
                    bannerIndex = (bannerIndex + 1) % bannerItems.length;
                    updateBannerTransform();
                }, sec * 1000);
            }
        }

        function onBannerPointerDown(e) { pointerStartX = e.clientX; }
        function onBannerPointerUp(e) {
            if (pointerStartX === null) return;
            const diff = e.clientX - pointerStartX;
            pointerStartX = null;
            if (Math.abs(diff) > 45) {
                if (diff > 0) prevBannerSlide();
                else nextBannerSlide();
            }
        }

        function filterByCategory(cat) {
            currentCategory = cat;
            onlyFlashDeals = false;
            onlyInStock = false;
            document.getElementById('searchCategory').value = cat;
            applyFilters();
        }

        function filterByFlashDeals() {
            onlyFlashDeals = !onlyFlashDeals;
            applyFilters();
        }

        function filterInStockOnly() {
            onlyInStock = !onlyInStock;
            applyFilters();
        }

        function resetAllFilters() {
            currentCategory = 'الكل';
            onlyFlashDeals = false;
            onlyInStock = false;
            document.getElementById('searchCategory').value = 'الكل';
            document.getElementById('searchInput').value = '';
            document.getElementById('sortSelect').value = 'featured';
            applyFilters();
        }

        function applyFilters() {
            const query = document.getElementById('searchInput').value.trim().toLowerCase();
            currentCategory = document.getElementById('searchCategory').value;
            const sortBy = document.getElementById('sortSelect').value;

            let filtered = products.filter(p => {
                const matchCat = currentCategory === 'الكل' || p.category === currentCategory;
                const matchQuery = !query ||
                    p.name.toLowerCase().includes(query) ||
                    (p.brand && p.brand.toLowerCase().includes(query));
                const matchFlash = !onlyFlashDeals || p.is_flash_deal;
                const matchStock = !onlyInStock || p.in_stock;
                return matchCat && matchQuery && matchFlash && matchStock;
            });

            if (sortBy === 'price_asc') filtered.sort((a, b) => a.price - b.price);
            else if (sortBy === 'price_desc') filtered.sort((a, b) => b.price - a.price);
            else if (sortBy === 'rating') filtered.sort((a, b) => (b.rating || 5) - (a.rating || 5));
            else if (sortBy === 'discount') {
                filtered.sort((a, b) => calcDiscountPercent(b.original_price, b.price) - calcDiscountPercent(a.original_price, a.price));
            }

            document.getElementById('resultsCount').innerText = `${filtered.length} منتج`;
            let labels = [];
            if (currentCategory !== 'الكل') labels.push(`القسم: ${currentCategory}`);
            if (onlyFlashDeals) labels.push('⚡ عروض البرق');
            if (onlyInStock) labels.push('✔ المتوفر فقط');
            document.getElementById('activeFilterLabel').innerText = labels.join(' | ');

            renderProducts(filtered);
        }

        function renderProducts(list) {
            const grid = document.getElementById('productsGrid');
            const empty = document.getElementById('emptyState');
            if (!list.length) {
                grid.innerHTML = '';
                empty.classList.remove('hidden');
                return;
            }
            empty.classList.add('hidden');

            grid.innerHTML = list.map(p => {
                const discount = calcDiscountPercent(p.original_price, p.price);
                const isFav = wishlist.includes(p.id);
                const mainImg = (p.images && p.images.length > 0) ? p.images[0] : 'https://via.placeholder.com/400';
                const inspection = isInspectionCategory(p.category);
                const sizes = (p.sizes && p.sizes.length) ? p.sizes : (isClothingCategory(p.category) ? ["S", "M", "L", "XL", "2XL", "3XL", "4XL"] : []);
                const colors = (p.available_colors && p.available_colors.length) ? p.available_colors : (isMobileCategory(p.category) ? ["أسود", "أبيض"] : []);

                const sizeSelectHtml = sizes.length ? `
                    <select id="size_${p.id}" class="w-full border border-slate-300 rounded-lg px-2 py-1.5 text-xs font-bold bg-slate-50 outline-none">
                        ${sizes.map(s => `<option value="${s}">${SIZE_LABELS[s] || s}</option>`).join('')}
                    </select>` : '';

                const colorSelectHtml = colors.length ? `
                    <select id="color_${p.id}" class="w-full border border-sky-300 rounded-lg px-2 py-1.5 text-xs font-bold bg-sky-50 text-sky-900 outline-none">
                        ${colors.map(c => `<option value="${c}">اللون المتوفر: ${c}</option>`).join('')}
                    </select>` : '';

                return `
                <div class="product-card bg-white rounded-2xl border border-slate-200 overflow-hidden flex flex-col justify-between relative">
                    <div class="absolute top-3 right-3 z-10 flex flex-col gap-1.5">
                        ${discount > 0 ? `<span class="bg-orange-500 text-white text-xs font-black px-2.5 py-1 rounded-lg">خصم ${discount}%</span>` : ''}
                        ${p.is_flash_deal ? `<span class="bg-[#070d1f] text-amber-400 text-[11px] font-extrabold px-2 py-0.5 rounded-md"><i class="fa-solid fa-bolt"></i> عرض البرق</span>` : ''}
                    </div>
                    <button onclick="toggleWishlist('${p.id}')" class="absolute top-3 left-3 z-10 w-9 h-9 rounded-full bg-white shadow flex items-center justify-center">
                        <i class="fa-${isFav ? 'solid text-red-500' : 'regular text-slate-500'} fa-heart text-lg"></i>
                    </button>
                    <div onclick="openProductDetails('${p.id}')" class="cursor-pointer bg-slate-100 h-56 w-full overflow-hidden">
                        <img src="${mainImg}" alt="${p.name}" class="w-full h-full object-cover">
                    </div>
                    <div class="p-4 flex-1 flex flex-col justify-between space-y-3">
                        <div>
                            <div class="flex justify-between text-[11px] text-slate-500 font-bold mb-1">
                                <span class="text-sky-700">${p.brand || 'YEXORA'}</span>
                                <span>${p.category}</span>
                            </div>
                            <h3 onclick="openProductDetails('${p.id}')" class="font-bold text-sm text-slate-900 line-clamp-2 cursor-pointer hover:text-sky-700">${p.name}</h3>
                        </div>
                        <div class="space-y-2 pt-2 border-t border-slate-100">
                            <div class="flex items-baseline gap-2 flex-wrap">
                                <span class="text-xl font-black text-slate-900">${formatPrice(p.price)} <span class="text-xs">ج.م</span></span>
                                ${discount > 0 ? `<span class="text-xs text-slate-400 line-through font-bold">${formatPrice(p.original_price)} ج.م</span>` : ''}
                            </div>
                            ${sizeSelectHtml}
                            ${colorSelectHtml}
                            <div class="text-xs font-extrabold ${p.in_stock ? 'text-emerald-600' : 'text-red-600'}">
                                ${p.in_stock ? 'متوفر' : 'غير متوفر حالياً'}
                            </div>
                            ${inspection
                                ? `<button onclick="openInspectionModal('${p.id}')" class="btn-blue w-full py-2 px-3 rounded-lg text-xs font-black">
                                    <i class="fa-solid fa-calendar-check ml-1"></i> طلب معاينة
                                   </button>`
                                : `<div class="flex items-center gap-2">
                                    <div class="flex items-center border border-slate-300 rounded-lg bg-slate-50">
                                        <button type="button" onclick="changeCardQty('${p.id}', -1)" class="px-2.5 py-1.5 font-black">-</button>
                                        <input type="text" id="qty_${p.id}" value="1" readonly class="w-8 text-center text-xs font-black bg-transparent">
                                        <button type="button" onclick="changeCardQty('${p.id}', 1)" class="px-2.5 py-1.5 font-black">+</button>
                                    </div>
                                    <button onclick="addToCart('${p.id}')" ${!p.in_stock ? 'disabled' : ''}
                                            class="flex-1 py-2 px-3 rounded-lg text-xs font-extrabold ${p.in_stock ? 'btn-orange' : 'bg-slate-200 text-slate-400'}">
                                        أضف للعربة
                                    </button>
                                   </div>`
                            }
                        </div>
                    </div>
                </div>`;
            }).join('');
        }

        function changeCardQty(id, delta) {
            const inp = document.getElementById(`qty_${id}`);
            let v = parseInt(inp.value) + delta;
            if (v < 1) v = 1;
            inp.value = v;
        }

        function openProductDetails(id) {
            const p = products.find(item => item.id === id);
            if (!p) return;
            const discount = calcDiscountPercent(p.original_price, p.price);
            const imgs = (p.images && p.images.length) ? p.images : ['https://via.placeholder.com/500'];
            const inspection = isInspectionCategory(p.category);
            const specsHtml = p.specs && Object.keys(p.specs).length > 0
                ? `<div class="mt-3">
                    <h4 class="font-extrabold text-xs text-slate-800 mb-1.5">المواصفات الفنية:</h4>
                    <table class="w-full text-xs border border-slate-200 rounded-lg overflow-hidden">
                        <tbody>
                            ${Object.entries(p.specs).map(([k, v], i) => `
                                <tr class="${i % 2 === 0 ? 'bg-slate-50' : 'bg-white'} border-b border-slate-200">
                                    <td class="p-2 font-bold text-slate-700 w-1/3">${k}</td>
                                    <td class="p-2 text-slate-600">${v}</td>
                                </tr>`).join('')}
                        </tbody>
                    </table>
                   </div>` : '';

            document.getElementById('productModalBody').innerHTML = `
                <div class="grid grid-cols-1 md:grid-cols-12 gap-6">
                    <div class="md:col-span-5 space-y-3">
                        <div class="bg-slate-100 border rounded-2xl h-72 w-full overflow-hidden">
                            <img id="modalMainImage" src="${imgs[0]}" class="w-full h-full object-cover">
                        </div>
                        <div class="flex gap-2 overflow-x-auto">
                            ${imgs.map(img => `<img src="${img}" onclick="document.getElementById('modalMainImage').src='${img}'" class="w-16 h-16 object-cover bg-slate-50 border rounded-lg cursor-pointer">`).join('')}
                        </div>
                    </div>
                    <div class="md:col-span-7 space-y-3">
                        <h2 class="text-xl font-black text-slate-900">${p.name}</h2>
                        <div class="bg-slate-50 p-4 rounded-xl border space-y-1">
                            ${discount > 0 ? `<div class="text-sm text-slate-400 line-through font-bold">السعر الأصلي: ${formatPrice(p.original_price)} ج.م</div>` : ''}
                            <div class="text-2xl font-black text-slate-900">${formatPrice(p.price)} ج.م</div>
                            <div class="text-xs font-extrabold ${p.in_stock ? 'text-emerald-600' : 'text-red-600'}">${p.in_stock ? 'متوفر' : 'غير متوفر حالياً'}</div>
                        </div>
                        <p class="text-sm text-slate-700">${p.description || ''}</p>
                        ${specsHtml}
                        ${inspection
                            ? `<button onclick="closeModal('productModal'); openInspectionModal('${p.id}')" class="btn-blue px-6 py-3 rounded-xl font-extrabold text-sm">طلب معاينة</button>`
                            : `<button onclick="addToCart('${p.id}', 1); closeModal('productModal')" ${!p.in_stock ? 'disabled' : ''} class="btn-orange px-6 py-3 rounded-xl font-extrabold text-sm">إضافة إلى عربة التسوق</button>`
                        }
                    </div>
                </div>`;
            openModal('productModal');
        }

        function openInspectionModal(id) {
            const p = products.find(item => item.id === id);
            if (!p) return;
            document.getElementById('inspItemId').value = p.id;
            document.getElementById('inspItemName').innerText = `${p.category} - ${p.name}`;
            openModal('inspectionModal');
        }

        async function submitInspectionRequest() {
            if (!requireVerifiedGoogleLogin('إرسال طلب المعاينة')) return;
            const itemId = document.getElementById('inspItemId').value;
            const item = products.find(x => x.id === itemId);
            const name = document.getElementById('inspName').value.trim();
            const phone = document.getElementById('inspPhone').value.trim();
            const dateVal = document.getElementById('inspDate').value;
            const notes = document.getElementById('inspNotes').value.trim();

            if (!name || !phone || !dateVal) {
                alert('يرجى إدخال الاسم ورقم الهاتف وتاريخ المعاينة.');
                return;
            }

            const res = await fetch('/api/inspections', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    item_id: itemId,
                    item_name: item ? item.name : '',
                    category: item ? item.category : '',
                    customer_name: name,
                    phone,
                    appointment_date: dateVal,
                    notes,
                    user_email: currentUser.email
                })
            });
            const data = await res.json();
            if (data.status === 'success') {
                closeModal('inspectionModal');
                showToast(`تم تسجيل طلب المعاينة رقم ${data.inspection.inspection_id}`);
            }
        }

        function addToCart(id, customQty = null) {
            const p = products.find(item => item.id === id);
            if (!p || !p.in_stock || isInspectionCategory(p.category)) return;
            const qty = customQty || parseInt(document.getElementById(`qty_${id}`)?.value || 1);
            const size = document.getElementById(`size_${id}`)?.value || '';
            const color = document.getElementById(`color_${id}`)?.value || '';
            const key = `${p.id}_${size}_${color}`;

            const existing = cart.find(c => c.key === key);
            if (existing) existing.qty += qty;
            else cart.push({
                key,
                id: p.id,
                name: p.name,
                price: p.price,
                image: p.images[0],
                qty,
                size,
                color
            });
            localStorage.setItem('yexora_cart', JSON.stringify(cart));
            updateBadges();
            showToast('تمت الإضافة إلى العربة');
        }

        function toggleWishlist(id) {
            if (wishlist.includes(id)) wishlist = wishlist.filter(x => x !== id);
            else wishlist.push(id);
            localStorage.setItem('yexora_wishlist', JSON.stringify(wishlist));
            updateBadges();
            applyFilters();
        }

        function updateBadges() {
            document.getElementById('cartBadge').innerText = cart.reduce((a, b) => a + b.qty, 0);
            document.getElementById('wishlistBadge').innerText = wishlist.length;
        }

        function togglePaymentDetailsBox() {
            const method = document.getElementById('chkPaymentMethod').value;
            const box = document.getElementById('paymentTransferBox');
            const label = document.getElementById('paymentTransferTitle');
            if (method === 'wallet') {
                box.classList.remove('hidden');
                label.innerText = `تحويل محفظة إلكترونية إلى رقم: ${PAYMENT_PHONE}`;
            } else if (method === 'instapay') {
                box.classList.remove('hidden');
                label.innerText = `تحويل إنستا باي (InstaPay) إلى رقم: ${PAYMENT_PHONE}`;
            } else {
                box.classList.add('hidden');
            }
        }

        function openCartModal() {
            const body = document.getElementById('cartModalBody');
            if (cart.length === 0) {
                body.innerHTML = `<div class="text-center py-10 font-bold text-slate-600">عربة التسوق فارغة حالياً.</div>`;
                openModal('cartModal');
                return;
            }
            const total = cart.reduce((s, i) => s + (i.price * i.qty), 0);
            const govOptions = EGYPT_GOVERNORATES.map(g => `<option value="${g}">${g}</option>`).join('');

            body.innerHTML = `
                <div class="grid grid-cols-1 lg:grid-cols-12 gap-6">
                    <div class="lg:col-span-7 space-y-3">
                        ${cart.map((item, idx) => `
                            <div class="flex items-center gap-3 bg-slate-50 p-3 rounded-xl border">
                                <img src="${item.image}" class="w-16 h-16 object-cover bg-white rounded border">
                                <div class="flex-1">
                                    <div class="font-bold text-sm">${item.name}</div>
                                    <div class="text-[11px] text-slate-600 font-bold">
                                        ${item.size ? `المقاس: ${SIZE_LABELS[item.size] || item.size}` : ''}
                                        ${item.color ? ` | اللون: ${item.color}` : ''}
                                    </div>
                                    <div class="text-xs font-black text-sky-700">${formatPrice(item.price)} ج.م × ${item.qty}</div>
                                </div>
                                <button onclick="cart.splice(${idx},1); localStorage.setItem('yexora_cart', JSON.stringify(cart)); updateBadges(); openCartModal();" class="text-red-600 text-xs font-bold">حذف</button>
                            </div>
                        `).join('')}
                        <div class="bg-sky-50 p-3 rounded-xl font-black text-base text-slate-900">
                            الإجمالي: <span class="text-orange-600">${formatPrice(total)} ج.م</span>
                        </div>
                    </div>

                    <div class="lg:col-span-5 bg-slate-50 p-4 rounded-xl border space-y-3">
                        <h3 class="font-extrabold text-sm text-slate-900">بيانات التوصيل وطريقة الدفع</h3>
                        <div>
                            <label class="block text-xs font-bold text-slate-700 mb-1">الاسم بالكامل *</label>
                            <input type="text" id="chkName" class="w-full bg-white border rounded-lg px-3 py-2 text-sm outline-none">
                        </div>
                        <div>
                            <label class="block text-xs font-bold text-slate-700 mb-1">رقم الهاتف *</label>
                            <input type="tel" id="chkPhone" placeholder="01xxxxxxxxx" class="w-full bg-white border rounded-lg px-3 py-2 text-sm outline-none">
                        </div>
                        <div>
                            <label class="block text-xs font-bold text-slate-700 mb-1">المحافظة *</label>
                            <select id="chkGovernorate" class="w-full bg-white border rounded-lg px-3 py-2 text-sm font-bold outline-none">
                                <option value="">-- اختر المحافظة --</option>
                                ${govOptions}
                            </select>
                        </div>
                        <div>
                            <label class="block text-xs font-bold text-slate-700 mb-1">المدينة / المنطقة *</label>
                            <input type="text" id="chkCity" class="w-full bg-white border rounded-lg px-3 py-2 text-sm outline-none">
                        </div>
                        <div>
                            <label class="block text-xs font-bold text-slate-700 mb-1">العنوان بالتفصيل *</label>
                            <textarea id="chkDetails" rows="2" class="w-full bg-white border rounded-lg px-3 py-2 text-sm outline-none"></textarea>
                        </div>
                        <div>
                            <label class="block text-xs font-bold text-slate-700 mb-1">طريقة الدفع *</label>
                            <select id="chkPaymentMethod" onchange="togglePaymentDetailsBox()" class="w-full bg-white border rounded-lg px-3 py-2 text-sm font-bold outline-none">
                                <option value="cash">كاش عند الاستلام</option>
                                <option value="wallet">محفظة إلكترونية (01098132500)</option>
                                <option value="instapay">إنستا باي InstaPay (01098132500)</option>
                            </select>
                        </div>
                        <div id="paymentTransferBox" class="hidden bg-amber-50 border border-amber-300 rounded-lg p-3 space-y-2">
                            <div id="paymentTransferTitle" class="text-xs font-black text-amber-900"></div>
                            <input type="text" id="chkPaymentRef" placeholder="رقم المرجع أو رقم المحفظة المحول منها"
                                   class="w-full bg-white border rounded-lg px-3 py-1.5 text-xs outline-none">
                        </div>
                        <button onclick="submitOrder(${total})" class="btn-orange w-full py-2.5 rounded-xl font-black text-sm">
                            تأكيد الطلب (${formatPrice(total)} ج.م)
                        </button>
                    </div>
                </div>`;
            openModal('cartModal');
        }

        async function submitOrder(total) {
            if (!requireVerifiedGoogleLogin('إتمام الطلب')) return;

            const name = document.getElementById('chkName').value.trim();
            const phone = document.getElementById('chkPhone').value.trim();
            const governorate = document.getElementById('chkGovernorate').value.trim();
            const city = document.getElementById('chkCity').value.trim();
            const details = document.getElementById('chkDetails').value.trim();
            const paymentMethod = document.getElementById('chkPaymentMethod').value;
            const paymentRef = (document.getElementById('chkPaymentRef')?.value || '').trim();

            if (!name || !phone || !governorate || !city || !details) {
                alert('يرجى إدخال الاسم ورقم الهاتف واختيار المحافظة وإدخال المدينة وتفاصيل العنوان بالكامل.');
                return;
            }
            if ((paymentMethod === 'wallet' || paymentMethod === 'instapay') && !paymentRef) {
                alert(`يرجى إدخال مرجع التحويل إلى الرقم ${PAYMENT_PHONE}.`);
                return;
            }

            const fullAddress = `${governorate} - ${city} - ${details}`;
            const res = await fetch('/api/orders', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    customer_name: name,
                    phone,
                    governorate,
                    city,
                    address_details: details,
                    address: fullAddress,
                    payment_method: paymentMethod,
                    payment_phone: paymentMethod === 'cash' ? '' : PAYMENT_PHONE,
                    payment_ref: paymentRef,
                    user_email: currentUser.email,
                    items: cart,
                    total
                })
            });
            const data = await res.json();
            if (data.status === 'success') {
                myOrderIds.unshift(data.order.order_id);
                localStorage.setItem('yexora_my_orders', JSON.stringify(myOrderIds));
                cart = [];
                localStorage.setItem('yexora_cart', '[]');
                updateBadges();
                document.getElementById('cartModalBody').innerHTML = `
                    <div class="text-center py-8 space-y-3">
                        <div class="w-14 h-14 bg-emerald-100 text-emerald-600 rounded-full flex items-center justify-center mx-auto text-2xl">
                            <i class="fa-solid fa-check"></i>
                        </div>
                        <h3 class="text-xl font-black text-slate-900">تم تسجيل طلبك وحالته الآن: قيد المراجعة</h3>
                        <p class="text-sm text-slate-600">رقم الطلب: <strong class="text-orange-600 font-mono">${data.order.order_id}</strong></p>
                        <button onclick="closeModal('cartModal')" class="bg-slate-200 px-5 py-2 rounded-xl text-xs font-bold">متابعة التسوق</button>
                    </div>`;
            }
        }

        async function openTrackModal(prefillId = '') {
            openModal('trackModal');
            const inp = document.getElementById('trackOrderIdInput');
            if (prefillId) inp.value = prefillId;
            await runOrderTracking();
        }

        const SUPPORT_PHONE = "01156994919";
        let trackedOrdersCache = [];

        function openSupportModal() {
            openModal('supportModal');
        }

        function copySupportPhone() {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(SUPPORT_PHONE).then(() => {
                    showToast('تم نسخ رقم خدمة العملاء: 01156994919');
                }).catch(() => {
                    showToast('رقم خدمة العملاء: 01156994919');
                });
            } else {
                showToast('رقم خدمة العملاء: 01156994919');
            }
        }

        function getPaymentMethodLabel(method) {
            if (method === 'wallet') return 'محفظة إلكترونية';
            if (method === 'instapay') return 'إنستا باي (InstaPay)';
            return 'كاش عند الاستلام';
        }

        async function runOrderTracking() {
            const queryId = document.getElementById('trackOrderIdInput').value.trim().toUpperCase();
            const res = await fetch('/api/orders?include_archive=1');
            const allOrders = await res.json();
            trackedOrdersCache = allOrders;
            const area = document.getElementById('trackResultsArea');

            let matched = queryId
                ? allOrders.filter(o => String(o.order_id || '').toUpperCase() === queryId)
                : (myOrderIds.length ? allOrders.filter(o => myOrderIds.includes(o.order_id)) : allOrders.slice(-3));

            if (!matched.length) {
                area.innerHTML = `<div class="text-center py-8 text-sm text-slate-500 font-bold">لم يتم العثور على طلب بهذا الرقم.</div>`;
                return;
            }

            area.innerHTML = matched.slice().reverse().map(o => {
                const isDelivery = o.status === 'out_for_delivery';
                const isCancelled = o.status === 'cancelled';
                const badgeClass = isCancelled ? 'bg-red-600' : (isDelivery ? 'bg-emerald-600' : 'bg-orange-500');
                const deliveryNote = isDelivery
                    ? `<div class="bg-emerald-50 border border-emerald-200 text-emerald-900 rounded-lg p-2 text-xs font-extrabold">
                         <i class="fa-solid fa-truck-fast ml-1"></i> سيصل اليوم${o.delivery_window ? ` — ميعاد التوصيل: ${o.delivery_window}` : ''}
                       </div>`
                    : (o.delivery_window ? `<div class="text-xs text-sky-800 font-bold"><strong>ميعاد التوصيل المحدد:</strong> ${o.delivery_window}</div>` : '');

                return `
                <div onclick="openOrderDetailsModal('${o.order_id}')"
                     class="bg-slate-50 hover:bg-sky-50/70 border border-slate-200 hover:border-sky-400 rounded-xl p-4 space-y-2 cursor-pointer transition">
                    <div class="flex justify-between items-center border-b pb-2">
                        <span class="font-black text-sm text-slate-900">طلب #${o.order_id}</span>
                        <span class="${badgeClass} text-white text-xs font-black px-3 py-1 rounded-full">${getOrderStatusLabel(o.status)}</span>
                    </div>
                    ${deliveryNote}
                    <div class="flex flex-wrap justify-between gap-2 text-xs text-slate-600">
                        <span><strong>تاريخ الطلب:</strong> ${o.created_at || '-'}</span>
                        <span class="font-black text-orange-600">الإجمالي: ${formatPrice(o.total || 0)} ج.م</span>
                    </div>
                    <div class="text-[11px] text-sky-700 font-bold pt-1">
                        <i class="fa-solid fa-up-right-from-square ml-1"></i> اضغط لفتح نافذة تفاصيل الطلب وحالته وإمكانية الإلغاء
                    </div>
                </div>`;
            }).join('');
        }

        async function openOrderDetailsModal(orderId) {
            let order = trackedOrdersCache.find(o => o.order_id === orderId);
            if (!order) {
                const res = await fetch('/api/orders?include_archive=1');
                const allOrders = await res.json();
                trackedOrdersCache = allOrders;
                order = allOrders.find(o => o.order_id === orderId);
            }
            if (!order) return;

            const isDelivery = order.status === 'out_for_delivery';
            const isCancelled = order.status === 'cancelled';
            const canCancel = !isDelivery && !isCancelled && order.status !== 'completed' && isSameDayOrder(order.created_at);
            const badgeClass = isCancelled ? 'bg-red-600' : (isDelivery ? 'bg-emerald-600' : 'bg-orange-500');

            const itemsHtml = (order.items || []).length
                ? (order.items || []).map(item => `
                    <div class="flex items-center gap-3 bg-slate-50 border rounded-xl p-2.5">
                        <img src="${item.image || 'https://via.placeholder.com/80'}" class="w-12 h-12 object-cover bg-white rounded border">
                        <div class="flex-1 min-w-0">
                            <div class="text-xs font-bold text-slate-900 line-clamp-1">${item.name}</div>
                            <div class="text-[11px] text-slate-500">
                                ${item.size ? `المقاس: ${SIZE_LABELS[item.size] || item.size}` : ''}
                                ${item.color ? ` • اللون: ${item.color}` : ''}
                                • الكمية: ${item.qty}
                            </div>
                        </div>
                        <div class="text-xs font-black text-sky-800">${formatPrice((item.price || 0) * (item.qty || 1))} ج.م</div>
                    </div>`).join('')
                : `<div class="text-xs text-slate-500">لا توجد عناصر مسجلة.</div>`;

            document.getElementById('orderDetailsTitle').innerHTML = `
                <i class="fa-solid fa-receipt text-orange-400"></i> تفاصيل الطلب #${order.order_id}
            `;

            document.getElementById('orderDetailsBody').innerHTML = `
                <div class="flex flex-wrap items-center justify-between gap-2 bg-slate-50 border rounded-xl p-3.5">
                    <div>
                        <div class="text-[11px] text-slate-500 font-bold">حالة الطلب الحالية</div>
                        <div class="text-xs text-slate-700 mt-0.5">تاريخ الإنشاء: <strong>${order.created_at || '-'}</strong></div>
                    </div>
                    <span class="${badgeClass} text-white text-xs font-black px-3.5 py-1.5 rounded-full">${getOrderStatusLabel(order.status)}</span>
                </div>

                ${isDelivery ? `
                    <div class="bg-emerald-50 border border-emerald-200 text-emerald-900 rounded-xl p-3 text-xs font-extrabold">
                        <i class="fa-solid fa-truck-fast ml-1"></i> سيصلك اليوم${order.delivery_window ? ` — ميعاد التوصيل: ${order.delivery_window}` : ''}
                    </div>` : (order.delivery_window ? `
                    <div class="bg-sky-50 border border-sky-200 text-sky-900 rounded-xl p-3 text-xs font-bold">
                        ميعاد التوصيل المحدد: ${order.delivery_window}
                    </div>` : '')}

                <div class="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                    <div class="bg-slate-50 border rounded-xl p-3 space-y-1">
                        <div class="font-black text-slate-800">بيانات العميل</div>
                        <div><strong>الاسم:</strong> ${order.customer_name || '-'}</div>
                        <div><strong>الهاتف:</strong> ${order.phone || '-'}</div>
                        <div><strong>العنوان:</strong> ${order.address || '-'}</div>
                    </div>
                    <div class="bg-slate-50 border rounded-xl p-3 space-y-1">
                        <div class="font-black text-slate-800">بيانات الدفع والإجمالي</div>
                        <div><strong>طريقة الدفع:</strong> ${getPaymentMethodLabel(order.payment_method)}</div>
                        ${order.payment_ref ? `<div><strong>مرجع التحويل:</strong> ${order.payment_ref}</div>` : ''}
                        <div class="text-sm font-black text-orange-600 pt-1">الإجمالي: ${formatPrice(order.total || 0)} ج.م</div>
                    </div>
                </div>

                <div class="space-y-2">
                    <div class="text-xs font-black text-slate-800">المنتجات المطلوبة</div>
                    ${itemsHtml}
                </div>

                ${isCancelled && order.cancel_reason ? `
                    <div class="bg-red-50 border border-red-200 text-red-800 rounded-xl p-3 text-xs font-bold">
                        سبب الإلغاء: ${order.cancel_reason} ${order.cancelled_at ? `(${order.cancelled_at})` : ''}
                    </div>` : ''}

                <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t">
                    <button type="button" onclick="closeModal('orderDetailsModal'); openSupportModal();"
                            class="bg-slate-100 hover:bg-slate-200 text-slate-800 px-3.5 py-2 rounded-xl text-xs font-bold">
                        <i class="fa-solid fa-headset text-orange-500 ml-1"></i> خدمة العملاء (01156994919)
                    </button>
                    ${canCancel ? `
                        <button type="button" onclick="cancelOrderByCustomer('${order.order_id}', true)"
                                class="bg-red-600 hover:bg-red-500 text-white px-4 py-2 rounded-xl text-xs font-black">
                            <i class="fa-solid fa-ban ml-1"></i> إلغاء الطلب
                        </button>` : `
                        <span class="text-xs text-slate-500 font-bold">
                            ${isCancelled ? 'الطلب ملغي' : (isDelivery ? 'لا يمكن الإلغاء بعد خروج الطلب للتوصيل' : 'الإلغاء متاح خلال نفس اليوم فقط')}
                        </span>`}
                </div>
            `;
            openModal('orderDetailsModal');
        }

        async function cancelOrderByCustomer(orderId, fromDetailsModal = false) {
            const reason = prompt('سبب إلغاء الطلب (اختياري):', 'إلغاء خلال نفس اليوم');
            if (reason === null) return;
            const res = await fetch(`/api/orders/${encodeURIComponent(orderId)}/cancel`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ reason })
            });
            const data = await res.json();
            if (!res.ok || data.status !== 'success') {
                alert(data.message || 'تعذر إلغاء الطلب.');
                return;
            }
            showToast(`تم إلغاء الطلب #${orderId}`);
            await runOrderTracking();
            if (fromDetailsModal) {
                await openOrderDetailsModal(orderId);
            }
        }

        function openWishlistModal() {
            const favs = products.filter(p => wishlist.includes(p.id));
            document.getElementById('wishlistModalBody').innerHTML = favs.length
                ? favs.map(p => `
                    <div class="flex items-center justify-between bg-slate-50 p-3 rounded-xl border mb-2">
                        <div class="flex items-center gap-3">
                            <img src="${p.images[0]}" class="w-14 h-14 object-cover bg-white rounded border">
                            <div>
                                <div class="font-bold text-xs">${p.name}</div>
                                <div class="text-xs font-black text-orange-600">${formatPrice(p.price)} ج.م</div>
                            </div>
                        </div>
                        ${isInspectionCategory(p.category)
                            ? `<button onclick="closeModal('wishlistModal'); openInspectionModal('${p.id}')" class="btn-blue px-3 py-1.5 rounded-lg text-xs font-bold">طلب معاينة</button>`
                            : `<button onclick="addToCart('${p.id}', 1)" class="btn-orange px-3 py-1.5 rounded-lg text-xs font-bold">أضف للعربة</button>`
                        }
                    </div>`).join('')
                : `<div class="text-center py-8 text-slate-500 text-sm">قائمة المفضلة فارغة.</div>`;
            openModal('wishlistModal');
        }

        function toggleAdminCategoryFields() {
            const cat = document.getElementById('admCategory').value;
            document.getElementById('admMobileColorsBox').classList.toggle('hidden', !isMobileCategory(cat));
            document.getElementById('admClothingSizesBox').classList.toggle('hidden', !isClothingCategory(cat));
        }

        async function openAdminPanel() {
            document.getElementById('storefrontView').style.display = 'none';
            const adminPage = document.getElementById('adminFullPage');
            adminPage.style.display = 'block';
            await fetchSettings();
            if (!products.length) {
                try {
                    const res = await fetch('/api/products');
                    products = await res.json();
                } catch (e) {}
            }
            switchAdminTab('products');
            resetAdminForm();
            renderAdminProducts();
            loadAdminOrders();
            loadAdminArchive();
            loadAdminInspections();
            window.scrollTo(0, 0);
        }

        function exitAdminFullPage() {
            const adminPage = document.getElementById('adminFullPage');
            adminPage.style.display = 'none';
            document.getElementById('storefrontView').style.display = 'flex';
            fetchProducts();
        }

        function switchAdminTab(tab) {
            const tabConfig = {
                products: { id: 'adminTabProducts', display: 'grid', btn: 'adminTabBtnProducts', activeCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-sky-600 text-white', idleCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-slate-300 hover:bg-slate-700' },
                orders: { id: 'adminTabOrders', display: 'block', btn: 'adminTabBtnOrders', activeCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-sky-600 text-white', idleCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-slate-300 hover:bg-slate-700' },
                archive: { id: 'adminTabArchive', display: 'block', btn: 'adminTabBtnArchive', activeCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-orange-600 text-white', idleCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-orange-300 hover:bg-slate-700' },
                inspections: { id: 'adminTabInspections', display: 'block', btn: 'adminTabBtnInspections', activeCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-sky-600 text-white', idleCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-emerald-300 hover:bg-slate-700' },
                security: { id: 'adminTabSecurity', display: 'grid', btn: 'adminTabBtnSecurity', activeCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-sky-600 text-white', idleCls: 'px-3.5 py-1.5 rounded-lg text-xs sm:text-sm font-bold bg-slate-800 text-amber-300 hover:bg-slate-700' }
            };

            Object.entries(tabConfig).forEach(([key, cfg]) => {
                const el = document.getElementById(cfg.id);
                const btn = document.getElementById(cfg.btn);
                if (key === tab) {
                    if (el) el.style.display = cfg.display;
                    if (btn) btn.className = cfg.activeCls;
                } else {
                    if (el) el.style.display = 'none';
                    if (btn) btn.className = cfg.idleCls;
                }
            });

            if (tab === 'products') renderAdminProducts();
            if (tab === 'orders') loadAdminOrders();
            if (tab === 'archive') loadAdminArchive();
            if (tab === 'inspections') loadAdminInspections();
        }

        function handleAdminImageUpload(e) {
            for (let file of e.target.files) {
                const reader = new FileReader();
                reader.onload = ev => {
                    adminTempImages.push(ev.target.result);
                    renderAdminImagesPreview();
                };
                reader.readAsDataURL(file);
            }
        }

        function addImageUrlToPreview() {
            const inp = document.getElementById('admImageUrl');
            if (inp.value.trim()) {
                adminTempImages.push(inp.value.trim());
                inp.value = '';
                renderAdminImagesPreview();
            }
        }

        function renderAdminImagesPreview() {
            document.getElementById('admImagesPreview').innerHTML = adminTempImages.map((img, i) => `
                <div class="relative w-14 h-14 bg-slate-900 rounded border overflow-hidden">
                    <img src="${img}" class="w-full h-full object-cover">
                    <button type="button" onclick="adminTempImages.splice(${i},1); renderAdminImagesPreview();" class="absolute top-0.5 right-0.5 bg-red-600 text-white w-4 h-4 rounded-full text-[10px]">×</button>
                </div>`).join('');
        }

        function resetAdminForm() {
            document.getElementById('editProductId').value = '';
            document.getElementById('admName').value = '';
            document.getElementById('admBrand').value = '';
            document.getElementById('admCategory').value = 'إلكترونيات';
            document.getElementById('admOriginalPrice').value = '';
            document.getElementById('admPrice').value = '';
            document.getElementById('admDesc').value = '';
            document.getElementById('admCustomMobileColor').value = '';
            document.getElementById('admInStock').checked = true;
            document.getElementById('admFlashDeal').checked = false;
            document.getElementById('admHeroBanner').checked = false;
            document.querySelectorAll('.adm-mobile-color').forEach(el => el.checked = false);
            document.querySelectorAll('.adm-size-opt').forEach(el => el.checked = true);
            adminTempImages = [];
            renderAdminImagesPreview();
            toggleAdminCategoryFields();
        }

        function editAdminProduct(id) {
            const p = products.find(x => x.id === id);
            if (!p) return;
            switchAdminTab('products');
            document.getElementById('editProductId').value = p.id;
            document.getElementById('admName').value = p.name;
            document.getElementById('admBrand').value = p.brand || '';
            document.getElementById('admCategory').value = p.category;
            document.getElementById('admOriginalPrice').value = p.original_price || '';
            document.getElementById('admPrice').value = p.price;
            document.getElementById('admDesc').value = p.description || '';
            document.getElementById('admInStock').checked = p.in_stock;
            document.getElementById('admFlashDeal').checked = p.is_flash_deal;
            document.getElementById('admHeroBanner').checked = !!p.is_hero_banner;
            document.querySelectorAll('.adm-mobile-color').forEach(el => {
                el.checked = (p.available_colors || []).includes(el.value);
            });
            document.querySelectorAll('.adm-size-opt').forEach(el => {
                el.checked = (p.sizes || []).includes(el.value);
            });
            adminTempImages = [...(p.images || [])];
            renderAdminImagesPreview();
            toggleAdminCategoryFields();
            window.scrollTo(0, 0);
        }

        async function saveAdminProduct() {
            const id = document.getElementById('editProductId').value;
            const name = document.getElementById('admName').value.trim();
            const category = document.getElementById('admCategory').value;
            const price = parseFloat(document.getElementById('admPrice').value);
            const origPrice = parseFloat(document.getElementById('admOriginalPrice').value) || price;
            if (!name || !price) {
                alert('يرجى إدخال اسم الصنف والسعر.');
                return;
            }

            let colors = Array.from(document.querySelectorAll('.adm-mobile-color:checked')).map(el => el.value);
            const customColor = document.getElementById('admCustomMobileColor').value.trim();
            if (customColor) colors.push(customColor);

            const sizes = isClothingCategory(category)
                ? Array.from(document.querySelectorAll('.adm-size-opt:checked')).map(el => el.value)
                : [];

            const payload = {
                id: id || undefined,
                name,
                brand: document.getElementById('admBrand').value.trim() || 'YEXORA',
                category,
                original_price: origPrice,
                price,
                description: document.getElementById('admDesc').value.trim(),
                in_stock: document.getElementById('admInStock').checked,
                is_flash_deal: document.getElementById('admFlashDeal').checked,
                is_hero_banner: document.getElementById('admHeroBanner').checked,
                available_colors: isMobileCategory(category) ? colors : [],
                sizes,
                images: adminTempImages.length ? adminTempImages : ['https://via.placeholder.com/400']
            };
            const res = await fetch('/api/products', {
                method: id ? 'PUT' : 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const data = await res.json();
            if (!res.ok || data.status === 'error') {
                alert(data.message || 'تعذر حفظ الصنف.');
                return;
            }
            resetAdminForm();
            await fetchProducts();
            renderAdminProducts();
            showToast('تم حفظ الصنف بنجاح');
        }

        async function deleteAdminProduct(id) {
            const res = await fetch(`/api/products?id=${encodeURIComponent(id)}`, { method: 'DELETE' });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || data.status === 'error') {
                alert(data.message || 'تعذر حذف الصنف.');
                return;
            }
            await fetchProducts();
            renderAdminProducts();
            showToast('تم حذف الصنف نهائياً');
        }

        function renderAdminProducts() {
            const q = (document.getElementById('adminProductSearch')?.value || '').trim().toLowerCase();
            const list = products.filter(p => !q ||
                p.name.toLowerCase().includes(q) ||
                (p.category || '').toLowerCase().includes(q) ||
                (p.brand || '').toLowerCase().includes(q));
            document.getElementById('adminTotalProducts').innerText = `${list.length} من ${products.length} صنف`;
            document.getElementById('adminProductsList').innerHTML = list.map(p => `
                <div class="bg-slate-800 border border-slate-700 p-3 rounded-xl flex items-center justify-between gap-3">
                    <div class="flex items-center gap-3">
                        <img src="${(p.images && p.images[0]) || 'https://via.placeholder.com/100'}" class="w-12 h-12 object-cover bg-white rounded">
                        <div>
                            <div class="font-bold text-xs text-white line-clamp-1">${p.name}</div>
                            <div class="text-xs mt-1 text-orange-400 font-black">${formatPrice(p.price)} ج.م • ${p.category}</div>
                        </div>
                    </div>
                    <div class="flex gap-2">
                        <button onclick="editAdminProduct('${p.id}')" class="bg-sky-600 px-3 py-1.5 rounded-lg text-xs font-bold">تعديل</button>
                        <button onclick="deleteAdminProduct('${p.id}')" class="bg-red-600 px-3 py-1.5 rounded-lg text-xs font-bold">حذف</button>
                    </div>
                </div>`).join('');
        }

        async function loadAdminOrders() {
            const container = document.getElementById('adminOrdersList');
            try {
                const res = await fetch('/api/orders');
                const orders = await res.json();
                document.getElementById('adminOrdersCount').innerText = orders.length;
                if (!orders.length) {
                    container.innerHTML = `<div class="text-center py-8 text-slate-400 text-sm">لا توجد طلبات نشطة حتى الآن.</div>`;
                    return;
                }
                container.innerHTML = orders.slice().reverse().map(o => `
                    <div class="bg-slate-800 border border-slate-700 p-4 rounded-xl space-y-2 text-xs">
                        <div class="flex flex-wrap justify-between items-center border-b border-slate-700 pb-2 gap-2">
                            <span class="font-black text-orange-400 text-sm">طلب #${o.order_id}</span>
                            <span class="px-2.5 py-0.5 rounded font-bold ${o.status === 'cancelled' ? 'bg-red-600/30 text-red-300' : 'bg-sky-500/20 text-sky-300'}">${getOrderStatusLabel(o.status)}</span>
                            <span class="text-slate-400">${o.created_at}</span>
                        </div>
                        <div><strong class="text-sky-400">العميل:</strong> ${o.customer_name} - ${o.phone} (${o.user_email || ''})</div>
                        <div><strong class="text-sky-400">العنوان:</strong> ${o.address}</div>
                        <div><strong class="text-amber-400">الدفع:</strong> ${o.payment_method || 'cash'} ${o.payment_ref ? `- مرجع: ${o.payment_ref}` : ''}</div>
                        ${o.cancel_reason ? `<div class="text-red-300 font-bold"><strong>سبب الإلغاء:</strong> ${o.cancel_reason} (${o.cancelled_at || ''})</div>` : ''}
                        <div class="bg-slate-900 p-2.5 rounded-lg space-y-1">
                            ${(o.items || []).map(i => `<div>• ${i.name} ${i.size ? `[${i.size}]` : ''} ${i.color ? `[${i.color}]` : ''} (الكمية: ${i.qty})</div>`).join('')}
                        </div>
                        <div class="flex flex-wrap items-center gap-2 pt-1">
                            <input type="text" id="deliveryWin_${o.order_id}" value="${o.delivery_window || ''}"
                                   placeholder="ميعاد التوصيل (مثال: من 4 م إلى 7 م)"
                                   class="bg-slate-900 border border-slate-600 rounded-lg px-3 py-1.5 text-xs text-white outline-none focus:border-orange-500 min-w-[220px]">
                            <button onclick="setOrderStatus('${o.order_id}', 'prepared')" class="bg-emerald-600 text-white px-3 py-1.5 rounded-lg text-xs font-black">تم التحضير</button>
                            <button onclick="setOrderStatus('${o.order_id}', 'out_for_delivery')" class="bg-orange-500 text-white px-3 py-1.5 rounded-lg text-xs font-black">سيصلك اليوم (نقل للأرشيف)</button>
                        </div>
                    </div>`).join('');
            } catch (e) {
                container.innerHTML = `<div class="text-center py-8 text-red-400 text-sm">تعذر تحميل الطلبات.</div>`;
            }
        }

        async function loadAdminArchive() {
            const container = document.getElementById('adminArchiveList');
            try {
                const res = await fetch('/api/orders/archive');
                const archived = await res.json();
                document.getElementById('adminArchiveCount').innerText = archived.length;
                if (!archived.length) {
                    container.innerHTML = `<div class="text-center py-8 text-slate-400 text-sm">الأرشيف فارغ حالياً.</div>`;
                    return;
                }
                container.innerHTML = archived.slice().reverse().map(o => `
                    <div class="bg-slate-800 border border-orange-500/40 p-4 rounded-xl space-y-2 text-xs">
                        <div class="flex flex-wrap justify-between items-center border-b border-slate-700 pb-2 gap-2">
                            <span class="font-black text-orange-400 text-sm">طلب #${o.order_id}</span>
                            <span class="px-2.5 py-0.5 rounded font-bold bg-orange-500/20 text-orange-300">سيصلك اليوم</span>
                            <span class="text-slate-400">${o.archived_at || o.created_at}</span>
                        </div>
                        <div><strong class="text-sky-400">العميل:</strong> ${o.customer_name} - ${o.phone} (${o.user_email || ''})</div>
                        <div><strong class="text-sky-400">العنوان:</strong> ${o.address}</div>
                        ${o.delivery_window ? `<div><strong class="text-emerald-400">ميعاد التوصيل:</strong> ${o.delivery_window}</div>` : ''}
                        <div class="pt-1">
                            <button onclick="confirmCourierDelivered('${o.order_id}')" class="bg-emerald-600 hover:bg-emerald-500 text-white px-4 py-1.5 rounded-lg text-xs font-black">المندوب وصله</button>
                        </div>
                    </div>`).join('');
            } catch (e) {
                container.innerHTML = `<div class="text-center py-8 text-red-400 text-sm">تعذر تحميل الأرشيف.</div>`;
            }
        }

        async function loadAdminInspections() {
            const container = document.getElementById('adminInspectionsList');
            try {
                const res = await fetch('/api/inspections');
                const list = await res.json();
                document.getElementById('adminInspectionsCount').innerText = list.length;
                if (!list.length) {
                    container.innerHTML = `<div class="text-center py-8 text-slate-400 text-sm">لا توجد طلبات معاينة حالياً.</div>`;
                    return;
                }
                container.innerHTML = list.slice().reverse().map(item => `
                    <div class="bg-slate-800 border border-slate-700 p-4 rounded-xl space-y-1.5 text-xs">
                        <div class="flex justify-between font-black text-emerald-400">
                            <span>معاينة #${item.inspection_id} (${item.category})</span>
                            <span>${item.appointment_date}</span>
                        </div>
                        <div><strong>العنصر:</strong> ${item.item_name}</div>
                        <div><strong>العميل:</strong> ${item.customer_name} - ${item.phone} (${item.user_email || ''})</div>
                        ${item.notes ? `<div><strong>ملاحظات:</strong> ${item.notes}</div>` : ''}
                    </div>`).join('');
            } catch (e) {
                container.innerHTML = `<div class="text-center py-8 text-red-400 text-sm">تعذر تحميل طلبات المعاينة.</div>`;
            }
        }

        async function setOrderStatus(orderId, newStatus) {
            const winInput = document.getElementById(`deliveryWin_${orderId}`);
            const deliveryWindow = winInput ? winInput.value.trim() : '';
            if (newStatus === 'out_for_delivery' && !deliveryWindow) {
                alert('يرجى إدخال ميعاد التوصيل قبل نقل الطلب إلى "سيصلك اليوم".');
                return;
            }
            const res = await fetch(`/api/orders/${encodeURIComponent(orderId)}/status`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ status: newStatus, delivery_window: deliveryWindow })
            });
            if (res.ok) {
                showToast(newStatus === 'out_for_delivery' ? `تم نقل الطلب #${orderId} إلى الأرشيف مع ميعاد التوصيل` : `تم تحديث حالة الطلب #${orderId}`);
                loadAdminOrders();
                loadAdminArchive();
            }
        }

        async function confirmCourierDelivered(orderId) {
            const res = await fetch(`/api/orders/archive/${encodeURIComponent(orderId)}`, { method: 'DELETE' });
            if (res.ok) {
                showToast(`تم تأكيد وصول المندوب وحذف الطلب #${orderId}`);
                loadAdminArchive();
            }
        }

        function openModal(id) {
            const el = document.getElementById(id);
            el.classList.remove('hidden');
            el.classList.add('flex');
        }

        function closeModal(id) {
            const el = document.getElementById(id);
            el.classList.add('hidden');
            el.classList.remove('flex');
        }

        let secondsLeft = 5 * 3600 + 42 * 60 + 19;
        setInterval(() => {
            if (secondsLeft > 0) secondsLeft--;
            const h = String(Math.floor(secondsLeft / 3600)).padStart(2, '0');
            const m = String(Math.floor((secondsLeft % 3600) / 60)).padStart(2, '0');
            const s = String(secondsLeft % 60).padStart(2, '0');
            const el = document.getElementById('flashCountdown');
            if (el) el.innerText = `${h}:${m}:${s}`;
        }, 1000);

        fetchProducts();
    </script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)


@app.route("/api/settings", methods=["GET", "PUT"])
def api_settings():
    settings = load_json(SETTINGS_FILE, DEFAULT_SETTINGS)
    if request.method == "GET":
        return jsonify({"banner_duration_sec": int(settings.get("banner_duration_sec", 5))})
    payload = request.json or {}
    sec = max(2, min(120, int(payload.get("banner_duration_sec", 5))))
    settings["banner_duration_sec"] = sec
    save_json(SETTINGS_FILE, settings)
    return jsonify({"status": "success", "banner_duration_sec": sec})


@app.route("/api/admin/verify", methods=["POST"])
def api_admin_verify():
    settings = load_json(SETTINGS_FILE, DEFAULT_SETTINGS)
    entered = str((request.json or {}).get("password", ""))
    return jsonify({"valid": entered == str(settings.get("admin_password", "1"))})


@app.route("/api/admin/password", methods=["PUT"])
def api_admin_password():
    settings = load_json(SETTINGS_FILE, DEFAULT_SETTINGS)
    payload = request.json or {}
    current_pass = str(payload.get("current_password", ""))
    new_pass = str(payload.get("new_password", "")).strip()

    if current_pass != str(settings.get("admin_password", "1")):
        return jsonify({"status": "error", "message": "كلمة المرور الحالية غير صحيحة."}), 400
    if not new_pass:
        return jsonify({"status": "error", "message": "كلمة المرور الجديدة لا يمكن أن تكون فارغة."}), 400

    settings["admin_password"] = new_pass
    save_json(SETTINGS_FILE, settings)
    return jsonify({"status": "success"})


@app.route("/api/auth/send-code", methods=["POST"])
def api_auth_send_code():
    payload = request.json or {}
    email = str(payload.get("email", "")).strip().lower()
    store_password = str(payload.get("store_password", "")).strip()

    if not email.endswith("@gmail.com") or not store_password:
        return jsonify({"status": "error", "message": "الدخول متاح لحسابات Gmail فقط مع كلمة المرور."}), 400

    users = load_json(USERS_FILE, [])
    existing_user = next((u for u in users if u["email"] == email), None)
    if existing_user and existing_user.get("store_password") != store_password:
        return jsonify({"status": "error", "message": "كلمة المرور الخاصة بالمتجر غير مطابقة لهذا الحساب."}), 401

    code = f"{random.randint(100000, 999999)}"
    PENDING_VERIFICATIONS[email] = {
        "code": code,
        "store_password": store_password
    }

    sent, info_msg = send_gmail_verification_code(email, code)
    response_data = {"status": "success", "message": info_msg}
    if not sent:
        response_data["preview_code"] = code
    return jsonify(response_data)


@app.route("/api/auth/verify-code", methods=["POST"])
def api_auth_verify_code():
    payload = request.json or {}
    email = str(payload.get("email", "")).strip().lower()
    code = str(payload.get("code", "")).strip()

    pending = PENDING_VERIFICATIONS.get(email)
    if not pending or pending.get("code") != code:
        return jsonify({"status": "error", "message": "كود التأكيد غير صحيح."}), 400

    users = load_json(USERS_FILE, [])
    user = next((u for u in users if u["email"] == email), None)
    if user:
        user["store_password"] = pending["store_password"]
        user["verified"] = True
    else:
        users.append({
            "email": email,
            "store_password": pending["store_password"],
            "verified": True,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M")
        })
    save_json(USERS_FILE, users)
    PENDING_VERIFICATIONS.pop(email, None)
    return jsonify({"status": "success"})


@app.route("/api/products", methods=["GET", "POST", "PUT", "DELETE"])
def api_products():
    if request.method == "GET":
        if supabase_enabled():
            try:
                return jsonify(sb_fetch_products())
            except Exception as exc:
                return jsonify({"error": f"Supabase GET failed: {exc}"}), 500
        return jsonify(load_products_persistent())

    if request.method == "POST":
        data = request.json or {}
        new_id = f"prod_{uuid.uuid4().hex[:8]}"
        raw_images = data.get("images", []) or []
        uploaded_images = [upload_image_if_data_uri(img) for img in raw_images]

        new_product = {
            "id": new_id,
            "name": data.get("name"),
            "brand": data.get("brand", "YEXORA"),
            "category": data.get("category", "إلكترونيات"),
            "original_price": float(data.get("original_price", 0)),
            "price": float(data.get("price", 0)),
            "in_stock": bool(data.get("in_stock", True)),
            "is_flash_deal": bool(data.get("is_flash_deal", False)),
            "is_hero_banner": bool(data.get("is_hero_banner", False)),
            "available_colors": data.get("available_colors", []),
            "sizes": data.get("sizes", []),
            "rating": 5.0,
            "reviews_count": 1,
            "images": uploaded_images,
            "description": data.get("description", ""),
            "specs": data.get("specs", {})
        }

        if supabase_enabled():
            try:
                saved = sb_upsert_product(new_product)
                return jsonify({"status": "success", "product": saved})
            except Exception as exc:
                return jsonify({"status": "error", "message": f"Supabase POST failed: {exc}"}), 500

        deleted_ids = [pid for pid in load_json(DELETED_PRODUCTS_FILE, [], seed_if_missing=False) if pid != new_id]
        save_json(DELETED_PRODUCTS_FILE, deleted_ids)
        products = load_products_persistent()
        products.insert(0, new_product)
        save_json(DATA_FILE, products)
        return jsonify({"status": "success", "product": new_product})

    if request.method == "PUT":
        data = request.json or {}
        prod_id = data.get("id")
        if not prod_id:
            return jsonify({"status": "error", "message": "Missing id"}), 400

        raw_images = data.get("images")
        uploaded_images = [upload_image_if_data_uri(img) for img in raw_images] if raw_images else None

        if supabase_enabled():
            try:
                existing_rows = requests.get(
                    f"{SUPABASE_URL}/rest/v1/products?id=eq.{prod_id}&select=*",
                    headers=supabase_headers(),
                    timeout=15,
                ).json() or []
                current = normalize_product_row(existing_rows[0]) if existing_rows else {"id": prod_id}
                updated = {
                    "id": prod_id,
                    "name": data.get("name", current.get("name", "")),
                    "brand": data.get("brand", current.get("brand", "YEXORA")),
                    "category": data.get("category", current.get("category", "إلكترونيات")),
                    "original_price": float(data.get("original_price", current.get("original_price", 0))),
                    "price": float(data.get("price", current.get("price", 0))),
                    "in_stock": bool(data.get("in_stock", current.get("in_stock", True))),
                    "is_flash_deal": bool(data.get("is_flash_deal", current.get("is_flash_deal", False))),
                    "is_hero_banner": bool(data.get("is_hero_banner", current.get("is_hero_banner", False))),
                    "available_colors": data.get("available_colors", current.get("available_colors", [])),
                    "sizes": data.get("sizes", current.get("sizes", [])),
                    "rating": current.get("rating", 5.0),
                    "reviews_count": current.get("reviews_count", 1),
                    "images": uploaded_images if uploaded_images is not None else current.get("images", []),
                    "description": data.get("description", current.get("description", "")),
                    "specs": data.get("specs", current.get("specs", {})),
                }
                saved = sb_upsert_product(updated)
                return jsonify({"status": "success", "product": saved})
            except Exception as exc:
                return jsonify({"status": "error", "message": f"Supabase PUT failed: {exc}"}), 500

        products = load_products_persistent()
        for p in products:
            if p["id"] == prod_id:
                p["name"] = data.get("name", p["name"])
                p["brand"] = data.get("brand", p["brand"])
                p["category"] = data.get("category", p["category"])
                p["original_price"] = float(data.get("original_price", p["original_price"]))
                p["price"] = float(data.get("price", p["price"]))
                p["in_stock"] = bool(data.get("in_stock", p["in_stock"]))
                p["is_flash_deal"] = bool(data.get("is_flash_deal", p["is_flash_deal"]))
                p["is_hero_banner"] = bool(data.get("is_hero_banner", p.get("is_hero_banner", False)))
                p["available_colors"] = data.get("available_colors", p.get("available_colors", []))
                p["sizes"] = data.get("sizes", p.get("sizes", []))
                p["description"] = data.get("description", p["description"])
                if uploaded_images:
                    p["images"] = uploaded_images
                break
        save_json(DATA_FILE, products)
        return jsonify({"status": "success"})

    if request.method == "DELETE":
        prod_id = request.args.get("id")
        if prod_id:
            if supabase_enabled():
                try:
                    sb_delete_product(prod_id)
                    return jsonify({"status": "deleted"})
                except Exception as exc:
                    return jsonify({"status": "error", "message": f"Supabase DELETE failed: {exc}"}), 500
            deleted_ids = set(load_json(DELETED_PRODUCTS_FILE, [], seed_if_missing=False))
            deleted_ids.add(prod_id)
            save_json(DELETED_PRODUCTS_FILE, list(deleted_ids))
            products = [p for p in load_products_persistent() if p["id"] != prod_id]
            save_json(DATA_FILE, products)
        return jsonify({"status": "deleted"})


@app.route("/api/orders", methods=["GET", "POST"])
def api_orders():
    orders = load_json(ORDERS_FILE, [])

    if request.method == "GET":
        include_archive = request.args.get("include_archive", "").lower() in ("1", "true", "yes")
        if include_archive:
            archived = load_json(ARCHIVE_ORDERS_FILE, [])
            by_id = {}
            for o in archived:
                if o.get("order_id"):
                    by_id[o["order_id"]] = o
            for o in orders:
                if o.get("order_id"):
                    by_id[o["order_id"]] = o
            return jsonify(list(by_id.values()))
        return jsonify(orders)

    if request.method == "POST":
        data = request.json or {}
        new_order = {
            "order_id": f"YEX-{uuid.uuid4().hex[:6].upper()}",
            "customer_name": data.get("customer_name"),
            "phone": data.get("phone"),
            "governorate": data.get("governorate", ""),
            "city": data.get("city", ""),
            "address_details": data.get("address_details", ""),
            "address": data.get("address"),
            "payment_method": data.get("payment_method", "cash"),
            "payment_phone": data.get("payment_phone", ""),
            "payment_ref": data.get("payment_ref", ""),
            "user_email": data.get("user_email", ""),
            "items": data.get("items", []),
            "total": data.get("total", 0),
            "status": "pending",
            "delivery_window": "",
            "cancel_reason": "",
            "cancelled_at": "",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M")
        }
        orders.append(new_order)
        save_json(ORDERS_FILE, orders)
        return jsonify({"status": "success", "order": new_order})


@app.route("/api/orders/archive", methods=["GET"])
def api_orders_archive():
    return jsonify(load_json(ARCHIVE_ORDERS_FILE, []))


@app.route("/api/orders/archive/<order_id>", methods=["DELETE"])
def api_delete_archived_order(order_id):
    archived = load_json(ARCHIVE_ORDERS_FILE, [])
    updated = [o for o in archived if o.get("order_id") != order_id]
    save_json(ARCHIVE_ORDERS_FILE, updated)
    return jsonify({"status": "deleted"})


@app.route("/api/inspections", methods=["GET", "POST"])
def api_inspections():
    inspections = load_json(INSPECTIONS_FILE, [])
    if request.method == "GET":
        return jsonify(inspections)

    data = request.json or {}
    new_insp = {
        "inspection_id": f"INSP-{uuid.uuid4().hex[:6].upper()}",
        "item_id": data.get("item_id", ""),
        "item_name": data.get("item_name", ""),
        "category": data.get("category", ""),
        "customer_name": data.get("customer_name", ""),
        "phone": data.get("phone", ""),
        "appointment_date": data.get("appointment_date", ""),
        "notes": data.get("notes", ""),
        "user_email": data.get("user_email", ""),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M")
    }
    inspections.append(new_insp)
    save_json(INSPECTIONS_FILE, inspections)
    return jsonify({"status": "success", "inspection": new_insp})


@app.route("/api/orders/<order_id>/status", methods=["POST"])
def api_update_order_status(order_id):
    payload = request.json or {}
    new_status = str(payload.get("status", "")).strip()
    delivery_window = str(payload.get("delivery_window", "")).strip()
    allowed = {"pending", "prepared", "out_for_delivery", "completed"}
    if new_status not in allowed:
        return jsonify({"status": "error", "message": "حالة غير صالحة."}), 400

    orders = load_json(ORDERS_FILE, [])
    target = next((o for o in orders if o.get("order_id") == order_id), None)
    if not target:
        return jsonify({"status": "error", "message": "الطلب غير موجود."}), 404

    target["status"] = new_status
    if delivery_window:
        target["delivery_window"] = delivery_window
    if new_status == "out_for_delivery":
        target["archived_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        archived = load_json(ARCHIVE_ORDERS_FILE, [])
        archived = [o for o in archived if o.get("order_id") != order_id]
        archived.append(target)
        save_json(ARCHIVE_ORDERS_FILE, archived)
        orders = [o for o in orders if o.get("order_id") != order_id]

    save_json(ORDERS_FILE, orders)
    return jsonify({"status": "success", "status_value": new_status, "delivery_window": target.get("delivery_window", "")})


@app.route("/api/orders/<order_id>/cancel", methods=["POST"])
def api_cancel_order(order_id):
    payload = request.json or {}
    reason = str(payload.get("reason", "")).strip() or "إلغاء بواسطة العميل خلال نفس اليوم"

    orders = load_json(ORDERS_FILE, [])
    target = next((o for o in orders if o.get("order_id") == order_id), None)
    if not target:
        return jsonify({"status": "error", "message": "الطلب غير موجود أو تم نقله للتوصيل بالفعل."}), 404

    if target.get("status") in ("out_for_delivery", "completed", "cancelled"):
        return jsonify({"status": "error", "message": "لا يمكن إلغاء الطلب بعد خروجه للتوصيل."}), 400

    created_str = str(target.get("created_at", ""))
    today_str = datetime.now().strftime("%Y-%m-%d")
    if created_str and not created_str.startswith(today_str):
        return jsonify({"status": "error", "message": "انتهت فترة الإلغاء؛ يُسمح بإلغاء الطلب خلال نفس اليوم فقط."}), 400

    target["status"] = "cancelled"
    target["cancel_reason"] = reason
    target["cancelled_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    save_json(ORDERS_FILE, orders)
    return jsonify({"status": "success", "order": target})


if __name__ == "__main__":
    print("====================================================")
    print("YEXORA Store Server is running at: http://127.0.0.1:5000")
    print("Admin clicks: 12 | Default Admin Password: 1")
    print("====================================================")
    app.run(host="127.0.0.1", port=5000, debug=True)
