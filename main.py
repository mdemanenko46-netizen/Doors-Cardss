import asyncio
import json
import io
import logging
import os
import random
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path
from PIL import Image

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("doors-cards")

DB_PATH = Path(os.getenv("DATABASE_PATH", "doors_cards.sqlite3"))
DOORS_COOLDOWN = 300
DAILY_COOLDOWN = 86400

CARDS = [
    {"name": "Rush", "rarity": "Common", "weight": 45},
    {"name": "Ambush", "rarity": "Rare", "weight": 25},
    {"name": "Eyes", "rarity": "Epic", "weight": 15},
    {"name": "Screech", "rarity": "Epic", "weight": 10},
    {"name": "Figure", "rarity": "Legendary", "weight": 4},
    {"name": "A-60", "rarity": "Mythic", "weight": 1},
    {"name": "Seek", "rarity": "Legendary", "weight": 5},
    {"name": "Halt", "rarity": "Epic", "weight": 7},
    {"name": "Dupe", "rarity": "Rare", "weight": 10},
    {"name": "Hide", "rarity": "Rare", "weight": 10},
    {"name": "Jack", "rarity": "Epic", "weight": 6},
    {"name": "Timothy", "rarity": "Common", "weight": 15},
    {"name": "Snare", "rarity": "Rare", "weight": 8},
    {"name": "Dread", "rarity": "Legendary", "weight": 3},
    {"name": "Giggle", "rarity": "Rare", "weight": 9},
    {"name": "Grumble", "rarity": "Legendary", "weight": 3},
    {"name": "Gloombats", "rarity": "Epic", "weight": 5},
]

def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT NOT NULL DEFAULT '',
                joined_at INTEGER NOT NULL,
                last_doors INTEGER NOT NULL DEFAULT 0,
                last_timer INTEGER NOT NULL DEFAULT 0,
                last_daily INTEGER NOT NULL DEFAULT 0,
                total_drops INTEGER NOT NULL DEFAULT 0
            )
        """)
        columns = [row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
        for column, definition in {
            "coins": "INTEGER NOT NULL DEFAULT 0",
            "diamonds": "INTEGER NOT NULL DEFAULT 0",
            "total_sold": "INTEGER NOT NULL DEFAULT 0",
            "daily_claims": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            if column not in columns:
                conn.execute(f"ALTER TABLE users ADD COLUMN {column} {definition}")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                user_id INTEGER NOT NULL,
                card_name TEXT NOT NULL,
                rarity TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, card_name)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS card_photos (
                card_name TEXT PRIMARY KEY,
                file_id TEXT NOT NULL
            )
        """)

def register(tg_user):
    with connect() as conn:
        conn.execute("""
            INSERT INTO users (user_id, username, first_name, joined_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username, first_name=excluded.first_name
        """, (tg_user.id, tg_user.username, tg_user.first_name or "", int(time.time())))

def user_data(user_id):
    with connect() as conn:
        return conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()

def inventory(user_id):
    with connect() as conn:
        return conn.execute(
            "SELECT card_name, rarity, quantity FROM inventory WHERE user_id=? ORDER BY rarity, card_name",
            (user_id,),
        ).fetchall()

def add_card(user_id, card):
    with connect() as conn:
        conn.execute("""
            INSERT INTO inventory (user_id, card_name, rarity, quantity)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(user_id, card_name) DO UPDATE SET quantity=quantity+1
        """, (user_id, card["name"], card["rarity"]))
        conn.execute("UPDATE users SET total_drops=total_drops+1 WHERE user_id=?", (user_id,))

SELL_PRICE_RANGES = {
    "Common": (5, 25),
    "Rare": (50, 100),
    "Epic": (150, 250),
    "Legendary": (625, 1750),
    "Mythic": (2000, 2700),
    "Secret": (3000, 4500),
}
COIN_REWARDS = {
    "Common": (10, 50),
    "Rare": (100, 200),
    "Epic": (300, 500),
    "Legendary": (1250, 3500),
    "Mythic": (4000, 5400),
    "Secret": (6000, 9000),
}
DIAMOND_DROP_CHANCE = 0.02  # 2% chance on every card drop

def sell_card(user_id, card_name):
    with connect() as conn:
        row = conn.execute("SELECT rarity, quantity FROM inventory WHERE user_id=? AND card_name=?", (user_id, card_name)).fetchone()
        if not row or row["quantity"] < 1:
            return None
        low, high = SELL_PRICE_RANGES.get(row["rarity"], (5, 25))
        price = random.randint(low, high)
        if row["quantity"] == 1:
            conn.execute("DELETE FROM inventory WHERE user_id=? AND card_name=?", (user_id, card_name))
        else:
            conn.execute("UPDATE inventory SET quantity=quantity-1 WHERE user_id=? AND card_name=?", (user_id, card_name))
        conn.execute("UPDATE users SET coins=coins+?, total_sold=total_sold+1 WHERE user_id=?", (price, user_id))
        return price

def add_coins(user_id, amount):
    with connect() as conn:
        conn.execute("UPDATE users SET coins=coins+? WHERE user_id=?", (amount, user_id))

def user_coins(user_id):
    with connect() as conn:
        row = conn.execute("SELECT coins FROM users WHERE user_id=?", (user_id,)).fetchone()
        return row["coins"] if row else 0

def user_diamonds(user_id):
    with connect() as conn:
        row = conn.execute("SELECT diamonds FROM users WHERE user_id=?", (user_id,)).fetchone()
        return row["diamonds"] if row else 0

def add_diamonds(user_id, amount):
    with connect() as conn:
        conn.execute("UPDATE users SET diamonds=diamonds+? WHERE user_id=?", (amount, user_id))

def cached_card_photo(card_name):
    with connect() as conn:
        row = conn.execute("SELECT file_id FROM card_photos WHERE card_name=?", (card_name,)).fetchone()
        return row["file_id"] if row else None

def save_card_photo(card_name, file_id):
    with connect() as conn:
        conn.execute(
            "INSERT INTO card_photos(card_name, file_id) VALUES (?, ?) "
            "ON CONFLICT(card_name) DO UPDATE SET file_id=excluded.file_id",
            (card_name, file_id),
        )

def delete_cached_card_photo(card_name):
    with connect() as conn:
        conn.execute("DELETE FROM card_photos WHERE card_name=?", (card_name,))


async def send_card_preview(message, user_id, card_name):
    owned = next((r for r in inventory(user_id) if r["card_name"] == card_name), None)
    if not owned:
        await message.reply_text("Этого монстра больше нет в инвентаре.")
        return
    caption = (
        f"Монстр: {card_name}\\n"
        f"Редкость: {owned['rarity']}\\n"
        f"Количество: {owned['quantity']}"
    )
    photo_id = cached_card_photo(card_name)
    if photo_id:
        try:
            await message.reply_photo(photo=photo_id, caption=caption)
            return
        except Exception:
            log.warning("Cached Telegram photo failed for preview %s; refreshing it", card_name)
            delete_cached_card_photo(card_name)
    image_url = wiki_image_url(card_name)
    if image_url:
        try:
            def download_image():
                request = urllib.request.Request(
                    image_url,
                    headers={"User-Agent": "Mozilla/5.0 DoorsCardsBot/1.0"},
                )
                with urllib.request.urlopen(request, timeout=20) as response:
                    content_type = response.headers.get("Content-Type", "")
                    image_data = response.read()
                if not content_type.startswith("image/"):
                    raise ValueError(f"URL returned non-image content: {content_type}")
                with Image.open(io.BytesIO(image_data)) as source:
                    output = io.BytesIO()
                    source.convert("RGB").save(output, format="JPEG", quality=90)
                    output.seek(0)
                return output
            photo = await asyncio.to_thread(download_image)
            photo.name = f"{card_name.lower().replace('-', '_')}.jpg"
            sent = await message.reply_photo(photo=photo, caption=caption)
            if sent.photo:
                save_card_photo(card_name, sent.photo[-1].file_id)
            return
        except Exception:
            log.exception("Could not load preview image for %s", card_name)
    await message.reply_text(caption + "\\nФото пока недоступно.")

def set_time(user_id, field, value):
    if field not in {"last_doors", "last_timer", "last_daily"}:
        raise ValueError("Invalid field")
    with connect() as conn:
        conn.execute(f"UPDATE users SET {field}=? WHERE user_id=?", (value, user_id))

def claim_cooldown(user_id, field, cooldown):
    """Atomically checks and claims a cooldown, preventing rapid double claims."""
    if field not in {"last_doors", "last_daily"}:
        raise ValueError("Invalid cooldown field")
    now = int(time.time())
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(f"SELECT {field} FROM users WHERE user_id=?", (user_id,)).fetchone()
        last = row[field] if row else 0
        wait = remaining(last, cooldown)
        if wait:
            return wait
        conn.execute(f"UPDATE users SET {field}=? WHERE user_id=?", (now, user_id))
        if field == "last_daily":
            conn.execute("UPDATE users SET daily_claims=daily_claims+1 WHERE user_id=?", (user_id,))
        return 0


def total_owned(user_id):
    with connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) AS total FROM inventory WHERE user_id=?",
            (user_id,),
        ).fetchone()
        return row["total"]


def top_text():
    with connect() as conn:
        rows = conn.execute(
            """SELECT user_id, first_name, username, total_drops
               FROM users WHERE total_drops > 0
               ORDER BY total_drops DESC, user_id ASC LIMIT 10"""
        ).fetchall()
    if not rows:
        return "Пока никто не получил карточки. Будь первым!"
    lines = ["Топ игроков по количеству полученных карточек:"]
    for i, row in enumerate(rows, 1):
        name = row["first_name"] or (f"@{row['username']}" if row["username"] else f"Игрок {row['user_id']}")
        lines.append(f"{i}. {name} — {row['total_drops']} карточек")
    return "\n".join(lines)


def remaining(last, cooldown):
    return max(0, cooldown - (int(time.time()) - last))

def fmt(seconds):
    m, s = divmod(seconds, 60)
    return f"{m} мин. {s} сек." if m else f"{s} сек."

# Fixed image links: no Wiki API request is needed.
# Images are hosted by their original image providers; the links are stored in this repo.
CARD_IMAGES = {
    "Rush": "https://static.wikia.nocookie.net/doors-entities-official/images/a/a2/Rush2.webp/revision/latest?cb=20250910183632",
    "Ambush": "https://i.etsystatic.com/41130491/r/il/38cafd/4722391271/il_fullxfull.4722391271_khjo.jpg",
    "Eyes": "https://media.sketchfab.com/models/e4c6b522992d4063928b7a45bc8e5eb7/thumbnails/1776e0e2f7f24ea3b7daa75fe61c2b0f/c2c1e7c3b81d410782c56b3cdd22135a.jpeg",
    "Screech": "https://sxhodsrixg8meuri.public.blob.vercel-storage.com/fandom-lore/characters/doors-video-game/screech-8d4a72ff6cfd.jpg",
    "Figure": "https://cdn.wikiwiki.jp/to/w/doors_jp/Figure/%3A%3Aattach/IMG_0033.webp?rev=18338f270d55d8106ac8625df61e3099&t=20241017104656",
    "A-60": "https://us-tuna-sounds-images.voicemod.net/5f6aee0a-cc0e-45b8-b53b-f202246e78fb-1665268959052.png",
    "Seek": "https://sxhodsrixg8meuri.public.blob.vercel-storage.com/fandom-lore/characters/doors/seek-af0caa957138.jpg",
    "Halt": "https://cdn.wikiwiki.jp/to/w/doors_jp/Halt/%3A%3Aref/IMG_0763.webp?rev=d706268c4c7d05ac698ce6ef8233c005&t=20250221120624",
    "Dupe": "https://cdn.wikiwiki.jp/to/w/doors_jp/Dupe/%3A%3Aref/IMG_0685.webp?rev=906499d330fb0d55e0a984b56ff2ae66&t=20250214081233",
    "Hide": "https://pbs.twimg.com/media/Fd76oMOUAAEHlox.jpg",
    "Jack": "https://cdn.wikiwiki.jp/to/w/doors_jp/Jack/%3A%3Aref/IMG_0699.webp?rev=d3e2274fcde83c775bd915f5cce6b21b&t=20250218210837",
    "Timothy": "https://media.distractify.com/brand-img/LeM00WYoa/0x0/timothy-monster-roblox-doors-1699028852909.jpg",
    "Snare": "https://cdn.wikiwiki.jp/to/w/doors_jp/Snare/%3A%3Aattach/IMG_1944.png.webp?rev=70a38ac10817d985e1c14fb2b69b6e75&t=20250922081457",
    "Dread": "https://images-wixmp-ed30a86b8c4ca887773594c2.wixmp.com/f/ad826b21-125d-4338-8bf8-2245a99246d5/di2rtje-f5bea87e-8540-4a03-9e3a-6c59702adfb4.jpg",
    "Giggle": "https://static.wikia.nocookie.net/doors-game/images/5/51/GiggleRender3.png/revision/latest?cb=20240903001752",
    "Grumble": "https://static.wikia.nocookie.net/doors-game/images/a/a4/GrumbleRender1.png/revision/latest?cb=20241228160643",
    "Gloombats": "https://static.wikia.nocookie.net/doors-game/images/2/23/NewGloom2.png/revision/latest?cb=20250922053300",
}

def wiki_image_url(card_name):
    """Return a fixed image URL for a card, without calling a Wiki API."""
    return CARD_IMAGES.get(card_name)

def keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎴 Получить карточку", callback_data="doors")],
        [InlineKeyboardButton("🎒 Инвентарь", callback_data="inventory"),
         InlineKeyboardButton("👤 Профиль", callback_data="profile")],
        [InlineKeyboardButton("⏱ Таймер", callback_data="timer"),
         InlineKeyboardButton("🏆 Топ", callback_data="top")],
        [InlineKeyboardButton("🎁 Ежедневная награда", callback_data="daily")],
    ])

async def give_card(user_id, message, daily=False):
    field, cooldown = ("last_daily", DAILY_COOLDOWN) if daily else ("last_doors", DOORS_COOLDOWN)
    wait = claim_cooldown(user_id, field, cooldown)
    if wait:
        await message.reply_text(
            f"Следующая награда будет доступна через {fmt(wait)}." if daily
            else f"Следующая карточка будет доступна через {fmt(wait)}."
        )
        return
    card = random.choices(CARDS, weights=[c["weight"] for c in CARDS], k=1)[0]
    add_card(user_id, card)
    coin_min, coin_max = COIN_REWARDS.get(card["rarity"], (10, 50))
    coins_found = random.randint(coin_min, coin_max)
    add_coins(user_id, coins_found)
    diamonds_found = 0
    if random.random() < DIAMOND_DROP_CHANCE:
        diamonds_found = random.randint(1, 2)
        add_diamonds(user_id, diamonds_found)
    owned = next((x["quantity"] for x in inventory(user_id) if x["card_name"] == card["name"]), 1)
    prefix = "Ежедневная награда" if daily else "Тебе выпала карточка"
    caption = (
        f"{prefix}: {card['name']}\n"
        f"Редкость: {card['rarity']}\n"
        f"Награда: +{coins_found} монет\n"
        f"Количество: {owned}"
    )
    if diamonds_found:
        caption += f"\n💎 Бонус: +{diamonds_found} алмаза!"

    sell_low, sell_high = SELL_PRICE_RANGES.get(card["rarity"], (5, 25))
    choice_markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("Забрать", callback_data=f"keep|{card['name']}"),
        InlineKeyboardButton(f"Продать ({sell_low}–{sell_high})", callback_data=f"sell|{card['name']}"),
    ]])
    # Telegram file_id is cached after the first successful upload, so every
    # player receives the same Telegram-hosted photo instead of downloading
    # the original image source on every drop.
    photo_id = cached_card_photo(card["name"])
    if photo_id:
        try:
            await message.reply_photo(photo=photo_id, caption=caption, reply_markup=choice_markup)
            return
        except Exception:
            log.warning("Cached Telegram photo failed for %s; refreshing it", card["name"])
            delete_cached_card_photo(card["name"])

    try:
        image_url = wiki_image_url(card["name"])
        if image_url:
            def download_image():
                request = urllib.request.Request(
                    image_url,
                    headers={"User-Agent": "Mozilla/5.0 DoorsCardsBot/1.0"},
                )
                with urllib.request.urlopen(request, timeout=20) as response:
                    content_type = response.headers.get("Content-Type", "")
                    image_data = response.read()
                if not content_type.startswith("image/"):
                    raise ValueError(f"URL returned non-image content: {content_type}")
                with Image.open(io.BytesIO(image_data)) as source:
                    converted = source.convert("RGB")
                    output = io.BytesIO()
                    converted.save(output, format="JPEG", quality=90)
                    output.seek(0)
                return output

            last_error = None
            for attempt in range(3):
                try:
                    photo = await asyncio.to_thread(download_image)
                    photo.name = f"{card['name'].lower().replace('-', '_')}.jpg"
                    sent = await message.reply_photo(photo=photo, caption=caption, reply_markup=choice_markup)
                    if sent.photo:
                        save_card_photo(card["name"], sent.photo[-1].file_id)
                    return
                except Exception as exc:
                    last_error = exc
                    if attempt < 2:
                        await asyncio.sleep(1)
            raise last_error
        log.warning("Image URL not configured for %s", card["name"])
    except Exception:
        log.exception("Could not download/send image for %s", card["name"])
    await message.reply_text(caption + "\nФото пока недоступно.", reply_markup=choice_markup)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    await update.message.reply_text(
        "Добро пожаловать в Doors Cards!\nДубликаты карточек сохраняются.",
        reply_markup=keyboard(),
    )

async def doors(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    await give_card(update.effective_user.id, update.message)

async def daily(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    await give_card(update.effective_user.id, update.message, daily=True)

async def show_inventory(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    rows = inventory(update.effective_user.id)
    if not rows:
        await update.message.reply_text("Инвентарь пуст. Используй /doors.")
        return
    lines = ["Твой инвентарь:", f"Монеты: {user_coins(update.effective_user.id)}", f"Алмазы: 💎 {user_diamonds(update.effective_user.id)}"]
    sell_buttons = []
    for r in rows:
        lines.append(f"• {r['card_name']} — {r['rarity']} ×{r['quantity']}")
        low, high = SELL_PRICE_RANGES.get(r["rarity"], (5, 25))
        sell_buttons.append([InlineKeyboardButton("Посмотреть", callback_data=f"view|{r['card_name']}")])
        sell_buttons.append([InlineKeyboardButton(f"Продать {r['card_name']} ×1 за {low}–{high}", callback_data=f"sell|{r['card_name']}")])
    await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(sell_buttons))

async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    data = user_data(update.effective_user.id)
    rows = inventory(update.effective_user.id)
    await update.message.reply_text(
        f"Профиль {update.effective_user.first_name}\n"
        f"Всего получено карточек: {data['total_drops']}\n"
        f"Карточек сейчас в инвентаре: {total_owned(update.effective_user.id)}\n"
        f"Разных видов в коллекции: {len(rows)}\n"
        f"Продано карточек: {data['total_sold']}\n"
        f"Получено ежедневных наград: {data['daily_claims']}\n"
        f"Монеты: {user_coins(update.effective_user.id)}\n"
        f"Алмазы: 💎 {user_diamonds(update.effective_user.id)}\n"
        f"Telegram ID: {update.effective_user.id}"
    )

async def update_live_timer(message, user_id):
    """Updates the same Telegram message every 5 seconds using the server timestamp."""
    try:
        while True:
            data = user_data(user_id)
            wait = remaining(data["last_doors"], DOORS_COOLDOWN)
            if wait <= 0:
                await message.edit_text("Карточка уже доступна! Используй /doors.")
                return
            await message.edit_text(f"До следующей карточки: {fmt(wait)}.")
            await asyncio.sleep(min(5, wait))
    except Exception:
        log.exception("Could not update live timer message")


async def send_live_timer(message, user_id):
    data = user_data(user_id)
    wait = remaining(data["last_doors"], DOORS_COOLDOWN)
    if wait <= 0:
        await message.reply_text("Карточка уже доступна! Используй /doors.")
        return
    sent = await message.reply_text(f"До следующей карточки: {fmt(wait)}.")
    asyncio.create_task(update_live_timer(sent, user_id))


async def timer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    await send_live_timer(update.message, update.effective_user.id)

async def top(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    await update.message.reply_text(top_text())

async def buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    register(q.from_user)
    action = q.data
    if action == "doors":
        await give_card(q.from_user.id, q.message)
    elif action == "daily":
        await give_card(q.from_user.id, q.message, daily=True)
    elif action == "inventory":
        rows = inventory(q.from_user.id)
        if not rows:
            await q.message.reply_text(f"Инвентарь пуст. Монеты: {user_coins(q.from_user.id)}\nАлмазы: 💎 {user_diamonds(q.from_user.id)}")
        else:
            lines = ["Твой инвентарь:", f"Монеты: {user_coins(q.from_user.id)}", f"Алмазы: 💎 {user_diamonds(q.from_user.id)}"]
            buttons_list = []
            for r in rows:
                lines.append(f"• {r['card_name']} — {r['rarity']} ×{r['quantity']}")
                low, high = SELL_PRICE_RANGES.get(r["rarity"], (5, 25))
                buttons_list.append([InlineKeyboardButton(
                    "Посмотреть",
                    callback_data=f"view|{r['card_name']}"
                )])
                buttons_list.append([InlineKeyboardButton(
                    f"Продать {r['card_name']} ×1 за {low}–{high}",
                    callback_data=f"sell|{r['card_name']}"
                )])
            await q.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons_list))
    elif action == "profile":
        data = user_data(q.from_user.id)
        await q.message.reply_text(
            f"Профиль {q.from_user.first_name}\nВсего выпадений: {data['total_drops']}\n"
            f"Карточек в инвентаре: {total_owned(q.from_user.id)}\n"
            f"Разных видов: {len(inventory(q.from_user.id))}\n"
            f"Продано: {data['total_sold']}\nЕжедневных наград: {data['daily_claims']}\n"
            f"Монеты: {user_coins(q.from_user.id)}\nАлмазы: 💎 {user_diamonds(q.from_user.id)}"
        )
    elif action == "timer":
        await send_live_timer(q.message, q.from_user.id)
    elif action.startswith("keep|"):
        await q.message.edit_reply_markup(reply_markup=None)
        await q.message.reply_text("Монстр сохранён в инвентаре.")
    elif action.startswith("view|"):
        card_name = action.split("|", 1)[1]
        await send_card_preview(q.message, q.from_user.id, card_name)
    elif action.startswith("sell|"):
        card_name = action.split("|", 1)[1]
        price = sell_card(q.from_user.id, card_name)
        if price is None:
            await q.message.reply_text("Этой карточки уже нет в инвентаре.")
            return
        await q.message.edit_reply_markup(reply_markup=None)
        await q.message.reply_text(f"{card_name} продан за {price} монет. Баланс: {user_coins(q.from_user.id)}.")
    elif action == "top":
        await q.message.reply_text(top_text())

async def post_init(app: Application):
    init_db()
    log.info("Doors Cards started")

def main():
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in the hosting environment.")
    app = Application.builder().token(token).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("doors", doors))
    app.add_handler(CommandHandler("inventory", show_inventory))
    app.add_handler(CommandHandler("profile", profile))
    app.add_handler(CommandHandler("timer", timer))
    app.add_handler(CommandHandler("daily", daily))
    app.add_handler(CommandHandler("top", top))
    app.add_handler(CallbackQueryHandler(buttons))
    app.run_polling()

if __name__ == "__main__":
    main()
