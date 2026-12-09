import os
import sys
import datetime
import time
import logging
import html
import sqlite3
import pytz
from telegram import Update, LabeledPrice, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, PreCheckoutQueryHandler,
    MessageHandler, filters, CallbackQueryHandler, ContextTypes, Application
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(SCRIPT_DIR)

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=os.path.join(SCRIPT_DIR, '.env'))
except ImportError:
    pass

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)

try:
    TOKEN = os.environ.get('SUB_BOT_TOKEN')
    OWNER_ID_STR = os.environ.get('OWNER_ID')
    LOG_CHANNEL_ID = os.environ.get('LOG_CHANNEL_ID')

    if not all([TOKEN, OWNER_ID_STR, LOG_CHANNEL_ID]):
        print("CRITICAL ERROR: Missing SUB_BOT_TOKEN, OWNER_ID, or LOG_CHANNEL_ID in .env")
        sys.exit(1)
    OWNER_ID = int(OWNER_ID_STR)
except ValueError:
    print("CRITICAL ERROR: OWNER_ID must be a valid integer.")
    sys.exit(1)

TIMEZONE = pytz.timezone('Asia/Kuala_Lumpur')
DB_PATH = os.path.join(SCRIPT_DIR, 'tickets.db')

# TIER DEFINITIONS FOR PUBLIC PURCHASING (Partner 'p' is Owner-assigned only)
# Format: Payload Name -> (Title, Description, Stars, Duration Days, Code)
PRODUCT_CATALOG = {
    'sub_tier_s':    ("Sultan Tier (S)",     "14 Days Premium Access",              200, 14, 's'),
    'sub_tier_a':    ("Along Tier (A)",      "14 Days Premium Access",              100, 14, 'a'),
    'sub_tier_b+':   ("Bos Tier (B+)",       "14 Days Premium Access",               50, 14, 'b+'),
    'sub_tier_c+':   ("Club Tier (C+)",      "30 Days Access (Approval Required)",  200, 30, 'c+'),
    'sub_tier_c':    ("Cepat Kaya Tier (C)", "14 Days Marketplace Bypass",          100, 14, 'c'),
    'clear_timeout': ("Clear Timeout Pass",  "Instantly lift current timeout",      200,  0, 'none')
}

# ==========================================
# SHARED SQLITE DATABASE HELPERS (tickets.db)
# ==========================================

def get_shared_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn

def init_shared_db():
    try:
        with get_shared_db() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS user_directory (
                    user_id INTEGER PRIMARY KEY,
                    user_name TEXT,
                    username TEXT,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS subscriptions (
                    user_id INTEGER PRIMARY KEY,
                    user_name TEXT,
                    username TEXT,
                    tier TEXT NOT NULL,
                    method TEXT NOT NULL,
                    duration_days INTEGER NOT NULL,
                    started_at REAL NOT NULL,
                    expiry REAL NOT NULL
                );
            """)
            conn.commit()
    except Exception as e:
        print(f"Shared DB Init Error (Sub Bot): {e}")

def upsert_user_directory(user):
    if not user:
        return
    try:
        uid = int(user.id)
        first = getattr(user, 'first_name', '') or ''
        last = getattr(user, 'last_name', '') or ''
        full_name = f"{first} {last}".strip() or f"User {uid}"
        username = getattr(user, 'username', None) or ''
        with get_shared_db() as conn:
            conn.execute(
                "INSERT INTO user_directory (user_id, user_name, username, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET user_name = excluded.user_name, username = excluded.username, updated_at = excluded.updated_at",
                (uid, full_name, username, time.time())
            )
            conn.commit()
    except Exception as e:
        print(f"User Directory Error (Sub Bot): {e}")

def get_existing_active_sub(target_uid: int):
    """Checks tickets.db first, then active_subscriptions.txt for any active plan on this user."""
    now = time.time()
    try:
        with get_shared_db() as conn:
            row = conn.execute(
                "SELECT tier, method, duration_days, started_at, expiry FROM subscriptions WHERE user_id = ?",
                (target_uid,)
            ).fetchone()
            if row and float(row['expiry']) > now:
                return dict(row)
    except Exception:
        pass

    try:
        if os.path.exists("active_subscriptions.txt"):
            with open("active_subscriptions.txt", "r", encoding="utf-8") as f:
                for line in f:
                    raw = line.strip()
                    if not raw or "," not in raw:
                        continue
                    parts = raw.split(',')
                    if len(parts) >= 3 and parts[0].isdigit() and int(parts[0]) == target_uid:
                        exp = float(parts[2])
                        if exp > now:
                            return {
                                'tier': parts[1].lower(),
                                'method': 'Legacy',
                                'duration_days': max(1, int((exp - now) // 86400)),
                                'started_at': now,
                                'expiry': exp
                            }
    except Exception:
        pass
    return None

def upsert_subscription_record(user, tier_code: str, method: str, duration_days: int, started_at: float, expiry: float):
    try:
        uid = int(user.id)
        first = getattr(user, 'first_name', '') or ''
        last = getattr(user, 'last_name', '') or ''
        full_name = f"{first} {last}".strip() or f"User {uid}"
        username = getattr(user, 'username', None) or ''
        with get_shared_db() as conn:
            conn.execute(
                "INSERT INTO subscriptions (user_id, user_name, username, tier, method, duration_days, started_at, expiry) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "user_name = excluded.user_name, username = excluded.username, "
                "tier = excluded.tier, method = excluded.method, duration_days = excluded.duration_days, "
                "started_at = excluded.started_at, expiry = excluded.expiry",
                (uid, full_name, username, tier_code, method, int(duration_days), started_at, expiry)
            )
            conn.commit()
    except Exception as e:
        print(f"Subscription DB Upsert Error (Sub Bot): {e}")

def sync_active_subscriptions_txt(target_uid: int, tier_code: str = None, expiry: float = None):
    """Updates active_subscriptions.txt in clean 3-column format so all bots stay synchronized."""
    lines = []
    if os.path.exists("active_subscriptions.txt"):
        with open("active_subscriptions.txt", "r", encoding="utf-8") as f:
            for line in f:
                raw = line.strip()
                if not raw or "," not in raw:
                    continue
                parts = raw.split(',')
                if len(parts) >= 3 and parts[0].isdigit():
                    if int(parts[0]) == target_uid:
                        continue
                    try:
                        if float(parts[2]) > time.time():
                            lines.append(f"{parts[0]},{parts[1]},{parts[2]}\n")
                    except ValueError:
                        continue
    if tier_code is not None and expiry is not None:
        lines.append(f"{target_uid},{tier_code},{expiry}\n")
    with open("active_subscriptions.txt", "w", encoding="utf-8") as f:
        f.writelines(lines)

def load_timeouts():
    timeouts = {}
    try:
        if os.path.exists("timeouts.txt"):
            with open("timeouts.txt", "r", encoding="utf-8") as f:
                for line in f:
                    if "," in line:
                        parts = line.strip().split(',', 2)
                        uid = int(parts[0])
                        timestamp = float(parts[1])
                        reason = parts[2] if len(parts) > 2 else "No reason"
                        if float(timestamp) > time.time():
                            timeouts[uid] = {'expiry': timestamp, 'reason': reason}
    except:
        pass
    return timeouts

def save_timeouts(timeouts_dict):
    with open("timeouts.txt", "w", encoding="utf-8") as f:
        for uid, data in timeouts_dict.items():
            if data['expiry'] > time.time():
                f.write(f"{uid},{data['expiry']},{data['reason']}\n")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user:
        return
    upsert_user_directory(update.message.from_user)
    msg = (
        "🏬 <b>Welcome to the Tapah Subscriptions Store!</b>\n\n"
        "Purchase premium queue bypasses and elevated post limits instantly using Telegram Stars.\n\n"
        "📊 <b>Tier Matrix</b>\n"
        "<b>1. Sultan (S)</b> - 200 Stars/14 Days\n"
        "• Queue: Instant\n• Limit: 15 items/day\n• Deletion: All Posts\n\n"
        "<b>2. Along (A)</b> - 100 Stars/14 Days\n"
        "• Queue: 15s\n• Limit: 10 items/day\n• Deletion: All Posts\n\n"
        "<b>3. Bos (B+)</b> - 50 Stars/14 Days\n"
        "• Queue: 30s\n• Limit: 5 items/day\n• Deletion: Own Posts\n\n"
        "<b>4. Cepat Kaya (C)</b> - 100 Stars/14 Days\n"
        "• Queue: Instant (Marketplace Only)\n• Limit: 10 items/day\n• Deletion: Own Posts\n\n"
        "<b>5. Club (C+)</b> - 200 Stars/30 Days\n"
        "• Queue: Instant\n• Limit: 10 items/day\n• Deletion: Own Posts\n\n"
        "<i>*Basic (Free) users have a 120s queue and a 2 item/day limit.</i>\n\n"
        "Select a product below to purchase:"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("👑 Sultan (200 Stars)", callback_data='buy_sub_tier_s')],
        [InlineKeyboardButton("🥇 Along (100 Stars)", callback_data='buy_sub_tier_a')],
        [InlineKeyboardButton("👔 Bos (50 Stars)", callback_data='buy_sub_tier_b+')],
        [InlineKeyboardButton("🛍️ Cepat Kaya (100 Stars)", callback_data='buy_sub_tier_c')],
        [InlineKeyboardButton("🏫 Club/Association (200 Stars)", callback_data='buy_sub_tier_c+')],
        [InlineKeyboardButton("🔓 Clear Timeout Pass (200 Stars)", callback_data='buy_clear_timeout')]
    ])
    await update.message.reply_text(msg, parse_mode='HTML', reply_markup=markup)

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    upsert_user_directory(query.from_user)

    if query.data.startswith('buy_'):
        payload_id = query.data.replace('buy_', '')
        if payload_id not in PRODUCT_CATALOG:
            return

        title, desc, price, days, code = PRODUCT_CATALOG[payload_id]
        prices = [LabeledPrice(title, price)]

        await context.bot.send_invoice(
            chat_id=query.from_user.id,
            title=title,
            description=desc,
            payload=payload_id,
            provider_token="",
            currency="XTR",
            prices=prices
        )

async def precheckout_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.pre_checkout_query
    if query.invoice_payload not in PRODUCT_CATALOG:
        await query.answer(ok=False, error_message="Product not found or unavailable.")
    else:
        await query.answer(ok=True)

async def successful_payment_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payment = update.message.successful_payment
    payload = payment.invoice_payload
    user = update.message.from_user
    uid = user.id
    upsert_user_directory(user)

    if payload not in PRODUCT_CATALOG:
        return
    title, desc, price, days, code = PRODUCT_CATALOG[payload]

    if payload == 'clear_timeout':
        timeouts = load_timeouts()
        if uid in timeouts:
            del timeouts[uid]
            save_timeouts(timeouts)
            await update.message.reply_text("✅ <b>Timeout Cleared!</b> You can now use the bots again.", parse_mode='HTML')
            try:
                await context.bot.send_message(
                    chat_id=LOG_CHANNEL_ID,
                    text=f"🔓 <b>Timeout Cleared (Purchased)</b>\nUser: {html.escape(user.first_name)} (<code>{uid}</code>)\nItem: {html.escape(title)}\nPaid: {price} Stars",
                    parse_mode='HTML'
                )
            except:
                pass
        else:
            await update.message.reply_text("✅ Purchase successful, but you didn't have an active timeout!")
    else:
        now = time.time()
        existing = get_existing_active_sub(uid)
        if existing and existing['tier'] == code and float(existing['expiry']) > now:
            # Renewing the same tier: stack the new days onto the existing expiry
            expiry = float(existing['expiry']) + (days * 86400)
            started_at = float(existing['started_at'])
            total_days = int(existing['duration_days']) + days
        else:
            expiry = now + (days * 86400)
            started_at = now
            total_days = days

        sync_active_subscriptions_txt(uid, code, expiry)
        upsert_subscription_record(user, code, 'Stars', total_days, started_at, expiry)

        expiry_str = datetime.datetime.fromtimestamp(expiry, TIMEZONE).strftime('%Y-%m-%d %I:%M %p')
        await update.message.reply_text(
            f"🎉 <b>Purchase Successful!</b>\n\n"
            f"You are now subscribed to <b>{html.escape(title)}</b>.\n"
            f"📅 <b>Valid Until:</b> {expiry_str}\n\n"
            f"Return to the main bot and check 'My Status' to see your new perks!",
            parse_mode='HTML'
        )
        try:
            raw_username = f"@{html.escape(user.username)}" if user.username else "Not available"
            await context.bot.send_message(
                chat_id=LOG_CHANNEL_ID,
                text=(
                    f"💰 <b>New Subscription (Telegram Stars)</b>\n"
                    f"<b>User:</b> {html.escape(user.first_name)} (<code>{uid}</code>)\n"
                    f"<b>Username:</b> {raw_username}\n"
                    f"<b>Tier:</b> {html.escape(title)} (+{days} Days)\n"
                    f"<b>Paid:</b> {price} Stars\n"
                    f"<b>Valid Until:</b> {expiry_str}"
                ),
                parse_mode='HTML'
            )
        except:
            pass

async def post_init(application: Application):
    try:
        await application.bot.send_message(chat_id=OWNER_ID, text="✅ Subscription Store Bot is Online!")
    except:
        pass

def main():
    init_shared_db()
    application = ApplicationBuilder().token(TOKEN).post_init(post_init).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(button_handler, pattern='^buy_'))
    application.add_handler(PreCheckoutQueryHandler(precheckout_callback))
    application.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment_callback))

    print("--- Subscription Store Bot is Online ---")
    application.run_polling()

if __name__ == '__main__':
    main()
