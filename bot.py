import os
import re
import asyncio
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    Message,
    WebAppInfo,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from aiogram.filters import CommandStart
from dotenv import load_dotenv
from database import (
    init_db,
    save_user_phone,
    get_user_phone,
    link_message_to_group,
    upsert_product,
    admin_update_product,
    delete_by_group_key,
    delete_by_product_id,
    get_all_products,
    create_order,
    get_orders_by_user,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
RAW_CHANNEL_ID = os.getenv("CHANNEL_ID", "@nurmarket8").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://example.com").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "917491857") or "917491857")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

album_buffer: dict[str, list[Message]] = {}
album_tasks: dict[str, asyncio.Task] = {}


async def keep_alive():
    url = os.getenv("WEBAPP_URL", "").strip()
    if not url.startswith("http"):
        return
    await asyncio.sleep(60)
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                async with session.get(url, timeout=15) as resp:
                    print(f"[keep_alive] {url} -> {resp.status}")
            except Exception as e:
                print(f"[keep_alive] xato: {e}")
            await asyncio.sleep(300)


def is_target_channel(chat_id: int, username: str | None) -> bool:
    if not RAW_CHANNEL_ID or RAW_CHANNEL_ID == "0":
        return True
    if RAW_CHANNEL_ID.startswith("@"):
        return bool(username and f"@{username.lower()}" == RAW_CHANNEL_ID.lower())
    try:
        return chat_id == int(RAW_CHANNEL_ID)
    except ValueError:
        return True


def extract_field(text: str, patterns: list[str]) -> str:
    for pat in patterns:
        match = re.search(pat, text, re.IGNORECASE | re.MULTILINE)
        if match:
            val = match.group(1).strip()
            if val:
                return val
    return ""


def parse_number(raw: str) -> int:
    if not raw:
        return 0
    normalized = re.sub(r"[.,]00\b", "", raw)
    digits = re.sub(r"\D", "", normalized)
    return int(digits) if digits else 0


def parse_post_text(text: str) -> dict:
    clean_text = text.strip()
    lines = [line.strip() for line in clean_text.split("\n") if line.strip()]

    category = extract_field(clean_text, [
        r"^(?:kategoriya|kategoriyasi|bo'lim|bo'limi|turkum)\s*[:\-–—]\s*([^\n]+)",
    ])
    if not category and lines:
        first_line = lines[0]
        if not re.match(
            r"^(nomi|nom|tovar\s*nomi|mahsulot\s*nomi|narxi|narx|eski\s*narxi|eski\s*narx|skidka|sikitga|chegirma|tarkibi|tarkib|qo'shimcha\s*izoh|qo'shimcha|izoh)\s*[:\-–—]",
            first_line,
            re.I,
        ):
            category = first_line
    category = (category or "Umumiy").strip()

    title = extract_field(clean_text, [
        r"(?:tovar\s*nomi|mahsulot\s*nomi|nomi|nom|title)\s*[:\-–—]\s*(.+)",
    ])
    if not title:
        for line in lines[1:]:
            if not re.match(
                r"^(kategoriya|kategoriyasi|bo'lim|narxi|narx|eski\s*narxi|eski\s*narx|skidka|sikitga|chegirma|tarkibi|tarkib|qo'shimcha\s*izoh|qo'shimcha|izoh)\s*[:\-–—]",
                line,
                re.I,
            ):
                title = line
                break
    title = (title or "Yangi mahsulot")[:120]

    price_str = extract_field(clean_text, [
        r"(?:narxi|narx|price)\s*[:\-–—]?\s*([0-9][0-9\s\.,]{1,15})",
    ])
    if not price_str:
        any_price = re.search(r"([0-9][0-9\s\.,]{2,15})\s*(?:so'm|som|sum|uzs|\$)", clean_text, re.IGNORECASE)
        if any_price:
            price_str = any_price.group(1)
    price = parse_number(price_str)

    old_price_str = extract_field(clean_text, [
        r"(?:eski\s*narxi|eski\s*narx|old\s*price)\s*[:\-–—]?\s*([0-9][0-9\s\.,]{1,15})",
    ])
    old_price = parse_number(old_price_str)

    disc_str = extract_field(clean_text, [
        r"(?:skidka|sikitga|chegirma|discount)\s*[:\-–—]?\s*([0-9]{1,2})\s*%?",
    ])
    discount_pct = int(disc_str) if disc_str.isdigit() else 0
    if discount_pct > 99:
        discount_pct = 99

    composition = extract_field(clean_text, [
        r"(?:tarkibi|tarkib|sostav|materiali|material)\s*[:\-–—]\s*(.+)",
    ])

    note = extract_field(clean_text, [
        r"(?:qo'shimcha\s*izoh|qo'shimcha|izoh|izohi|tavsif|malumot|ma'lumot)\s*[:\-–—]\s*(.+)",
    ])

    return {
        "title": title,
        "category": category,
        "price": price,
        "old_price": old_price,
        "discount_pct": discount_pct,
        "composition": composition,
        "note": note,
        "description": clean_text,
    }


async def flush_album(group_key: str, is_edit: bool = False):
    await asyncio.sleep(0.7)
    messages = album_buffer.pop(group_key, [])
    album_tasks.pop(group_key, None)
    if not messages:
        return

    messages.sort(key=lambda m: m.message_id)
    combined_text = ""
    images: list[str] = []
    first_msg = messages[0]

    for m in messages:
        link_message_to_group(m.message_id, group_key)
        txt = m.caption or m.text or ""
        if txt.strip():
            combined_text = txt.strip()
        if m.photo:
            images.append(f"/api/image/{m.photo[-1].file_id}")

    if not combined_text and not images:
        return

    parsed = parse_post_text(combined_text)
    upsert_product(
        group_key=group_key,
        channel_chat_id=first_msg.chat.id,
        channel_msg_id=first_msg.message_id,
        media_group_id=first_msg.media_group_id,
        title=parsed["title"],
        category=parsed["category"],
        price=parsed["price"],
        old_price=parsed["old_price"],
        discount_pct=parsed["discount_pct"],
        composition=parsed["composition"],
        note=parsed["note"],
        description=parsed["description"],
        images=images,
        is_edit=is_edit,
    )
    print(f"[OK] {'Yangilandi' if is_edit else 'Saqlandi'} ({len(images)} rasm): [{parsed['category']}] {parsed['title']} — {parsed['price']} so'm (skidka: {parsed['discount_pct']}%)")


async def process_channel_message(msg: Message, is_edit: bool = False):
    if not is_target_channel(msg.chat.id, msg.chat.username):
        return

    has_content = bool((msg.caption or msg.text or "").strip() or msg.photo)
    if not has_content:
        return

    if msg.media_group_id:
        group_key = f"album_{msg.media_group_id}"
        album_buffer.setdefault(group_key, []).append(msg)
        if group_key in album_tasks:
            album_tasks[group_key].cancel()
        album_tasks[group_key] = asyncio.create_task(flush_album(group_key, is_edit=is_edit))
    else:
        group_key = f"msg_{msg.message_id}"
        link_message_to_group(msg.message_id, group_key)
        text = (msg.caption or msg.text or "").strip()
        images = [f"/api/image/{msg.photo[-1].file_id}"] if msg.photo else []
        parsed = parse_post_text(text)
        upsert_product(
            group_key=group_key,
            channel_chat_id=msg.chat.id,
            channel_msg_id=msg.message_id,
            media_group_id=None,
            title=parsed["title"],
            category=parsed["category"],
            price=parsed["price"],
            old_price=parsed["old_price"],
            discount_pct=parsed["discount_pct"],
            composition=parsed["composition"],
            note=parsed["note"],
            description=parsed["description"],
            images=images,
            is_edit=is_edit,
        )
        print(f"[OK] {'Yangilandi' if is_edit else 'Saqlandi'}: [{parsed['category']}] {parsed['title']} — {parsed['price']} so'm (skidka: {parsed['discount_pct']}%)")


async def check_channel_post_exists(chat_id: int | str, message_id: int) -> bool:
    if not ADMIN_ID:
        return True
    try:
        copied = await bot.copy_message(
            chat_id=ADMIN_ID,
            from_chat_id=chat_id,
            message_id=message_id,
            disable_notification=True,
        )
        try:
            await bot.delete_message(chat_id=ADMIN_ID, message_id=copied.message_id)
        except Exception:
            pass
        return True
    except TelegramBadRequest as e:
        err_msg = str(e).lower()
        if "message to copy not found" in err_msg or "message not found" in err_msg:
            return False
        return True
    except Exception as e:
        print(f"[CHECK-WARN] {e}")
        return True


async def auto_sync_deleted_posts():
    while True:
        await asyncio.sleep(5)
        try:
            for p in get_all_products():
                msg_id = p.get("channel_msg_id")
                group_key = p.get("group_key")
                chat_id = p.get("channel_chat_id") or RAW_CHANNEL_ID
                if not msg_id or not group_key or not chat_id:
                    continue
                exists = await check_channel_post_exists(chat_id, int(msg_id))
                if not exists:
                    delete_by_group_key(group_key)
                    print(f"[AUTO-DEL] Kanaldan o'chirildi: {p.get('title')}")
        except Exception as e:
            print(f"[SYNC-ERR] {e}")


@dp.channel_post()
async def on_channel_post(msg: Message):
    await process_channel_message(msg, is_edit=False)


@dp.edited_channel_post()
async def on_edited_channel_post(msg: Message):
    await process_channel_message(msg, is_edit=True)


@dp.message(CommandStart())
async def cmd_start(msg: Message):
    phone_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Telegram raqamni ulashish", request_contact=True)],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    app_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🛍 NurSay Do'konni ochish", web_app=WebAppInfo(url=WEBAPP_URL))
    ]])
    await msg.answer(
        "Assalomu alaykum! <b>NurSay</b> onlayn do'koniga xush kelibsiz.\n"
        "Raqamingiz Mini App'da avtomatik chiqishi uchun pastdagi tugma orqali ulashing yoki do'konni oching:",
        reply_markup=phone_kb,
        parse_mode="HTML",
    )
    await msg.answer("Katalog:", reply_markup=app_kb)


@dp.message(F.contact)
async def on_contact(msg: Message):
    if msg.contact and msg.from_user:
        phone = msg.contact.phone_number.strip()
        if not phone.startswith("+"):
            phone = "+" + phone
        save_user_phone(msg.from_user.id, phone)
        app_kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🛍 NurSay Do'konni ochish", web_app=WebAppInfo(url=WEBAPP_URL))
        ]])
        await msg.answer(
            f"✅ Raqamingiz saqlandi: <code>{phone}</code>\nEndi Mini App'da avtomatik ko'rinadi.",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode="HTML",
        )
        await msg.answer("Do'konni ochish:", reply_markup=app_kb)


async def handle_index(request):
    return web.FileResponse("index.html")


async def handle_products(request):
    products = get_all_products()
    return web.json_response({"ok": True, "products": products})


async def handle_admin_delete(request):
    uid_raw = request.query.get("admin_id", "")
    pid_raw = request.match_info.get("product_id", "")
    if not uid_raw.isdigit() or int(uid_raw) != ADMIN_ID:
        return web.json_response({"ok": False, "error": "Faqat admin o'chira oladi"}, status=403)
    if not pid_raw.isdigit():
        return web.json_response({"ok": False, "error": "Noto'g'ri ID"}, status=400)
    ok = delete_by_product_id(int(pid_raw))
    return web.json_response({"ok": ok})


async def handle_admin_edit(request):
    uid_raw = request.query.get("admin_id", "")
    pid_raw = request.match_info.get("product_id", "")
    if not uid_raw.isdigit() or int(uid_raw) != ADMIN_ID:
        return web.json_response({"ok": False, "error": "Faqat admin o'zgartira oladi"}, status=403)
    if not pid_raw.isdigit():
        return web.json_response({"ok": False, "error": "Noto'g'ri ID"}, status=400)
    data = await request.json()
    title = (data.get("title") or "").strip()
    category = (data.get("category") or "Umumiy").strip()
    price = int(data.get("price") or 0)
    discount_pct = int(data.get("discount_pct") or 0)
    if not title or price <= 0:
        return web.json_response({"ok": False, "error": "Nomi va narxi majburiy"}, status=400)
    ok = admin_update_product(int(pid_raw), title, price, discount_pct, category)
    return web.json_response({"ok": ok})


async def handle_user_phone(request):
    uid_raw = request.query.get("user_id", "")
    phone = get_user_phone(int(uid_raw)) if uid_raw.isdigit() else ""
    return web.json_response({"ok": True, "phone": phone})


async def handle_orders_list(request):
    uid_raw = request.query.get("user_id", "")
    orders = get_orders_by_user(int(uid_raw)) if uid_raw.isdigit() else []
    return web.json_response({"ok": True, "orders": orders})


async def handle_image(request):
    file_id = request.match_info["file_id"]
    file = await bot.get_file(file_id)
    file_bytes = await bot.download_file(file.file_path)
    return web.Response(body=file_bytes.read(), content_type="image/jpeg")


async def handle_order(request):
    data = await request.json()
    user = data.get("user") or {}
    items = data.get("items") or []
    total = int(data.get("total") or 0)
    phone = (data.get("phone") or "Kiritilmagan").strip()
    address = (data.get("address") or "").strip()
    extra_note = (data.get("extra_note") or "Yo'q").strip()
    location = data.get("location") or {}

    if not items:
        return web.json_response({"ok": False, "error": "Savatcha bo'sh"}, status=400)

    lat = location.get("lat")
    lon = location.get("lon")
    try:
        lat_f = float(lat) if lat is not None else None
        lon_f = float(lon) if lon is not None else None
    except (TypeError, ValueError):
        lat_f, lon_f = None, None

    maps_link = f"https://maps.google.com/?q={lat_f},{lon_f}" if (lat_f is not None and lon_f is not None) else ""
    full_name = " ".join([x for x in [user.get("first_name"), user.get("last_name")] if x]) or "Mijoz"
    username_str = f"@{user['username']}" if user.get("username") else "username yo'q"
    user_id_int = int(user["id"]) if str(user.get("id", "")).isdigit() else None

    if user_id_int and phone and phone != "Kiritilmagan":
        save_user_phone(user_id_int, phone)

    order_id = create_order(
        telegram_user_id=user_id_int,
        customer_name=full_name,
        username=username_str,
        phone=phone,
        address=address,
        lat=lat_f,
        lon=lon_f,
        extra_note=extra_note,
        items=items,
        total=total,
    )

    location_lines = []
    if maps_link:
        location_lines.append(f"📍 Xarita: <a href=\"{maps_link}\">{lat_f:.5f}, {lon_f:.5f}</a>")
    if address:
        location_lines.append(f"🏠 Manzil: {address}")
    if not location_lines:
        location_lines.append("📍 Lokatsiya: Kiritilmagan")

    order_lines = [
        f"• {item['title']} × {item['qty']} = {int(item['price']) * int(item['qty']):,} so'm"
        for item in items
    ]

    admin_text = (
        f"🆕 <b>YANGI BUYURTMA №{order_id} — NurSay</b>\n\n"
        f"👤 Mijoz: <b>{full_name}</b> ({username_str}, ID: <code>{user_id_int or '-'}</code>)\n"
        f"📞 Raqam: <code>{phone}</code>\n"
        + "\n".join(location_lines) + "\n"
        f"📝 Qo'shimcha ma'lumot: {extra_note}\n\n"
        f"🛒 <b>Mahsulotlar:</b>\n" + "\n".join(order_lines) +
        f"\n\n💰 <b>Jami: {total:,} so'm</b>"
    )

    if ADMIN_ID:
        await bot.send_message(ADMIN_ID, admin_text, parse_mode="HTML", disable_web_page_preview=False)

    return web.json_response({"ok": True, "order_id": order_id})


async def main():
    init_db()
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/products", handle_products)
    app.router.add_delete("/api/admin/products/{product_id}", handle_admin_delete)
    app.router.add_put("/api/admin/products/{product_id}", handle_admin_edit)
    app.router.add_get("/api/user-phone", handle_user_phone)
    app.router.add_get("/api/orders", handle_orders_list)
    app.router.add_get("/api/image/{file_id}", handle_image)
    app.router.add_post("/api/order", handle_order)

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    asyncio.create_task(keep_alive())
    asyncio.create_task(auto_sync_deleted_posts())

    print(f"NurSay server {port}-portda ishga tushdi...")
    allowed = dp.resolve_used_update_types() + ["channel_post", "edited_channel_post"]
    await dp.start_polling(bot, allowed_updates=list(dict.fromkeys(allowed)))


if __name__ == "__main__":
    asyncio.run(main())
