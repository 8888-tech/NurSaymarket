import sqlite3
import json

DB_NAME = "nurmarket8.db"


def init_db():
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_key TEXT UNIQUE NOT NULL,
                channel_chat_id INTEGER,
                channel_msg_id INTEGER,
                media_group_id TEXT,
                title TEXT NOT NULL,
                category TEXT DEFAULT 'Umumiy',
                price INTEGER DEFAULT 0,
                old_price INTEGER DEFAULT 0,
                discount_pct INTEGER DEFAULT 0,
                composition TEXT DEFAULT '',
                note TEXT DEFAULT '',
                description TEXT DEFAULT '',
                images_json TEXT DEFAULT '[]',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()]
        if "channel_chat_id" not in cols:
            conn.execute("ALTER TABLE products ADD COLUMN channel_chat_id INTEGER")
        if "old_price" not in cols:
            conn.execute("ALTER TABLE products ADD COLUMN old_price INTEGER DEFAULT 0")
        if "discount_pct" not in cols:
            conn.execute("ALTER TABLE products ADD COLUMN discount_pct INTEGER DEFAULT 0")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS message_links (
                channel_msg_id INTEGER PRIMARY KEY,
                group_key TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_phones (
                telegram_user_id INTEGER PRIMARY KEY,
                phone TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_user_id INTEGER,
                customer_name TEXT,
                username TEXT,
                phone TEXT,
                address TEXT,
                lat REAL,
                lon REAL,
                extra_note TEXT,
                items_json TEXT,
                total INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


def save_user_phone(telegram_user_id: int, phone: str):
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            """
            INSERT INTO user_phones (telegram_user_id, phone, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(telegram_user_id) DO UPDATE SET
                phone = excluded.phone,
                updated_at = CURRENT_TIMESTAMP
            """,
            (telegram_user_id, phone),
        )


def get_user_phone(telegram_user_id: int) -> str:
    with sqlite3.connect(DB_NAME) as conn:
        row = conn.execute(
            "SELECT phone FROM user_phones WHERE telegram_user_id = ?",
            (telegram_user_id,),
        ).fetchone()
        return row[0] if row else ""


def link_message_to_group(channel_msg_id: int, group_key: str):
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO message_links (channel_msg_id, group_key) VALUES (?, ?)",
            (channel_msg_id, group_key),
        )


def upsert_product(
    group_key: str,
    channel_chat_id: int | None,
    channel_msg_id: int,
    media_group_id: str | None,
    title: str,
    category: str,
    price: int,
    old_price: int,
    discount_pct: int,
    composition: str,
    note: str,
    description: str,
    images: list[str],
    is_edit: bool = False,
):
    images_str = json.dumps(images, ensure_ascii=False)
    with sqlite3.connect(DB_NAME) as conn:
        existing = conn.execute(
            """
            SELECT title, category, price, old_price, discount_pct, composition, note, description, images_json, channel_chat_id
            FROM products WHERE group_key = ?
            """,
            (group_key,),
        ).fetchone()

        if existing:
            (
                old_title, old_cat, old_price_db, old_old_price, old_disc,
                old_comp, old_note, old_desc, old_imgs_str, old_chat_id
            ) = existing
            old_imgs = json.loads(old_imgs_str or "[]")

            final_title = title if (title and title != "Yangi mahsulot") else old_title
            final_cat = category if (category and category != "Umumiy") else old_cat

            if is_edit:
                # Kanalda narx o'zgartirilganda avvalgi narxni old_price sifatida saqlab, yangi narxni qo'yamiz
                if price > 0 and price != old_price_db:
                    final_old_price = old_price if old_price > 0 else old_price_db
                    final_price = price
                else:
                    final_price = price if price > 0 else old_price_db
                    final_old_price = old_price if old_price > 0 else old_old_price
                final_disc = discount_pct if discount_pct >= 0 else old_disc
            else:
                final_price = price if price > 0 else old_price_db
                final_old_price = old_price if old_price > 0 else old_old_price
                final_disc = discount_pct if discount_pct > 0 else old_disc

            # Agar foizli skidka bor bo'lsa va old_price berilmagan bo'lsa, hisoblaymiz
            if final_disc > 0 and final_old_price == 0 and final_price > 0 and final_disc < 100:
                final_old_price = int(round(final_price / (1 - final_disc / 100)))
            elif final_old_price > final_price > 0 and final_disc == 0:
                final_disc = int(round((1 - final_price / final_old_price) * 100))

            final_comp = composition if composition else ("" if is_edit else old_comp)
            final_note = note if note else ("" if is_edit else old_note)
            final_desc = description if description else old_desc
            merged_images = images if (is_edit and images) else list(dict.fromkeys(old_imgs + images))
            final_chat_id = channel_chat_id or old_chat_id

            conn.execute(
                """
                UPDATE products
                SET channel_chat_id = ?, channel_msg_id = ?, media_group_id = ?, title = ?, category = ?,
                    price = ?, old_price = ?, discount_pct = ?, composition = ?, note = ?,
                    description = ?, images_json = ?
                WHERE group_key = ?
                """,
                (
                    final_chat_id,
                    channel_msg_id,
                    media_group_id,
                    final_title,
                    final_cat,
                    final_price,
                    final_old_price,
                    final_disc,
                    final_comp,
                    final_note,
                    final_desc,
                    json.dumps(merged_images, ensure_ascii=False),
                    group_key,
                ),
            )
        else:
            final_old_price = old_price
            final_disc = max(0, discount_pct)
            if final_disc > 0 and final_old_price == 0 and price > 0 and final_disc < 100:
                final_old_price = int(round(price / (1 - final_disc / 100)))
            elif final_old_price > price > 0 and final_disc == 0:
                final_disc = int(round((1 - price / final_old_price) * 100))

            conn.execute(
                """
                INSERT INTO products (
                    group_key, channel_chat_id, channel_msg_id, media_group_id, title, category,
                    price, old_price, discount_pct, composition, note, description, images_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    group_key,
                    channel_chat_id,
                    channel_msg_id,
                    media_group_id,
                    title,
                    category,
                    price,
                    final_old_price,
                    final_disc,
                    composition,
                    note,
                    description,
                    images_str,
                ),
            )


def admin_update_product(product_id: int, title: str, price: int, discount_pct: int, category: str) -> bool:
    with sqlite3.connect(DB_NAME) as conn:
        row = conn.execute("SELECT price, old_price FROM products WHERE id = ?", (product_id,)).fetchone()
        if not row:
            return False
        cur_price, cur_old = row
        old_p = cur_old
        if price != cur_price and cur_price > 0:
            old_p = cur_price
        if discount_pct > 0 and discount_pct < 100 and price > 0 and (not old_p or old_p <= price):
            old_p = int(round(price / (1 - discount_pct / 100)))
        elif discount_pct == 0:
            old_p = 0

        cur = conn.execute(
            """
            UPDATE products
            SET title = ?, price = ?, old_price = ?, discount_pct = ?, category = ?
            WHERE id = ?
            """,
            (title, price, old_p, max(0, discount_pct), category, product_id),
        )
        return cur.rowcount > 0


def delete_by_group_key(group_key: str) -> bool:
    with sqlite3.connect(DB_NAME) as conn:
        cur = conn.execute("DELETE FROM products WHERE group_key = ?", (group_key,))
        conn.execute("DELETE FROM message_links WHERE group_key = ?", (group_key,))
        return cur.rowcount > 0


def delete_by_product_id(product_id: int) -> bool:
    with sqlite3.connect(DB_NAME) as conn:
        row = conn.execute("SELECT group_key FROM products WHERE id = ?", (product_id,)).fetchone()
        if not row:
            return False
        gk = row[0]
        conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        conn.execute("DELETE FROM message_links WHERE group_key = ?", (gk,))
        return True


def get_all_products() -> list[dict]:
    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["images"] = json.loads(item.get("images_json") or "[]")
            except Exception:
                item["images"] = []
            item["image_url"] = item["images"][0] if item["images"] else ""
            result.append(item)
        return result


def create_order(
    telegram_user_id: int | None,
    customer_name: str,
    username: str,
    phone: str,
    address: str,
    lat: float | None,
    lon: float | None,
    extra_note: str,
    items: list[dict],
    total: int,
) -> int:
    with sqlite3.connect(DB_NAME) as conn:
        cur = conn.execute(
            """
            INSERT INTO orders (
                telegram_user_id, customer_name, username, phone,
                address, lat, lon, extra_note, items_json, total
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                telegram_user_id,
                customer_name,
                username,
                phone,
                address,
                lat,
                lon,
                extra_note,
                json.dumps(items, ensure_ascii=False),
                total,
            ),
        )
        return cur.lastrowid


def get_orders_by_user(telegram_user_id: int | None) -> list[dict]:
    if not telegram_user_id:
        return []
    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM orders WHERE telegram_user_id = ? ORDER BY id DESC",
            (telegram_user_id,),
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            try:
                d["items"] = json.loads(d.get("items_json") or "[]")
            except Exception:
                d["items"] = []
            result.append(d)
        return result
