import os
import sqlite3
import logging
import html
from pathlib import Path
from datetime import datetime

from telegram import (
    Update,
    ReplyKeyboardMarkup,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    Defaults,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ==================================================
# SOZLAMALAR
# ==================================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_CHAT_ID", "8444511271"))

UZCARD_NUMBER = os.getenv("UZCARD_NUMBER", "")
CARD_HOLDER = os.getenv("CARD_HOLDER", "")

GOLD_PRICE = 110
PROMO_DISCOUNT = 5

DB_FILE = Path(__file__).with_name("shop.db")

G22_IMAGE = (
    "https://raw.githubusercontent.com/"
    "nurmuhammadjonrsnt-commits/Grob7/"
    "7107500cd5121aa1879f9c5e096d353200b3fbfe/"
    "IMG_3542.jpeg"
)

PROMO_LIMITS = {
    "ESPUZ": 20,
    "01G": 20,
    "BAXA": 77,
}

PASS_PRICES = {
    "GOLD PASS": 139999,
    "GOLD PASS+": 229999,
    "+1 LVL": 19000,
    "+10 LVL": 135000,
    "+20 LVL": 259000,
    "+45 LVL": 449000,
}

EMOJI = {
    "fire": ("5424972470023104089", "🔥"),
    "gold": ("5391043405205759499", "💰"),
    "check": ("5206607081334906820", "✔️"),
    "promo": ("5285423837205260312", "🎟️"),
    "message": ("5253742260054409879", "✉️"),
    "pass": ("5474447332177104472", "〽️"),
    "payment": ("4967518033061872209", "💳"),
    "wait": ("5451732530048802485", "⏳"),
    "delivery": ("5188481279963715781", "🚀"),
    "cancel": ("5465665476971471368", "❌"),
}


def e(name):
    emoji_id, fallback = EMOJI[name]
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'


GOLD = e("gold")
CHECK = e("check")
PROMO = e("promo")
PASS = e("pass")
PAYMENT = e("payment")
WAIT = e("wait")
DELIVERY = e("delivery")
CANCEL = e("cancel")
FIRE = e("fire")
MESSAGE = e("message")


# ==================================================
# LOGGING
# ==================================================

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger(__name__)


# ==================================================
# DATABASE
# ==================================================

def db():
    con = sqlite3.connect(DB_FILE, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS wallets (
                user_id INTEGER PRIMARY KEY,
                balance INTEGER NOT NULL DEFAULT 0,
                total_gold INTEGER NOT NULL DEFAULT 0,
                total_spent INTEGER NOT NULL DEFAULT 0
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                kind TEXT NOT NULL,
                item TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0,
                original_price INTEGER NOT NULL,
                price INTEGER NOT NULL,
                promo_code TEXT,
                status TEXT NOT NULL,
                details TEXT,
                created_at TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS topups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS promos (
                code TEXT PRIMARY KEY,
                max_uses INTEGER NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS promo_claims (
                user_id INTEGER NOT NULL,
                code TEXT NOT NULL,
                PRIMARY KEY(user_id, code)
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        for code, limit in PROMO_LIMITS.items():
            con.execute("""
                INSERT OR IGNORE INTO promos(code, max_uses)
                VALUES (?, ?)
            """, (code, limit))


def ensure_wallet(user_id):
    with db() as con:
        con.execute("""
            INSERT OR IGNORE INTO wallets(user_id)
            VALUES (?)
        """, (user_id,))


def get_wallet(user_id):
    ensure_wallet(user_id)
    with db() as con:
        return con.execute(
            "SELECT * FROM wallets WHERE user_id=?",
            (user_id,),
        ).fetchone()


def get_order(order_id):
    with db() as con:
        return con.execute(
            "SELECT * FROM orders WHERE id=?",
            (order_id,),
        ).fetchone()


def update_order(order_id, **values):
    if not values:
        return

    allowed = {
        "status", "price", "promo_code", "details"
    }

    if not set(values).issubset(allowed):
        raise ValueError("Noto‘g‘ri order ustuni")

    columns = ", ".join(f"{key}=?" for key in values)
    params = list(values.values()) + [order_id]

    with db() as con:
        con.execute(
            f"UPDATE orders SET {columns} WHERE id=?",
            params,
        )


def create_order(user, kind, item, quantity, price):
    ensure_wallet(user.id)

    with db() as con:
        cur = con.execute("""
            INSERT INTO orders (
                user_id, username, kind, item, quantity,
                original_price, price, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user.id,
            user.username or "",
            kind,
            item,
            quantity,
            price,
            price,
            "awaiting_confirmation",
            datetime.now().isoformat(timespec="seconds"),
        ))

        return cur.lastrowid


def available_balance(user_id):
    wallet = get_wallet(user_id)

    with db() as con:
        reserved = con.execute("""
            SELECT COALESCE(SUM(price), 0) AS total
            FROM orders
            WHERE user_id=?
            AND status IN (
                'awaiting_market',
                'market_review',
                'awaiting_game_details',
                'details_sent',
                'delivery_pending'
            )
        """, (user_id,)).fetchone()["total"]

    return wallet["balance"] - reserved


def complete_order(order_id):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")

        order = con.execute(
            "SELECT * FROM orders WHERE id=?",
            (order_id,),
        ).fetchone()

        if not order or order["status"] != "delivery_pending":
            return False

        wallet = con.execute(
            "SELECT * FROM wallets WHERE user_id=?",
            (order["user_id"],),
        ).fetchone()

        if not wallet or wallet["balance"] < order["price"]:
            return False

        con.execute("""
            UPDATE wallets
            SET balance=balance-?,
                total_spent=total_spent+?,
                total_gold=total_gold+?
            WHERE user_id=?
        """, (
            order["price"],
            order["price"],
            order["quantity"] if order["kind"] == "gold" else 0,
            order["user_id"],
        ))

        con.execute("""
            UPDATE orders SET status='delivered'
            WHERE id=?
        """, (order_id,))

        if order["promo_code"]:
            con.execute("""
                UPDATE promos SET used=used+1
                WHERE code=?
            """, (order["promo_code"],))

            con.execute("""
                INSERT OR IGNORE INTO promo_claims(user_id, code)
                VALUES (?, ?)
            """, (order["user_id"], order["promo_code"]))

        return True


# ==================================================
# YORDAMCHI FUNKSIYALAR
# ==================================================

def money(value):
    return f"{int(value):,}".replace(",", " ")


async def send_sticker(bot, user_id):
    with db() as con:
        row = con.execute(
            "SELECT value FROM settings WHERE key='order_sticker'"
        ).fetchone()

    if not row:
        return

    try:
        await bot.send_sticker(user_id, row["value"])
    except Exception:
        logger.exception("Stiker yuborilmadi")


# ==================================================
# MENYU
# ==================================================

MAIN_MENU = ReplyKeyboardMarkup(
    [
        ["💳 Hisobni to‘ldirish", "👤 Profil"],
        ["🪙 Gold xarid qilish"],
        ["🎟️ Gold Pass sotib olish"],
    ],
    resize_keyboard=True,
    is_persistent=True,
)


def order_keyboard(order_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "🎟 Promokod kiritish",
            callback_data=f"promo:{order_id}",
        )],
        [InlineKeyboardButton(
            "✅ Buyurtmani tasdiqlash",
            callback_data=f"confirm:{order_id}",
        )],
        [InlineKeyboardButton(
            "❌ Bekor qilish",
            callback_data=f"cancel:{order_id}",
        )],
    ])


def payment_admin_keyboard(topup_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "✅ Tasdiqlash",
            callback_data=f"topup_ok:{topup_id}",
        ),
        InlineKeyboardButton(
            "❌ Rad etish",
            callback_data=f"topup_no:{topup_id}",
        ),
    ]])


def market_admin_keyboard(order_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "❌ Feyk",
            callback_data=f"fake:{order_id}",
        ),
        InlineKeyboardButton(
            "📤 Skinni yuborish",
            callback_data=f"deliver:{order_id}",
        ),
    ]])


# ==================================================
# START
# ==================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    ensure_wallet(update.effective_user.id)

    await update.message.reply_text(
        f"💎 STANDOFF 2 GOLD SHOP 💎\n\n"
        f"Assalomu alaykum! Botimizga xush kelibsiz!\n\n"
        f"{GOLD} 1 Gold = {GOLD_PRICE} so‘m\n"
        f"{FIRE} Tezkor buyurtmalar\n"
        f"{CHECK} Qulay va ishonchli xizmat\n\n"
        f"👇 Kerakli bo‘limni tanlang.\n\n"
        f"{MESSAGE} Yordam: @qzumasnxy",
        reply_markup=MAIN_MENU,
    )


# ==================================================
# PROFIL
# ==================================================

async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    wallet = get_wallet(user.id)

    await update.message.reply_text(
        f"👤 SIZNING PROFILINGIZ\n\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"💰 Balans: {money(wallet['balance'])} so‘m\n"
        f"{GOLD} Jami xarid qilingan Gold: {money(wallet['total_gold'])} G\n"
        f"💸 Jami sarflangan pul: {money(wallet['total_spent'])} so‘m",
        reply_markup=MAIN_MENU,
    )


# ==================================================
# HISOBNI TO‘LDIRISH
# ==================================================

async def topup_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    context.user_data["state"] = "topup_amount"

    await update.message.reply_text(
        f"{PAYMENT} HISOBNI TO‘LDIRISH\n\n"
        "Qancha pul kiritmoqchisiz?\n"
        "Summani raqam bilan yuboring.\n\n"
        "Masalan: 100000"
    )


async def send_topup_card(message):
    if not UZCARD_NUMBER or not CARD_HOLDER:
        await message.reply_text(
            "To‘lov ma’lumotlari sozlanmagan. Admin bilan bog‘laning: @qzumasnxy"
        )
        return

    await message.reply_text(
        f"{PAYMENT} TO‘LOV MA’LUMOTLARI\n\n"
        f"💳 Karta: <code>{html.escape(UZCARD_NUMBER)}</code>\n"
        f"👤 Karta egasi: {html.escape(CARD_HOLDER)}\n\n"
        "Pul o‘tkazganingizdan keyin chek rasmini yuboring."
    )


# ==================================================
# GOLD BUYURTMA
# ==================================================

async def gold_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    context.user_data["state"] = "gold_quantity"

    await update.message.reply_text(
        f"{GOLD} GOLD XARID QILISH\n\n"
        f"1 Gold = {GOLD_PRICE} so‘m\n\n"
        "Qancha Gold olmoqchisiz?\n"
        "Miqdorni raqam bilan yuboring."
    )


async def show_order(message, order):
    promo_text = ""

    if order["promo_code"]:
        promo_text = (
            f"\n{PROMO} Promokod: {html.escape(order['promo_code'])}"
            f"\n{FIRE} Chegirma: {PROMO_DISCOUNT}%"
        )

    await message.reply_text(
        f"🧾 BUYURTMA #{order['id']}\n\n"
        f"{GOLD if order['kind'] == 'gold' else PASS} "
        f"Mahsulot: {html.escape(order['item'])}\n"
        f"💵 Asl narx: {money(order['original_price'])} so‘m"
        f"{promo_text}\n\n"
        f"{PAYMENT} To‘lov: {money(order['price'])} so‘m\n\n"
        "Buyurtmani davom ettirish uchun tasdiqlang.",
        reply_markup=order_keyboard(order["id"]),
    )


async def create_gold_order(update, context, quantity):
    if quantity <= 0 or quantity > 100000:
        await update.message.reply_text("Gold miqdorini to‘g‘ri kiriting.")
        return

    price = quantity * GOLD_PRICE
    order_id = create_order(
        update.effective_user,
        "gold",
        f"{quantity} Gold",
        quantity,
        price,
    )

    context.user_data.clear()
    await show_order(update.message, get_order(order_id))


# ==================================================
# GOLD PASS
# ==================================================

async def pass_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "GOLD PASS — 139 999 so‘m",
            callback_data="pass:GOLD PASS",
        )],
        [InlineKeyboardButton(
            "GOLD PASS+ — 229 999 so‘m",
            callback_data="pass:GOLD PASS+",
        )],
        [InlineKeyboardButton(
            "⭐ LVL PASS",
            callback_data="pass:LVL MENU",
        )],
    ])

    await update.message.reply_text(
        f"{PASS} GOLD PASS VA LVL PASS\n\nMahsulotni tanlang:",
        reply_markup=keyboard,
    )


async def create_pass_order(query, item):
    price = PASS_PRICES[item]

    order_id = create_order(
        query.from_user,
        "pass",
        item,
        0,
        price,
    )

    await show_order(query.message, get_order(order_id))


# ==================================================
# CALLBACK HANDLER
# ==================================================

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    # PASS TANLASH
    if data.startswith("pass:"):
        item = data.split(":", 1)[1]

        if item == "LVL MENU":
            await query.message.reply_text(
                f"{PASS} LVL PASS TANLANG",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("+1 LVL — 19 000 so‘m", callback_data="pass:+1 LVL")],
                    [InlineKeyboardButton("+10 LVL — 135 000 so‘m", callback_data="pass:+10 LVL")],
                    [InlineKeyboardButton("+20 LVL — 259 000 so‘m", callback_data="pass:+20 LVL")],
                    [InlineKeyboardButton("+45 LVL — 449 000 so‘m", callback_data="pass:+45 LVL")],
                ]),
            )
        elif item in PASS_PRICES:
            await create_pass_order(query, item)
        return

    # PROMOKOD KIRITISH
    if data.startswith("promo:"):
        order_id = int(data.split(":")[1])
        order = get_order(order_id)

        if not order or order["user_id"] != query.from_user.id:
            return

        if order["kind"] != "gold" or order["status"] != "awaiting_confirmation":
            await query.message.reply_text("Bu buyurtmaga promokod qo‘shib bo‘lmaydi.")
            return

        context.user_data["state"] = "promo_code"
        context.user_data["promo_order_id"] = order_id

        await query.message.reply_text("Promokodingizni yuboring. Bekor qilish: /bekor")
        return

    # BUYURTMANI TASDIQLASH
    if data.startswith("confirm:"):
        order_id = int(data.split(":")[1])
        order = get_order(order_id)

        if not order or order["user_id"] != query.from_user.id:
            return

        if order["status"] != "awaiting_confirmation":
            await query.message.reply_text("Bu buyurtma allaqachon qayta ishlanmoqda.")
            return

        if available_balance(order["user_id"]) < order["price"]:
            await query.message.reply_text(
                f"{CANCEL} Balansingiz yetarli emas.\n"
                f"Kerak: {money(order['price'])} so‘m\n"
                f"Mavjud: {money(get_wallet(order['user_id'])['balance'])} so‘m\n\n"
                "Hisobingizni to‘ldiring."
            )
            return

        if order["kind"] == "gold":
            update_order(order_id, status="awaiting_market")
            market_price = order["quantity"] * 1.25 + 0.33

            await context.bot.send_photo(
                chat_id=order["user_id"],
                photo=G22_IMAGE,
                caption=(
                    f"{CHECK} Buyurtmangiz qabul qilindi!\n\n"
                    "🎮 Marketga quyidagi skinni qo‘ying:\n\n"
                    "🔫 G22 Adam (Nakleykali)\n"
                    f"{GOLD} Narx: {market_price:.2f}\n\n"
                    "Skinni joylaganingizdan keyin screenshot yuboring."
                ),
            )
        else:
            update_order(order_id, status="awaiting_game_details")
            await context.bot.send_message(
                order["user_id"],
                f"{CHECK} Buyurtmangiz qabul qilindi!\n\n"
                "O‘yindagi ID raqamingiz va nikingizni bitta xabarda yuboring.",
            )

        await query.message.reply_text(f"{CHECK} #{order_id} buyurtma qabul qilindi.")
        return

    # BEKOR QILISH
    if data.startswith("cancel:"):
        order_id = int(data.split(":")[1])
        order = get_order(order_id)

        if not order or order["user_id"] != query.from_user.id:
            return

        if order["status"] != "awaiting_confirmation":
            await query.message.reply_text("Bu buyurtmani hozir bekor qilib bo‘lmaydi.")
            return

        update_order(order_id, status="cancelled")
        await query.message.reply_text(
            f"{CANCEL} Buyurtma bekor qilindi.",
            reply_markup=MAIN_MENU,
        )
        return

    # ADMIN TUGMALARI
    if query.from_user.id != ADMIN_ID:
        return

    # HISOB TO‘LDIRISHNI TASDIQLASH
    if data.startswith("topup_ok:"):
        topup_id = int(data.split(":")[1])

        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            topup = con.execute(
                "SELECT * FROM topups WHERE id=?",
                (topup_id,),
            ).fetchone()

            if not topup or topup["status"] != "payment_review":
                return

            con.execute("""
                INSERT OR IGNORE INTO wallets(user_id)
                VALUES (?)
            """, (topup["user_id"],))

            con.execute("""
                UPDATE wallets SET balance=balance+?
                WHERE user_id=?
            """, (topup["amount"], topup["user_id"]))

            con.execute("""
                UPDATE topups SET status='completed'
                WHERE id=?
            """, (topup_id,))

        await context.bot.send_message(
            topup["user_id"],
            f"{CHECK} Hisobingiz to‘ldirildi!\n"
            f"Qo‘shildi: {money(topup['amount'])} so‘m\n"
            f"Balans: {money(get_wallet(topup['user_id'])['balance'])} so‘m",
        )

        await query.message.reply_text(f"{CHECK} Hisob to‘ldirildi.")
        return

    # HISOB TO‘LDIRISHNI RAD ETISH
    if data.startswith("topup_no:"):
        topup_id = int(data.split(":")[1])

        with db() as con:
            topup = con.execute(
                "SELECT * FROM topups WHERE id=?",
                (topup_id,),
            ).fetchone()

            if not topup or topup["status"] != "payment_review":
                return

            con.execute(
                "UPDATE topups SET status='rejected' WHERE id=?",
                (topup_id,),
            )

        await context.bot.send_message(
            topup["user_id"],
            f"{CANCEL} Hisob to‘ldirish so‘rovingiz rad etildi. Admin: @qzumasnxy",
        )
        await query.message.reply_text("Hisob to‘ldirish rad etildi.")
        return

    # MARKET FEYK
    if data.startswith("fake:"):
        order_id = int(data.split(":")[1])
        order = get_order(order_id)

        if not order or order["status"] != "market_review":
            return

        update_order(order_id, status="awaiting_market")

        await context.bot.send_message(
            order["user_id"],
            f"{CANCEL} Screenshot qabul qilinmadi.\n"
            "Iltimos, skinni tekshirib, yangi screenshot yuboring.",
        )
        await query.message.reply_text("Screenshot qayta so‘raldi.")
        return

    # SKIN YOKI PASS YETKAZISH
    if data.startswith("deliver:"):
        order_id = int(data.split(":")[1])
        order = get_order(order_id)

        if not order:
            return

        if order["status"] != "market_review" and order["status"] != "details_sent":
            return

        update_order(order_id, status="delivery_pending")
        context.user_data["admin_delivery_order"] = order_id

        await query.message.reply_text(
            f"📸 #{order_id} buyurtma uchun mijozga yuboriladigan rasmni yuboring."
        )
        return


# ==================================================
# RASMLAR
# ==================================================

async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.message

    # ADMIN MIJOZGA RASM YUBORADI
    if user.id == ADMIN_ID:
        order_id = context.user_data.get("admin_delivery_order")

        if order_id:
            order = get_order(order_id)

            if not order or order["status"] != "delivery_pending":
                context.user_data.pop("admin_delivery_order", None)
                await message.reply_text("Buyurtma topilmadi yoki holati o‘zgargan.")
                return

            try:
                await context.bot.copy_message(
                    chat_id=order["user_id"],
                    from_chat_id=message.chat_id,
                    message_id=message.message_id,
                )
            except Exception:
                logger.exception("Mijozga rasm yuborilmadi")
                await message.reply_text("Rasm yuborilmadi. Qayta urinib ko‘ring.")
                return

            if not complete_order(order_id):
                await message.reply_text(
                    "Yetkazib berish yakunlanmadi. Balans yoki buyurtma holatini tekshiring."
                )
                return

            await context.bot.send_message(
                order["user_id"],
                f"{DELIVERY} Buyurtmangiz muvaffaqiyatli yetkazib berildi!\n\n"
                "Xaridingiz uchun rahmat!",
                reply_markup=MAIN_MENU,
            )

            context.user_data.pop("admin_delivery_order", None)
            await message.reply_text(f"{CHECK} #{order_id} buyurtma yakunlandi.")
            return

        await message.reply_text("Avval admin panelidagi yetkazib berish tugmasini bosing.")
        return

    # MIJOZNING HISOB TO‘LDIRISH CHEKI
    with db() as con:
        topup = con.execute("""
            SELECT * FROM topups
            WHERE user_id=? AND status='awaiting_receipt'
            ORDER BY id DESC LIMIT 1
        """, (user.id,)).fetchone()

    if topup:
        with db() as con:
            con.execute(
                "UPDATE topups SET status='payment_review' WHERE id=?",
                (topup["id"],),
            )

        await context.bot.send_photo(
            ADMIN_ID,
            message.photo[-1].file_id,
            caption=(
                "💳 YANGI HISOB TO‘LDIRISH\n\n"
                f"ID: {user.id}\n"
                f"Username: @{html.escape(user.username or 'yoq')}\n"
                f"Summa: {money(topup['amount'])} so‘m\n"
                f"So‘rov: #{topup['id']}"
            ),
            reply_markup=payment_admin_keyboard(topup["id"]),
        )

        await message.reply_text(
            f"{CHECK} Chek adminga yuborildi. Tekshiruvni kuting."
        )
        return

    # MIJOZNING GOLD SCREENSHOTI
    with db() as con:
        order = con.execute("""
            SELECT * FROM orders
            WHERE user_id=? AND status='awaiting_market'
            ORDER BY id DESC LIMIT 1
        """, (user.id,)).fetchone()

    if order:
        update_order(order["id"], status="market_review")

        await context.bot.send_photo(
            ADMIN_ID,
            message.photo[-1].file_id,
            caption=(
                "📸 MARKET SCREENSHOT\n\n"
                f"Buyurtma: #{order['id']}\n"
                f"Mijoz ID: {user.id}\n"
                f"Gold: {order['quantity']} G"
            ),
            reply_markup=market_admin_keyboard(order["id"]),
        )

        await message.reply_text(
            f"{CHECK} Screenshot adminga yuborildi. Tekshiruvni kuting."
        )
        return

    await message.reply_text("Faol buyurtma topilmadi.", reply_markup=MAIN_MENU)


# ==================================================
# STIKER SAQLASH
# ==================================================

async def sticker_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    sticker_id = update.message.sticker.file_id

    with db() as con:
        con.execute("""
            INSERT INTO settings(key, value)
            VALUES ('order_sticker', ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (sticker_id,))

    await update.message.reply_text("Buyurtma stikeri saqlandi!")


# ==================================================
# MATN XABARLARI
# ==================================================

async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    user = update.effective_user
    value = message.text.strip()

    if user.id != ADMIN_ID:
        # GOLD PASS ID VA NICK
        with db() as con:
            pass_order = con.execute("""
                SELECT * FROM orders
                WHERE user_id=? AND status='awaiting_game_details'
                ORDER BY id DESC LIMIT 1
            """, (user.id,)).fetchone()

        if pass_order:
            update_order(
                pass_order["id"],
                status="details_sent",
                details=value,
            )

            await context.bot.send_message(
                ADMIN_ID,
                f"{PASS} PASS BUYURTMASI\n\n"
                f"Buyurtma: #{pass_order['id']}\n"
                f"Mijoz ID: {user.id}\n"
                f"Mahsulot: {html.escape(pass_order['item'])}\n"
                f"To‘lov: {money(pass_order['price'])} so‘m\n\n"
                f"Game ID va nickname:\n{html.escape(value)}",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "📤 Yetkazib berish",
                        callback_data=f"deliver:{pass_order['id']}",
                    )
                ]]),
            )

            await message.reply_text("Ma’lumotlaringiz adminga yuborildi.")
            return

    # PROMOKOD
    if context.user_data.get("state") == "promo_code":
        order_id = context.user_data.get("promo_order_id")
        order = get_order(order_id) if order_id else None

        if not order or order["status"] != "awaiting_confirmation":
            context.user_data.clear()
            await message.reply_text("Buyurtma topilmadi. Qaytadan boshlang.")
            return

        code = value.upper().replace(" ", "")

        if code not in PROMO_LIMITS:
            await message.reply_text("Promokod noto‘g‘ri.")
            return

        with db() as con:
            promo = con.execute(
                "SELECT * FROM promos WHERE code=?",
                (code,),
            ).fetchone()

            previous = con.execute("""
                SELECT * FROM promo_claims
                WHERE user_id=? AND code=?
            """, (user.id, code)).fetchone()

            if previous:
                await message.reply_text("Siz bu promokoddan avval foydalangansiz.")
                return

            if not promo or promo["used"] >= promo["max_uses"]:
                await message.reply_text("Promokod aktivatsiyalari tugagan.")
                return

            if order["promo_code"]:
                await message.reply_text("Bu buyurtmada promokod mavjud.")
                return

            discounted = (
                order["original_price"] * (100 - PROMO_DISCOUNT) + 50
            ) // 100

            con.execute("""
                UPDATE orders SET promo_code=?, price=?
                WHERE id=?
            """, (code, discounted, order_id))

        context.user_data.clear()
        await show_order(message, get_order(order_id))
        return

    # HISOB TO‘LDIRISH SUMMASI
    if context.user_data.get("state") == "topup_amount":
        try:
            amount = int(value)
        except ValueError:
            await message.reply_text("Summani faqat raqam bilan yuboring.")
            return

        if amount < 1000 or amount > 100000000:
            await message.reply_text("Summani to‘g‘ri kiriting.")
            return

        with db() as con:
            cur = con.execute("""
                INSERT INTO topups(user_id, amount, status, created_at)
                VALUES (?, ?, 'awaiting_receipt', ?)
            """, (
                user.id,
                amount,
                datetime.now().isoformat(timespec="seconds"),
            ))

        context.user_data.clear()
        await send_topup_card(message)
        await message.reply_text(
            f"To‘ldirish so‘rovi: #{cur.lastrowid}\n"
            f"Summa: {money(amount)} so‘m\n\n"
            "To‘lov chekini yuboring."
        )
        return

    # GOLD MIQDORI
    if context.user_data.get("state") == "gold_quantity":
        try:
            quantity = int(value)
        except ValueError:
            await message.reply_text("Gold miqdorini faqat raqam bilan yuboring.")
            return

        await create_gold_order(update, context, quantity)
        return

    # MENYU
    if value == "💳 Hisobni to‘ldirish":
        await topup_start(update, context)
        return

    if value == "👤 Profil":
        await profile(update, context)
        return

    if value == "🪙 Gold xarid qilish":
        await gold_start(update, context)
        return

    if value == "🎟️ Gold Pass sotib olish":
        await pass_start(update, context)
        return

    await message.reply_text(
        "Kerakli bo‘limni menyudan tanlang.",
        reply_markup=MAIN_MENU,
    )


# ==================================================
# BEKOR QILISH
# ==================================================

async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "Amal bekor qilindi.",
        reply_markup=MAIN_MENU,
    )


# ==================================================
# ADMIN PROMOKODLAR
# ==================================================

async def promo_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    with db() as con:
        promos = con.execute(
            "SELECT * FROM promos ORDER BY code"
        ).fetchall()

    lines = ["🎟 PROMOKODLAR HOLATI\n"]

    for promo in promos:
        lines.append(
            f"{promo['code']}\n"
            f"Ishlatilgan: {promo['used']}\n"
            f"Qolgan: {promo['max_uses'] - promo['used']}\n"
        )

    await update.message.reply_text("\n".join(lines))


# ==================================================
# XATOLIKLAR
# ==================================================

async def error_handler(update, context):
    logger.error(
        "Botda xatolik yuz berdi",
        exc_info=(
            type(context.error),
            context.error,
            context.error.__traceback__,
        ) if context.error else None,
    )


# ==================================================
# ISHGA TUSHIRISH
# ==================================================

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN topilmadi.")

    init_db()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .defaults(Defaults(parse_mode=ParseMode.HTML))
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("bekor", cancel_command))
    app.add_handler(CommandHandler("promolar", promo_admin))

    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.Sticker.ALL, sticker_handler))
    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler)
    )

    app.add_error_handler(error_handler)

    logger.info("Yangi eSPORTSuz Gold Shop ishga tushdi.")
    app.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
