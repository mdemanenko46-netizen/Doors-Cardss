import asyncio
import json
import logging
import os
import random
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("doors-cards")

DB_PATH = Path(os.getenv("DATABASE_PATH", "doors_cards.sqlite3"))
DOORS_COOLDOWN = 300
TIMER_COOLDOWN = 360
DAILY_COOLDOWN = 86400

CARDS = [
    {"name": "Rush", "rarity": "Common", "weight": 45},
    {"name": "Ambush", "rarity": "Rare", "weight": 25},
    {"name": "Eyes", "rarity": "Epic", "weight": 15},
    {"name": "Screech", "rarity": "Epic", "weight": 10},
    {"name": "Figure", "rarity": "Legendary", "weight": 4},
    {"name": "A-60", "rarity": "Mythic", "weight": 1},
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
        conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                user_id INTEGER NOT NULL,
                card_name TEXT NOT NULL,
                rarity TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, card_name)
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

def set_time(user_id, field, value):
    if field not in {"last_doors", "last_timer", "last_daily"}:
        raise ValueError("Invalid field")
    with connect() as conn:
        conn.execute(f"UPDATE users SET {field}=? WHERE user_id=?", (value, user_id))

def remaining(last, cooldown):
    return max(0, cooldown - (int(time.time()) - last))

def fmt(seconds):
    m, s = divmod(seconds, 60)
    return f"{m} мин. {s} сек." if m else f"{s} сек."

def wiki_image_url(card_name):
    """Find the card image through the DOORS Wiki MediaWiki API."""
    title = urllib.parse.quote(card_name)
    url = (
        "https://doors-game.fandom.com/api.php?action=query&format=json"
        "&prop=pageimages&piprop=thumbnail&pithumbsize=700&titles=" + title
    )
    request = urllib.request.Request(
        url, headers={"User-Agent": "DoorsCardsBot/1.0 (Telegram card bot)"}
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        payload = json.loads(response.read().decode("utf-8"))
    pages = payload.get("query", {}).get("pages", {})
    for page in pages.values():
        thumbnail = page.get("thumbnail", {})
        if thumbnail.get("source"):
            return thumbnail["source"]
    return None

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
    data = user_data(user_id)
    field, cooldown = ("last_daily", DAILY_COOLDOWN) if daily else ("last_doors", DOORS_COOLDOWN)
    wait = remaining(data[field], cooldown)
    if wait:
        await message.reply_text(
            f"Следующая награда будет доступна через {fmt(wait)}." if daily
            else f"Следующая карточка будет доступна через {fmt(wait)}."
        )
        return
    card = random.choices(CARDS, weights=[c["weight"] for c in CARDS], k=1)[0]
    add_card(user_id, card)
    set_time(user_id, field, int(time.time()))
    owned = next((x["quantity"] for x in inventory(user_id) if x["card_name"] == card["name"]), 1)
    prefix = "Ежедневная награда" if daily else "Тебе выпала карточка"
    caption = (
        f"{prefix}: {card['name']}\n"
        f"Редкость: {card['rarity']}\n"
        f"Количество: {owned}\n"
        "Изображение: DOORS Wiki"
    )
    try:
        image_url = await asyncio.to_thread(wiki_image_url, card["name"])
        if image_url:
            await message.reply_photo(photo=image_url, caption=caption)
            return
        log.warning("Wiki image not found for %s", card["name"])
    except Exception:
        log.exception("Could not load wiki image for %s", card["name"])
    await message.reply_text(caption.replace("\nИзображение: DOORS Wiki", "\nФото пока недоступно."))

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
    await update.message.reply_text("\n".join(
        ["Твой инвентарь:"] +
        [f"• {r['card_name']} — {r['rarity']} ×{r['quantity']}" for r in rows]
    ))

async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    data = user_data(update.effective_user.id)
    await update.message.reply_text(
        f"Профиль {update.effective_user.first_name}\n"
        f"Всего выпадений: {data['total_drops']}\n"
        f"Разных карточек: {len(inventory(update.effective_user.id))}\n"
        f"Telegram ID: {update.effective_user.id}"
    )

async def timer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    data = user_data(update.effective_user.id)
    wait = remaining(data["last_timer"], TIMER_COOLDOWN)
    if wait:
        await update.message.reply_text(f"/timer снова будет доступна через {fmt(wait)}.")
        return
    set_time(update.effective_user.id, "last_timer", int(time.time()))
    doors_wait = remaining(data["last_doors"], DOORS_COOLDOWN)
    await update.message.reply_text(
        f"До следующей карточки: {fmt(doors_wait)}." if doors_wait
        else "Карточка уже доступна! Используй /doors."
    )

async def top(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with connect() as conn:
        rows = conn.execute(
            "SELECT first_name, username, total_drops FROM users ORDER BY total_drops DESC LIMIT 10"
        ).fetchall()
    if not rows:
        await update.message.reply_text("Пока игроков нет.")
        return
    lines = ["Топ игроков по количеству выпадений:"]
    for i, row in enumerate(rows, 1):
        name = row["first_name"] or ("@" + row["username"] if row["username"] else "Игрок")
        lines.append(f"{i}. {name} — {row['total_drops']}")
    await update.message.reply_text("\n".join(lines))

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
        text = "Инвентарь пуст." if not rows else "\n".join(
            f"• {r['card_name']} — {r['rarity']} ×{r['quantity']}" for r in rows
        )
        await q.message.reply_text(text)
    elif action == "profile":
        data = user_data(q.from_user.id)
        await q.message.reply_text(
            f"Профиль {q.from_user.first_name}\nВсего выпадений: {data['total_drops']}\n"
            f"Разных карточек: {len(inventory(q.from_user.id))}"
        )
    elif action == "timer":
        data = user_data(q.from_user.id)
        timer_wait = remaining(data["last_timer"], TIMER_COOLDOWN)
        if timer_wait:
            await q.message.reply_text(
                f"Кнопка таймера снова будет доступна через {fmt(timer_wait)}."
            )
            return
        set_time(q.from_user.id, "last_timer", int(time.time()))
        wait = remaining(data["last_doors"], DOORS_COOLDOWN)
        await q.message.reply_text(
            f"До следующей карточки: {fmt(wait)}." if wait
            else "Карточка уже доступна! Используй /doors."
        )
    elif action == "top":
        with connect() as conn:
            rows = conn.execute(
                "SELECT first_name, username, total_drops FROM users ORDER BY total_drops DESC LIMIT 10"
            ).fetchall()
        lines = ["Топ игроков:"]
        for i, row in enumerate(rows, 1):
            name = row["first_name"] or ("@" + row["username"] if row["username"] else "Игрок")
            lines.append(f"{i}. {name} — {row['total_drops']}")
        await q.message.reply_text("\n".join(lines))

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
