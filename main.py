import os
import sys
import datetime
import time
import re
import asyncio
import logging
import html
import json
import sqlite3

# Force the bot to use its own directory
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(SCRIPT_DIR)

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=os.path.join(SCRIPT_DIR, '.env'))
except ImportError:
    pass

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import (
    ApplicationBuilder, MessageHandler, filters, CommandHandler,
    ConversationHandler, CallbackQueryHandler, ContextTypes, Application
)
from telegram.error import NetworkError
from typing import Set, Dict, Any, Union, Optional
import pytz

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)

try:
    TOKEN = os.environ.get('BOT_TOKEN')
    SUB_BOT_URL = os.environ.get('SUB_BOT_URL', 'https://t.me/')
    TICKET_APP_URL = os.environ.get('TICKET_APP_URL', '').strip()
    CHANNEL_ID = os.environ.get('CHANNEL_ID')
    OWNER_ID_STR = os.environ.get('OWNER_ID')
    LOG_CHANNEL_ID = os.environ.get('LOG_CHANNEL_ID')
    MOD_LOG_CHANNEL_ID = os.environ.get('MOD_LOG_CHANNEL_ID')

    required_vars = {
        'BOT_TOKEN': TOKEN,
        'CHANNEL_ID': CHANNEL_ID,
        'OWNER_ID': OWNER_ID_STR,
        'LOG_CHANNEL_ID': LOG_CHANNEL_ID,
        'MOD_LOG_CHANNEL_ID': MOD_LOG_CHANNEL_ID
    }
    missing_vars = [name for name, val in required_vars.items() if not val]
    if missing_vars:
        print(f"CRITICAL ERROR: Missing .env variables: {', '.join(missing_vars)}")
        sys.exit(1)

    OWNER_ID = int(OWNER_ID_STR)
except ValueError:
    print("CRITICAL ERROR: OWNER_ID must be a valid integer.")
    sys.exit(1)

TIMEZONE = pytz.timezone('Asia/Kuala_Lumpur')
BOT_START_TIME = datetime.datetime.now()
DB_PATH = os.path.join(SCRIPT_DIR, 'tickets.db')

START_HOUR = 21
END_HOUR = 18

LINKS_ENABLED = True
PHOTOS_ENABLED = True
AUTO_REPLY_ENABLED = True
AUTO_REPLY_TEXT = "Use @TapahConfessionBot to submit your confession\n\nIf you're trying to contact the owner, just leave the message as-is.\n\n-Dev"
AUTO_REPLY_PAUSE_DURATION = 86400

# limit = -1 means unlimited media/links per day
TIER_CONFIG = {
    'b':  {'name': 'Biasa',      'code': 'B',  'price': 'Free',                     'queue': 120, 'limit': 2,  'delete': 'own', 'delete_cooldown': 60},
    'b+': {'name': 'Bos',        'code': 'B+', 'price': '50 Stars/bi-weekly',       'queue': 30,  'limit': 5,  'delete': 'own', 'delete_cooldown': 60},
    'a':  {'name': 'Along',      'code': 'A',  'price': '100 Stars/bi-weekly',      'queue': 15,  'limit': 10, 'delete': 'all', 'delete_cooldown': 60},
    's':  {'name': 'Sultan',     'code': 'S',  'price': '200 Stars/bi-weekly',      'queue': 0,   'limit': 15, 'delete': 'all', 'delete_cooldown': 60},
    'c+': {'name': 'Club',       'code': 'C+', 'price': '200 Stars/month',          'queue': 0,   'limit': 10, 'delete': 'own', 'delete_cooldown': 60},
    'c':  {'name': 'Cepat Kaya', 'code': 'C',  'price': '100 Stars/bi-weekly',      'queue': 120, 'limit': 10, 'delete': 'own', 'delete_cooldown': 60},
    'p':  {'name': 'Partner',    'code': 'P',  'price': 'Partner (Owner Assigned)', 'queue': 0,   'limit': -1, 'delete': 'all', 'delete_cooldown': 30}
}

def format_duration(seconds: Union[int, float]) -> str:
    seconds = int(seconds)
    if seconds <= 0: return "0 seconds"
    if seconds < 60: return f"{seconds} second" + ("s" if seconds != 1 else "")
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    parts = []
    if hours > 0: parts.append(f"{hours} hour" + ("s" if hours > 1 else ""))
    if minutes > 0: parts.append(f"{minutes} minute" + ("s" if minutes > 1 else ""))
    if secs > 0 and hours == 0: parts.append(f"{secs} second" + ("s" if secs > 1 else ""))
    return " ".join(parts)

GUIDE_TEXT = (
    "<b>✏️ UiTM Tapah Confession Bot Guide ✏️</b>\n\n"
    "<u>Posts & Tier-Based Queue</u>\n"
    "- Confessions are queued independently by subscription tier. Basic users do not wait behind Premium users.\n"
    "- Tier queues range from Instant to 2 minutes based on your plan.\n\n"
    "<u>Marketplace / Advertisements 🛒</u>\n"
    "- <b>DO NOT post ads here.</b> All ads must go to our dedicated Marketplace bot: <b>@MarketTapahBot</b>.\n"
    "- <b>Strict Penalty:</b> Posting an advertisement inside this Confession channel will result in an immediate 1-WEEK timeout.\n\n"
    "<u>Mature Content 🔞</u>\n"
    "- Promoting explicit content will result in an instant and permanent ban. No appeals.\n\n"
    "<u>Deletion & Queue Management</u>\n"
    "- To delete a LIVE post, forward the message to the bot from the channel.\n"
    "- Sending the word \"delete\" directly to the bot will result in a timeout.\n"
    "- To cancel your PENDING posts that are still in the queue, click 'Clear My Queue' in the menu.\n\n"
    "<u>Subscriptions & Timeouts</u>\n"
    "- Optional Subscriptions improve bot interaction and queue times. Non-refundable.\n"
    "- Clubs/Associations must apply for approval via the Store bot.\n"
    "- Timed punishments are imposed for rule-breaking. Users can instantly lift their own timeout by purchasing a 'Clear Timeout' pass for 200 Stars in the Subscription Store.\n\n"
    "<u>Developer/Admin/Moderator (Dev/Mod)</u>\n"
    "- Any decision made by the Dev, Admins, and Mods is with their own level of judgement and should not be questioned."
)

TNC_TEXT = (
    "👋 Welcome to Tapah Confession Bot!\n\n"
    "<b>NOTICE: We now have a dedicated Marketplace Bot!</b>\n"
    "If you want to post an Advertisement, you must use @MarketTapahBot.\n\n"
    "By tapping below, you acknowledge and agree to fully abide by the updated rules, and you understand that posting an ad here will result in a 1-week timeout."
)

user_delete_cooldowns: Dict[int, datetime.datetime] = {}
auto_reply_pauses: Dict[int, float] = {}
pending_submissions: Dict[int, Dict[str, Any]] = {}
action_states: Dict[int, str] = {}
AWAITING_HELP_MESSAGE = 0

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

                CREATE TABLE IF NOT EXISTS post_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_type TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    message_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    username TEXT,
                    user_tier TEXT NOT NULL DEFAULT 'b',
                    content_type TEXT NOT NULL,
                    content TEXT,
                    photo_file_id TEXT,
                    is_partner INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    actioned_by INTEGER,
                    actioned_by_name TEXT,
                    action_taken TEXT,
                    actioned_at REAL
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

                CREATE TABLE IF NOT EXISTS staff_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor_id INTEGER NOT NULL,
                    actor_name TEXT,
                    actor_username TEXT,
                    actor_role TEXT NOT NULL,
                    action_category TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    target_id INTEGER,
                    target_name TEXT,
                    target_username TEXT,
                    channel_type TEXT,
                    duration TEXT,
                    details TEXT,
                    source TEXT NOT NULL DEFAULT 'dashboard',
                    created_at REAL NOT NULL
                );
            """)
            conn.commit()
    except Exception as e:
        print(f"Shared DB Init Error: {e}")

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
        print(f"User Directory Error: {e}")

def record_post_log(channel_type: str, channel_id: str, message_id: int, job_info: Dict[str, Any], content_type: str, text_content: str = None):
    try:
        uid = int(job_info.get('user_id', 0))
        uname = str(job_info.get('user_name', 'Unknown'))
        username = job_info.get('username') or ''
        tier = str(job_info.get('tier', 'b')).lower()
        is_partner = 1 if tier == 'p' else 0
        body = text_content if text_content is not None else (job_info.get('caption') or '')
        photo_id = job_info.get('photo') if content_type == 'Photo' else None

        with get_shared_db() as conn:
            conn.execute(
                "INSERT INTO post_logs (channel_type, channel_id, message_id, user_id, user_name, username, user_tier, content_type, content, photo_file_id, is_partner, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (channel_type, str(channel_id), int(message_id), uid, uname, username, tier, content_type, body, photo_id, is_partner, time.time())
            )
            conn.commit()
    except Exception as e:
        print(f"Post Log DB Error: {e}")

def record_staff_action(
    executor,
    action_category: str,
    action_type: str,
    target_id: Optional[int] = None,
    details: str = '',
    duration: Optional[str] = None,
    channel_type: Optional[str] = 'main',
    source: str = 'main_bot'
):
    """Logs Owner/Admin/Moderator actions from Telegram into tickets.db for the Team -> Staff Actions page."""
    try:
        if not executor or not hasattr(executor, 'id'):
            return
        actor_id = int(executor.id)
        actor_role = get_staff_role(actor_id)
        if actor_role == 'user':
            return

        first = getattr(executor, 'first_name', '') or ''
        last = getattr(executor, 'last_name', '') or ''
        actor_name = f"{first} {last}".strip() or f"User {actor_id}"
        actor_username = getattr(executor, 'username', None) or ''

        target_name = ''
        target_username = ''
        with get_shared_db() as conn:
            if target_id is not None:
                row = conn.execute(
                    "SELECT user_name, username FROM user_directory WHERE user_id = ?",
                    (int(target_id),)
                ).fetchone()
                if row:
                    target_name = row['user_name'] or ''
                    target_username = row['username'] or ''
            conn.execute(
                "INSERT INTO staff_actions "
                "(actor_id, actor_name, actor_username, actor_role, action_category, action_type, target_id, target_name, target_username, channel_type, duration, details, source, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    actor_id, actor_name, actor_username, actor_role,
                    action_category, action_type,
                    int(target_id) if target_id is not None else None,
                    target_name, target_username,
                    channel_type, duration, details, source, time.time()
                )
            )
            conn.commit()
    except Exception as e:
        print(f"Record Staff Action Error: {e}")

def upsert_subscription_record(target_uid: int, tier_code: str, method: str, duration_days: int, started_at: float, expiry: float):
    try:
        with get_shared_db() as conn:
            row = conn.execute("SELECT user_name, username FROM user_directory WHERE user_id = ?", (target_uid,)).fetchone()
            u_name = row['user_name'] if row else ''
            u_handle = row['username'] if row else ''
            conn.execute(
                "INSERT INTO subscriptions (user_id, user_name, username, tier, method, duration_days, started_at, expiry) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name ELSE subscriptions.user_name END, "
                "username = CASE WHEN excluded.username != '' THEN excluded.username ELSE subscriptions.username END, "
                "tier = excluded.tier, method = excluded.method, duration_days = excluded.duration_days, "
                "started_at = excluded.started_at, expiry = excluded.expiry",
                (target_uid, u_name, u_handle, tier_code, method, int(duration_days), started_at, expiry)
            )
            conn.commit()
    except Exception as e:
        print(f"Subscription DB Upsert Error: {e}")

def delete_subscription_record(target_uid: int):
    try:
        with get_shared_db() as conn:
            conn.execute("DELETE FROM subscriptions WHERE user_id = ?", (target_uid,))
            conn.commit()
    except Exception as e:
        print(f"Subscription DB Delete Error: {e}")

def sync_active_subscriptions_txt(target_uid: int, tier_code: str = None, expiry: float = None):
    """Updates active_subscriptions.txt in clean 3-column format so all bots stay compatible."""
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

def get_ticket_keyboard():
    if TICKET_APP_URL.startswith('https://'):
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🎫 Open Support / Appeal Ticket", web_app=WebAppInfo(url=TICKET_APP_URL))]
        ])
    return None

def load_banned_words() -> Set[str]:
    try:
        if os.path.exists("banned_words.txt"):
            with open("banned_words.txt", "r", encoding="utf-8") as f: return {line.strip().lower() for line in f if line.strip()}
    except: pass
    return set()

def load_banned_users() -> Dict[int, str]:
    banned = {}
    try:
        if os.path.exists("banned_users.txt"):
            with open("banned_users.txt", "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or "," not in line: continue
                    parts = line.split(',', 1)
                    if parts[0].isdigit(): banned[int(parts[0])] = parts[1] if len(parts) > 1 else "No reason provided."
    except: pass
    return banned

def load_timeouts() -> Dict[int, Dict[str, Union[float, str]]]:
    timeouts = {}
    try:
        if os.path.exists("timeouts.txt"):
            with open("timeouts.txt", "r", encoding="utf-8") as f:
                for line in f:
                    if "," in line:
                        parts = line.strip().split(',', 2)
                        uid = int(parts[0])
                        timestamp = float(parts[1])
                        reason = parts[2] if len(parts) > 2 else "No reason provided."
                        if float(timestamp) > time.time(): timeouts[uid] = {'expiry': timestamp, 'reason': reason}
    except: pass
    return timeouts

def save_timeouts_to_disk(timeouts_dict):
    with open("timeouts.txt", "w", encoding="utf-8") as f:
        for uid, data in timeouts_dict.items():
            if data['expiry'] > time.time(): f.write(f"{uid},{data['expiry']},{data['reason']}\n")

def load_admins() -> Set[int]:
    try:
        if os.path.exists("admins.txt"):
            with open("admins.txt", "r", encoding="utf-8") as f: return {int(line.strip()) for line in f if line.strip().isdigit()}
    except: pass
    return set()

def load_moderators() -> Set[int]:
    try:
        if os.path.exists("moderators.txt"):
            with open("moderators.txt", "r", encoding="utf-8") as f: return {int(line.strip()) for line in f if line.strip().isdigit()}
    except: pass
    return set()

def load_watched_users() -> Set[int]:
    try:
        if os.path.exists("watched_users.txt"):
            with open("watched_users.txt", "r", encoding="utf-8") as f:
                return {int(line.strip()) for line in f if line.strip().isdigit()}
    except: pass
    return set()

def save_watched_users(watched_set: Set[int]):
    with open("watched_users.txt", "w", encoding="utf-8") as f:
        for uid in sorted(watched_set):
            f.write(f"{uid}\n")

def get_user_tier(uid: int) -> str:
    if uid == OWNER_ID: return 's'
    latest_tier = 'b'
    try:
        if os.path.exists("active_subscriptions.txt"):
            with open("active_subscriptions.txt", "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip() and "," in line:
                        parts = line.strip().split(',')
                        if len(parts) < 3: continue
                        user_str, tier, expiry_str = parts[0], parts[1], parts[2]
                        if int(user_str) == uid and float(expiry_str) > time.time():
                            t = tier.lower()
                            if t == 'tier1': t = 's'
                            elif t == 'tier2': t = 'a'
                            elif t == 'club': t = 'c+'
                            elif t == 'partner': t = 'p'
                            if t in TIER_CONFIG:
                                latest_tier = t
    except: pass
    return latest_tier

def load_agreed_users() -> Set[int]:
    try:
        if os.path.exists("agreed_users_main.txt"):
            with open("agreed_users_main.txt", "r", encoding="utf-8") as f: return {int(line.strip()) for line in f if line.strip().isdigit()}
    except: pass
    return set()

def save_agreed_user(uid):
    users = load_agreed_users()
    if uid not in users:
        with open("agreed_users_main.txt", "a", encoding="utf-8") as f: f.write(f"{uid}\n")

def load_known_users() -> Set[int]:
    try:
        if os.path.exists("users_main.txt"):
            with open("users_main.txt", "r", encoding="utf-8") as f: return {int(line.strip()) for line in f if line.strip().isdigit()}
    except: pass
    return set()

def save_user(uid):
    users = load_known_users()
    if uid not in users:
        with open("users_main.txt", "a", encoding="utf-8") as f: f.write(f"{uid}\n")

def load_persistent_queue() -> list:
    try:
        if os.path.exists("persistent_queue_main.json"):
            with open("persistent_queue_main.json", "r", encoding="utf-8") as f: return json.load(f)
    except: pass
    return []

def save_persistent_queue(queue_list: list):
    with open("persistent_queue_main.json", "w", encoding="utf-8") as f: json.dump(queue_list, f, ensure_ascii=False, indent=4)

def load_tier_times() -> Dict[str, datetime.datetime]:
    try:
        if os.path.exists("tier_times_main.json"):
            with open("tier_times_main.json", "r", encoding="utf-8") as f:
                data = json.load(f)
                return {k: datetime.datetime.fromtimestamp(v, TIMEZONE) for k, v in data.items()}
    except: pass
    return {}

def save_tier_times(times_dict: Dict[str, datetime.datetime]):
    with open("tier_times_main.json", "w", encoding="utf-8") as f: json.dump({k: v.timestamp() for k, v in times_dict.items()}, f)

def load_ad_reminders() -> Dict[str, int]:
    try:
        if os.path.exists("ad_reminders.json"):
            with open("ad_reminders.json", "r", encoding="utf-8") as f: return json.load(f)
    except: pass
    return {}

def save_ad_reminders(data: Dict[str, int]):
    with open("ad_reminders.json", "w", encoding="utf-8") as f: json.dump(data, f)

def get_daily_usage(uid: int) -> int:
    today = datetime.datetime.now(TIMEZONE).strftime('%Y-%m-%d')
    try:
        if os.path.exists("daily_usage_shared.json"):
            with open("daily_usage_shared.json", "r", encoding="utf-8") as f:
                data = json.load(f)
                if str(uid) in data and data[str(uid)]['date'] == today: return data[str(uid)]['count']
    except: pass
    return 0

def increment_daily_usage(uid: int):
    today = datetime.datetime.now(TIMEZONE).strftime('%Y-%m-%d')
    data = {}
    try:
        if os.path.exists("daily_usage_shared.json"):
            with open("daily_usage_shared.json", "r", encoding="utf-8") as f: data = json.load(f)
    except: pass
    if str(uid) not in data or data[str(uid)]['date'] != today: data[str(uid)] = {'date': today, 'count': 0}
    data[str(uid)]['count'] += 1
    with open("daily_usage_shared.json", "w", encoding="utf-8") as f: json.dump(data, f)

def append_post_history(message_id: int, user_id: int):
    with open("post_history_main.txt", "a", encoding="utf-8") as f: f.write(f"{message_id},{user_id},0\n")

def query_post_history(message_id: int) -> Dict[str, Any]:
    try:
        if os.path.exists("post_history_main.txt"):
            with open("post_history_main.txt", "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip() and "," in line:
                        msg_id, uid, _ = line.strip().split(',')
                        if int(msg_id) == message_id: return {'user_id': int(uid)}
    except: pass
    return {'user_id': None}

def recalculate_queues(pq_list: list) -> list:
    now_tz = datetime.datetime.now(TIMEZONE)
    now_ts = now_tz.timestamp()
    base_delay = get_seconds_until_active() if not is_bot_active() else 0
    start_ts = now_ts + base_delay
    new_tier_times = {}
    for job in pq_list:
        t = job.get('tier', 'b')
        q_dur = TIER_CONFIG.get(t, TIER_CONFIG['b'])['queue']
        queue_start = max(start_ts, new_tier_times.get(t, start_ts))
        new_sched = queue_start + q_dur
        job['scheduled_time'] = new_sched
        new_tier_times[t] = new_sched

    current_tier_times = load_tier_times()
    for t_key in list(current_tier_times.keys()):
        if t_key in new_tier_times: current_tier_times[t_key] = datetime.datetime.fromtimestamp(new_tier_times[t_key], TIMEZONE)
        else: current_tier_times[t_key] = now_tz
    for t_key, sched in new_tier_times.items():
        if t_key not in current_tier_times: current_tier_times[t_key] = datetime.datetime.fromtimestamp(sched, TIMEZONE)

    save_tier_times(current_tier_times)
    return pq_list

def load_time_settings():
    global START_HOUR, END_HOUR
    try:
        if os.path.exists("active_time.txt"):
            with open("active_time.txt", "r", encoding="utf-8") as f:
                parts = f.read().strip().split(',')
                START_HOUR = int(parts[0])
                END_HOUR = int(parts[1])
    except: pass

def save_time_settings():
    with open("active_time.txt", "w", encoding="utf-8") as f: f.write(f"{START_HOUR},{END_HOUR}")

def load_autoreply_settings():
    global AUTO_REPLY_ENABLED, AUTO_REPLY_TEXT
    try:
        if os.path.exists("autoreply_settings.json"):
            with open("autoreply_settings.json", "r", encoding="utf-8") as f:
                data = json.load(f)
                AUTO_REPLY_ENABLED = bool(data.get("enabled", True))
                if data.get("text"):
                    AUTO_REPLY_TEXT = data["text"]
    except: pass

def save_autoreply_settings():
    with open("autoreply_settings.json", "w", encoding="utf-8") as f:
        json.dump({"enabled": AUTO_REPLY_ENABLED, "text": AUTO_REPLY_TEXT}, f, ensure_ascii=False, indent=2)

load_time_settings()
load_autoreply_settings()

def is_owner(uid: int) -> bool: return uid == OWNER_ID
def is_owner_or_admin(uid: int) -> bool: return uid == OWNER_ID or uid in load_admins()
def is_owner_or_mod(uid: int) -> bool: return is_owner_or_admin(uid) or uid in load_moderators()

def get_staff_role(uid: int) -> str:
    if uid == OWNER_ID: return 'owner'
    if uid in load_admins(): return 'admin'
    if uid in load_moderators(): return 'moderator'
    return 'user'

async def log_admin_action(context: ContextTypes.DEFAULT_TYPE, action_type: str, executor, target_id: int, reason: str, duration: str = None):
    executor_name = html.escape(str(getattr(executor, 'first_name', 'System')))
    executor_uid = getattr(executor, 'id', 'System')

    owner_log = f"🛡️ <b>ADMIN ACTION: {action_type.upper()}</b>\n\n👤 <b>Target ID:</b> <code>{target_id}</code>\n👮 <b>By:</b> {executor_name} (<code>{executor_uid}</code>)\n"
    if duration: owner_log += f"⏳ <b>Duration:</b> {duration}\n"
    owner_log += f"📝 <b>Reason:</b> {html.escape(reason)}"

    mod_log = f"🛡️ <b>MODERATION ACTION: {action_type.upper()}</b>\n\n👤 <b>Target ID:</b> <code>{target_id}</code>\n👮 <b>By:</b> <code>{executor_uid}</code>\n"
    if duration: mod_log += f"⏳ <b>Duration:</b> {duration}\n"
    mod_log += f"📝 <b>Reason:</b> {html.escape(reason)}"

    try: await context.bot.send_message(chat_id=LOG_CHANNEL_ID, text=owner_log, parse_mode='HTML')
    except: pass
    try: await context.bot.send_message(chat_id=MOD_LOG_CHANNEL_ID, text=mod_log, parse_mode='HTML')
    except: pass

async def notify_watched_user_post(bot, job_info: Dict[str, Any], content_type: str, text_content: str = None):
    uid = int(job_info.get('user_id', 0))
    if uid not in load_watched_users():
        return
    raw_username = job_info.get('username')
    display_username = f"@{html.escape(raw_username)}" if raw_username else "Not available"
    safe_name = html.escape(str(job_info.get('user_name', 'Unknown')))
    category = html.escape(str(job_info.get('category', 'Post')))
    alert_text = (
        f"👁️ <b>WATCHLIST ALERT ({category})</b>\n\n"
        f"👤 <b>User ID:</b> <code>{uid}</code>\n"
        f"🏷️ <b>Name:</b> {safe_name}\n"
        f"🔗 <b>Username:</b> {display_username}\n"
        f"📝 <b>Type:</b> {html.escape(content_type)}\n"
    )
    body_text = text_content if text_content is not None else job_info.get('caption')
    if body_text:
        alert_text += f"\n<b>Content:</b>\n{html.escape(body_text)}"
    try:
        if content_type == "Photo" and job_info.get('photo'):
            await bot.send_photo(chat_id=OWNER_ID, photo=job_info['photo'], caption=alert_text[:1024], parse_mode='HTML', read_timeout=30)
            if len(alert_text) > 1024:
                await bot.send_message(chat_id=OWNER_ID, text=alert_text[1024:], parse_mode='HTML', read_timeout=20)
        else:
            await bot.send_message(chat_id=OWNER_ID, text=alert_text, parse_mode='HTML', read_timeout=20)
    except:
        pass

async def is_user_restricted(user_id: int, update: Update=None, context: ContextTypes.DEFAULT_TYPE=None) -> bool:
    if is_owner_or_mod(user_id): return False
    ticket_markup = get_ticket_keyboard()
    banned = load_banned_users()
    if user_id in banned:
        msg = (
            f"🚫 You are permanently banned.\n<b>Reason:</b> {html.escape(banned[user_id])}\n\n"
            f"🎫 <i>Need to submit an appeal or contact support? Tap the button below or send /ticket.</i>"
        )
        if update: await update.message.reply_text(msg, parse_mode='HTML', reply_markup=ticket_markup)
        elif context: await context.bot.send_message(user_id, msg, parse_mode='HTML', reply_markup=ticket_markup)
        return True

    timeouts = load_timeouts()
    if user_id in timeouts:
        expiry = timeouts[user_id]['expiry']
        reason = timeouts[user_id]['reason']
        rem = expiry - time.time()
        if rem > 0:
            msg = (
                f"⏳ You are in timeout. Please wait another {format_duration(rem)}.\n"
                f"<b>Reason:</b> {html.escape(reason)}\n\n"
                f"💡 <i>Tip: You can instantly lift this timeout by purchasing a 'Clear Timeout' pass for 200 Stars in our store: {SUB_BOT_URL}</i>\n"
                f"🎫 <i>To submit an appeal or open a support ticket, tap the button below or send /ticket.</i>"
            )
            if update: await update.message.reply_text(msg, parse_mode='HTML', reply_markup=ticket_markup)
            elif context: await context.bot.send_message(user_id, msg, parse_mode='HTML', reply_markup=ticket_markup)
            return True
        else:
            del timeouts[user_id]
            save_timeouts_to_disk(timeouts)
    return False

def format_time(hour_24: int) -> str:
    am_pm = "AM" if hour_24 < 12 else "PM"
    h = hour_24 if hour_24 <= 12 else hour_24 - 12
    if h == 0: h = 12
    return f"{h:02d}:00 {am_pm}"

def is_bot_active() -> bool:
    now = datetime.datetime.now(TIMEZONE)
    if START_HOUR <= now.hour or now.hour < END_HOUR: return True
    return False

def get_seconds_until_active() -> float:
    now = datetime.datetime.now(TIMEZONE)
    target = now.replace(hour=START_HOUR, minute=0, second=0, microsecond=0)
    if now.hour >= START_HOUR: target += datetime.timedelta(days=1)
    return (target - now).total_seconds()

def check_for_banned_words(text: str) -> bool:
    if not text: return False
    text_lower = text.lower()
    for word in load_banned_words():
        if re.match(r'^\w+$', word):
            pattern = r'(?<!\w)' + re.escape(word) + r'(?!\w)'
            if re.search(pattern, text_lower): return True
        else:
            if word in text_lower: return True
    return False

def contains_link_text(text: str) -> bool:
    if not text: return False
    text_lower = text.lower()
    return "http://" in text_lower or "https://" in text_lower or "www." in text_lower

def create_log_message(job_info: Dict[str, Any], content_type: str, text_content: str = None) -> str:
    raw_username = job_info.get('username')
    display_username = f"@{html.escape(raw_username)}" if raw_username else "Not available"
    safe_name = html.escape(str(job_info['user_name']))
    safe_uid = html.escape(str(job_info['user_id']))
    is_partner = str(job_info.get('tier', 'b')).lower() == 'p'

    header = (
        f"<b>🤝 VERIFIED PARTNER — ADS ALLOWED 🤝</b>\n"
        f"<b>✏️ New {content_type} Main Channel Log (Partner) ✏️</b>\n\n"
    ) if is_partner else f"<b>✏️ New {content_type} Confession Log ✏️</b>\n\n"

    log_message = (
        f"{header}"
        f"<b>User ID:</b> <code>{safe_uid}</code>\n"
        f"<b>Name:</b> {safe_name}\n"
        f"<b>Username:</b> {display_username}\n\n"
    )
    content_to_log = text_content or job_info.get('caption')
    if content_to_log: log_message += f"<b>Content:</b>\n{html.escape(content_to_log)}"
    return log_message

def create_mod_log_message(job_info: Dict[str, Any], content_type: str, text_content: str = None) -> str:
    safe_uid = html.escape(str(job_info['user_id']))
    is_partner = str(job_info.get('tier', 'b')).lower() == 'p'

    if is_partner:
        log_message = (
            f"<b>🤝 VERIFIED PARTNER — ADS ALLOWED 🤝</b>\n"
            f"<b>✏️ New {content_type} Main Channel Log (Moderator) ✏️</b>\n\n"
            f"<b>User ID:</b> <code>{safe_uid}</code>\n\n"
        )
        content_to_log = text_content or job_info.get('caption')
        if content_to_log: log_message += f"<b>Content:</b>\n{html.escape(content_to_log)}"
        log_message += "\n\n<i>🛡️ Partner Post: Do NOT timeout for advertising in the Main Channel.</i>\n"
        return log_message

    log_message = (
        f"<b>✏️ New {content_type} Confession Log (Moderator) ✏️</b>\n\n"
        f"<b>User ID:</b> <code>{safe_uid}</code>\n\n"
    )
    content_to_log = text_content or job_info.get('caption')
    if content_to_log: log_message += f"<b>Content:</b>\n{html.escape(content_to_log)}"
    log_message += f"\n\n<i>Mod Tip: If this is an ad in the Confession channel, timeout for 1 week using:</i>\n<code>/timeout {safe_uid} 10080 Posted ad in Confession channel</code>\n"
    return log_message

def get_tnc_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📖 Read Guide", callback_data='tc_guide')],
        [InlineKeyboardButton("✅ I Agree", callback_data='tc_agree')]
    ])

def get_main_menu(user_id: int):
    keyboard = []
    if is_owner(user_id):
        role_title = "👑 Owner Panel"
        keyboard = [
            [InlineKeyboardButton("📊 Stats", callback_data='menu_stats'), InlineKeyboardButton("📈 Insights", callback_data='menu_insights')],
            [InlineKeyboardButton("⏰ Active Time", callback_data='menu_active_time'), InlineKeyboardButton("🤖 Auto-Reply", callback_data='menu_autoreply')],
            [InlineKeyboardButton("📜 T&C Stats", callback_data='menu_tnc_stats'), InlineKeyboardButton("🤬 Banned Words", callback_data='menu_manage_words')],
            [InlineKeyboardButton("👑 Manage Admins", callback_data='menu_manage_admins'), InlineKeyboardButton("👮‍♂️ Manage Mods", callback_data='menu_manage_mods')],
            [InlineKeyboardButton("🚫 Manage Bans", callback_data='menu_manage_bans'), InlineKeyboardButton("⏳ Manage Timeouts", callback_data='menu_manage_timeouts')],
            [InlineKeyboardButton("👁️ Watchlist", callback_data='menu_manage_watch'), InlineKeyboardButton("🔗 Toggle Links", callback_data='menu_toggle_links')],
            [InlineKeyboardButton("📸 Toggle Photos", callback_data='menu_toggle_photos'), InlineKeyboardButton("🎁 Gift Sub", callback_data='trig_gift')],
            [InlineKeyboardButton("❌ Revoke Sub", callback_data='trig_revoke'), InlineKeyboardButton("🚀 Force Post", callback_data='trig_forcepost')],
            [InlineKeyboardButton("🛒 Subscriptions", url=SUB_BOT_URL), InlineKeyboardButton("📖 Read Guide", callback_data='menu_guide')],
            [InlineKeyboardButton("👤 My Status", callback_data='menu_my_status'), InlineKeyboardButton("🗑️ Clear My Queue", callback_data='menu_clear')],
            [InlineKeyboardButton("🗑️ Clear All Queues", callback_data='menu_clear_global'), InlineKeyboardButton("❌ Close Menu", callback_data='menu_close')]
        ]
    elif is_owner_or_admin(user_id):
        role_title = "🛡️ Admin Panel"
        keyboard = [
            [InlineKeyboardButton("📈 Insights", callback_data='menu_insights'), InlineKeyboardButton("⏳ Manage Timeouts", callback_data='menu_manage_timeouts')],
            [InlineKeyboardButton("🤬 Banned Words", callback_data='menu_manage_words'), InlineKeyboardButton("🚫 Manage Bans", callback_data='menu_manage_bans')],
            [InlineKeyboardButton("🚀 Force Post", callback_data='trig_forcepost'), InlineKeyboardButton("👤 My Status", callback_data='menu_my_status')],
            [InlineKeyboardButton("🛒 Subscriptions", url=SUB_BOT_URL), InlineKeyboardButton("📖 Read Guide", callback_data='menu_guide')],
            [InlineKeyboardButton("🗑️ Clear My Queue", callback_data='menu_clear'), InlineKeyboardButton("🗑️ Clear All Queues", callback_data='menu_clear_global')],
            [InlineKeyboardButton("❌ Close Menu", callback_data='menu_close')]
        ]
    elif is_owner_or_mod(user_id):
        role_title = "👮‍♂️ Moderator Panel"
        keyboard = [
            [InlineKeyboardButton("📈 Insights", callback_data='menu_insights'), InlineKeyboardButton("⏳ Manage Timeouts", callback_data='menu_manage_timeouts')],
            [InlineKeyboardButton("🛒 Subscriptions", url=SUB_BOT_URL), InlineKeyboardButton("📖 Read Guide", callback_data='menu_guide')],
            [InlineKeyboardButton("👤 My Status", callback_data='menu_my_status')],
            [InlineKeyboardButton("🗑 Clear My Queue", callback_data='menu_clear'), InlineKeyboardButton("🗑️ Clear All Queues", callback_data='menu_clear_global')],
            [InlineKeyboardButton("❌ Close Menu", callback_data='menu_close')]
        ]
    else:
        role_title = "User"
        keyboard = [
            [InlineKeyboardButton("🛒 Subscriptions", url=SUB_BOT_URL), InlineKeyboardButton("📈 View Queue", callback_data='menu_insights')],
            [InlineKeyboardButton("👤 My Status", callback_data='menu_my_status'), InlineKeyboardButton("📖 Read Guide", callback_data='menu_guide')],
            [InlineKeyboardButton("🤬 View Banned Words", callback_data='menu_view_words')],
            [InlineKeyboardButton("🛡️ Become Moderator", callback_data='req_mod')],
            [InlineKeyboardButton("🗑️ Clear My Queue", callback_data='menu_clear'), InlineKeyboardButton("❌ Close Menu", callback_data='menu_close')]
        ]
    if TICKET_APP_URL.startswith('https://'):
        btn_label = "✨ Dashboard & Tickets" if is_owner_or_mod(user_id) else "🎫 Support Tickets"
        keyboard.insert(0, [InlineKeyboardButton(btn_label, web_app=WebAppInfo(url=TICKET_APP_URL))])
    return role_title, InlineKeyboardMarkup(keyboard)

async def execute_post_text(bot, job_info):
    try:
        msg = await bot.send_message(chat_id=job_info['chat_id'], text=job_info['text'], read_timeout=20)
        append_post_history(msg.message_id, job_info['user_id'])
        record_post_log('main', job_info['chat_id'], msg.message_id, job_info, 'Text', job_info['text'])
        await bot.send_message(chat_id=LOG_CHANNEL_ID, text=create_log_message(job_info, "Text", job_info['text']), parse_mode='HTML', read_timeout=20)
        await bot.send_message(chat_id=MOD_LOG_CHANNEL_ID, text=create_mod_log_message(job_info, "Text", job_info['text']), parse_mode='HTML', read_timeout=20)
        await notify_watched_user_post(bot, job_info, "Text", job_info['text'])
    except Exception as e:
        print(f"Execute Post Text Error: {e}")

async def execute_post_photo(bot, job_info):
    try:
        msg = await bot.send_photo(chat_id=job_info['chat_id'], photo=job_info['photo'], caption=job_info['caption'], read_timeout=30)
        append_post_history(msg.message_id, job_info['user_id'])
        record_post_log('main', job_info['chat_id'], msg.message_id, job_info, 'Photo', job_info.get('caption'))
        await bot.send_photo(chat_id=LOG_CHANNEL_ID, photo=job_info['photo'], caption=job_info['caption'])
        await bot.send_message(chat_id=LOG_CHANNEL_ID, text=create_log_message(job_info, "Photo"), parse_mode='HTML', read_timeout=30)
        await bot.send_photo(chat_id=MOD_LOG_CHANNEL_ID, photo=job_info['photo'], caption=job_info['caption'])
        await bot.send_message(chat_id=MOD_LOG_CHANNEL_ID, text=create_mod_log_message(job_info, "Photo"), parse_mode='HTML', read_timeout=30)
        await notify_watched_user_post(bot, job_info, "Photo", job_info.get('caption'))
    except Exception as e:
        print(f"Execute Post Photo Error: {e}")

async def persistent_queue_worker(context: ContextTypes.DEFAULT_TYPE):
    pq = load_persistent_queue()
    if not pq: return
    now_ts = datetime.datetime.now(TIMEZONE).timestamp()
    jobs_to_run = []
    remaining_jobs = []
    for job in pq:
        if now_ts >= job['scheduled_time']: jobs_to_run.append(job)
        else: remaining_jobs.append(job)
    if jobs_to_run:
        save_persistent_queue(remaining_jobs)
        for job in jobs_to_run:
            if job['type'] == 'text': await execute_post_text(context.bot, job)
            else: await execute_post_photo(context.bot, job)

async def group_auto_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not AUTO_REPLY_ENABLED: return
    msg = update.message
    if not msg or not msg.from_user: return
    raw_msg = msg.to_dict()
    is_channel_dm = raw_msg.get('chat', {}).get('is_direct_messages', False)
    if not is_channel_dm: return
    chat_id = msg.chat_id
    now = time.time()
    if str(msg.from_user.id) == str(OWNER_ID):
        auto_reply_pauses[chat_id] = now + AUTO_REPLY_PAUSE_DURATION
        return
    if chat_id in auto_reply_pauses:
        if now < auto_reply_pauses[chat_id]: return
        else: del auto_reply_pauses[chat_id]
    try: await msg.reply_text(AUTO_REPLY_TEXT)
    except: pass

async def _schedule_post_direct(user, context: ContextTypes.DEFAULT_TYPE, submission: Dict[str, Any], target_chat_id: str):
    upsert_user_directory(user)
    user_id = user.id
    is_privileged = is_owner_or_mod(user_id)
    if await is_user_restricted(user_id, context=context): return

    post_type = submission['type']
    text_to_check = submission['text']
    current_tier = get_user_tier(user_id)
    cfg = TIER_CONFIG[current_tier]
    is_partner = (current_tier == 'p')

    has_media_or_link = (post_type == 'photo') or contains_link_text(text_to_check)

    if post_type == 'photo' and not PHOTOS_ENABLED and not is_privileged and not is_partner:
        await context.bot.send_message(user_id, "❌ Photo posts are currently disabled.")
        return

    if contains_link_text(text_to_check) and not LINKS_ENABLED and not is_privileged and not is_partner:
        await context.bot.send_message(user_id, "❌ Link sharing is currently disabled.")
        return

    # Only Owner bypasses banned words; Admins and Moderators are still checked
    if check_for_banned_words(text_to_check) and not is_owner(user_id):
        await context.bot.send_message(user_id, "❌ Your message contains words that are not allowed.")
        return

    # Partner tier (limit < 0) has unlimited media & links
    if has_media_or_link and not is_privileged and cfg['limit'] >= 0:
        usage = get_daily_usage(user_id)
        if usage >= cfg['limit']:
            await context.bot.send_message(user_id, f"❌ You have reached your combined daily limit of {cfg['limit']} images/links for your {cfg['name']} tier.")
            return
        increment_daily_usage(user_id)

    now_tz = datetime.datetime.now(TIMEZONE)
    base_delay = get_seconds_until_active() if not is_bot_active() and not is_privileged else 0

    assigned_tier = current_tier
    if is_privileged:
        final_delay = 0
        scheduled_time = now_tz
    else:
        tier_times = load_tier_times()
        tier_last_time = tier_times.get(current_tier, now_tz)
        if tier_last_time < now_tz:
            tier_last_time = now_tz

        wake_time = now_tz + datetime.timedelta(seconds=base_delay)
        queue_start = max(now_tz, tier_last_time, wake_time)
        queue_duration = cfg['queue']
        scheduled_time = queue_start + datetime.timedelta(seconds=queue_duration)

        tier_times[current_tier] = scheduled_time
        save_tier_times(tier_times)
        final_delay = (scheduled_time - now_tz).total_seconds()

    new_job = {
        'job_id': f"{time.time()}_{user.id}",
        'scheduled_time': scheduled_time.timestamp(),
        'chat_id': target_chat_id,
        'user_id': user.id,
        'user_name': user.first_name,
        'username': user.username,
        'is_immune': is_partner,
        'category': 'Partner Post' if is_partner else 'Confession',
        'type': post_type,
        'tier': assigned_tier,
        'text': text_to_check if post_type == 'text' else None,
        'photo': submission['photo'] if post_type == 'photo' else None,
        'caption': text_to_check if post_type == 'photo' else None
    }

    pq = load_persistent_queue()
    queue_count = sum(1 for j in pq if j.get('tier', 'b') == assigned_tier)
    pq.append(new_job)
    save_persistent_queue(pq)

    if final_delay <= 0:
        label = "Partner post" if is_partner else "Confession"
        await context.bot.send_message(user_id, f"✅ {label} sent instantly!")
    elif base_delay == 0 and final_delay > 0:
        est_time_str = scheduled_time.strftime('%I:%M %p')
        await context.bot.send_message(
            user_id,
            f"🕒 <b>Confession Queued!</b>\nWait Time: <b>{format_duration(final_delay)} ({queue_count} queuing)</b>\nEstimated Post Time: <b>{est_time_str}</b>\n\n💡 <i>Want a better experience? Skip the queue or reduce your wait time by subscribing at {SUB_BOT_URL}</i>",
            parse_mode='HTML'
        )
    else:
        est_time_str = scheduled_time.strftime('%I:%M %p')
        await context.bot.send_message(user_id, f"🌙 Bot is currently in sleep mode. Your post is queued for {est_time_str} ({queue_count} queuing).")

async def handle_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user: return
    user = update.message.from_user
    upsert_user_directory(user)
    user_id = user.id
    if user_id not in load_agreed_users() and not is_owner(user_id):
        await update.message.reply_text(TNC_TEXT, reply_markup=get_tnc_keyboard())
        return
    if await is_user_restricted(user.id, update): return

    target_chat = None
    msg_id = None
    if hasattr(update.message, 'forward_origin') and update.message.forward_origin:
        origin = update.message.forward_origin
        if getattr(origin, 'type', '') == 'channel':
            target_chat = str(origin.chat.id)
            msg_id = getattr(origin, 'message_id', None)
    elif update.message.forward_from_chat:
        target_chat = str(update.message.forward_from_chat.id)
        msg_id = update.message.forward_from_message_id

    if not target_chat or not msg_id: return

    is_channel = (target_chat == str(CHANNEL_ID) or f"@{CHANNEL_ID.lstrip('@')}" == target_chat)

    if is_channel:
        is_privileged = is_owner_or_mod(user_id)
        now = datetime.datetime.now()
        post_record = query_post_history(msg_id)

        if post_record['user_id'] is None:
            await update.message.reply_text("❌ <b>Action Rejected</b>\nThis message cannot be deleted by the bot because it was either posted manually by an Admin or it is too old.", parse_mode='HTML')
            return

        current_tier = get_user_tier(user.id)
        cfg = TIER_CONFIG[current_tier]
        is_partner_deleter = (current_tier == 'p' and not is_privileged)

        if cfg['delete'] == 'own' and post_record['user_id'] != user.id and not is_privileged:
            await update.message.reply_text("❌ Access Denied. Your tier metrics do not match authorship signatures.")
            return

        if not is_privileged:
            del_cd = cfg.get('delete_cooldown', 60)
            last_del = user_delete_cooldowns.get(user_id)
            if last_del and (now - last_del).total_seconds() < del_cd:
                rem = del_cd - (now - last_del).total_seconds()
                await update.message.reply_text(f"⏳ Please wait {format_duration(rem)} before deleting again.")
                return

        try:
            await context.bot.delete_message(chat_id=CHANNEL_ID, message_id=msg_id)
            if not is_privileged: user_delete_cooldowns[user_id] = now
            await update.message.reply_text("🗑 Message successfully deleted from channel.")

            content = update.message.text or update.message.caption or "[Media with no caption]"
            raw_username = user.username
            display_username = f"@{html.escape(raw_username)}" if raw_username else "Not available"
            safe_user = html.escape(str(user.first_name))
            safe_uid = html.escape(str(user_id))
            safe_content = html.escape(content)

            if is_privileged:
                preview_text = content[:240] + ("..." if len(content) > 240 else "")
                record_staff_action(
                    user,
                    action_category='deletion',
                    action_type='Delete Post',
                    target_id=post_record['user_id'],
                    channel_type='main',
                    details=f"Deleted Msg #{msg_id} — {preview_text}"
                )

            partner_banner = "🤝 <b>DELETED BY PARTNER</b> 🤝\n" if is_partner_deleter else ""
            owner_log_txt = (
                f"{partner_banner}🗑 <b>DELETION LOG</b>\n"
                f"<b>By:</b> {safe_user} (<code>{safe_uid}</code>)\n"
                f"<b>Username:</b> {display_username}\n"
                f"<b>Msg ID:</b> <code>{msg_id}</code>\n"
                f"<b>Original Content:</b>\n{safe_content}"
            )
            await context.bot.send_message(chat_id=LOG_CHANNEL_ID, text=owner_log_txt, parse_mode='HTML')

            mod_log_txt = (
                f"{partner_banner}🗑 <b>DELETION LOG (Moderator View)</b>\n"
                f"<b>By User ID:</b> <code>{safe_uid}</code>\n"
                f"<b>Msg ID:</b> <code>{msg_id}</code>\n"
                f"<b>Original Content:</b>\n{safe_content}"
            )
            await context.bot.send_message(chat_id=MOD_LOG_CHANNEL_ID, text=mod_log_txt, parse_mode='HTML')
        except Exception as e: await update.message.reply_text(f"❌ Could not delete: {e}")

async def add_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    try:
        target = int(context.args[0])
        admins = load_admins()
        admins.add(target)
        with open("admins.txt", "w", encoding="utf-8") as f:
            for a in admins: f.write(f"{a}\n")
        await update.message.reply_text(f"🛡️ User <code>{target}</code> is now an Admin.", parse_mode='HTML')
        record_staff_action(update.message.from_user, 'role', 'Add Admin', target_id=target, details='Promoted to admin')
        return True
    except: return False

async def remove_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    try:
        target = int(context.args[0])
        admins = load_admins()
        admins.discard(target)
        with open("admins.txt", "w", encoding="utf-8") as f:
            for a in admins: f.write(f"{a}\n")
        await update.message.reply_text(f"✅ User <code>{target}</code> is no longer an Admin.", parse_mode='HTML')
        record_staff_action(update.message.from_user, 'role', 'Remove Admin', target_id=target, details='Demoted from admin')
        return True
    except: return False

async def add_mod(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner_or_admin(update.message.from_user.id): return False
    try:
        target = int(context.args[0])
        mods = load_moderators()
        mods.add(target)
        with open("moderators.txt", "w", encoding="utf-8") as f:
            for m in mods: f.write(f"{m}\n")
        await update.message.reply_text(f"👮‍♂️ User <code>{target}</code> is now a Moderator.", parse_mode='HTML')
        await log_admin_action(context, "Add Moderator", update.message.from_user, target, "Promoted to moderator")
        record_staff_action(update.message.from_user, 'role', 'Add Moderator', target_id=target, details='Promoted to moderator')
        return True
    except: return False

async def remove_mod(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner_or_admin(update.message.from_user.id): return False
    try:
        target = int(context.args[0])
        mods = load_moderators()
        mods.discard(target)
        with open("moderators.txt", "w", encoding="utf-8") as f:
            for m in mods: f.write(f"{m}\n")
        await update.message.reply_text(f"✅ User <code>{target}</code> is no longer a Moderator.", parse_mode='HTML')
        await log_admin_action(context, "Remove Moderator", update.message.from_user, target, "Demoted from moderator")
        record_staff_action(update.message.from_user, 'role', 'Remove Moderator', target_id=target, details='Demoted from moderator')
        return True
    except: return False

async def watch_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    try:
        target = int(context.args[0])
        watched = load_watched_users()
        watched.add(target)
        save_watched_users(watched)
        await update.message.reply_text(f"👁️ User <code>{target}</code> is now being silently watched.", parse_mode='HTML')
        return True
    except:
        await update.message.reply_text("❌ Format: /watch <user_id>")
        return False

async def unwatch_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    try:
        target = int(context.args[0])
        watched = load_watched_users()
        watched.discard(target)
        save_watched_users(watched)
        await update.message.reply_text(f"✅ Removed user <code>{target}</code> from watchlist.", parse_mode='HTML')
        return True
    except:
        await update.message.reply_text("❌ Format: /unwatch <user_id>")
        return False

async def list_watched_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    watched = sorted(load_watched_users())
    if not watched:
        await update.message.reply_text("👁️ Watchlist is currently empty.")
    else:
        formatted = "\n".join(f"• <code>{uid}</code>" for uid in watched)
        await update.message.reply_text(f"👁️ <b>Watched Users ({len(watched)}):</b>\n{formatted}", parse_mode='HTML')
    return True

async def set_time(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    try:
        start_h = int(context.args[0])
        end_h = int(context.args[1])
        global START_HOUR, END_HOUR
        START_HOUR, END_HOUR = start_h, end_h
        save_time_settings()
        await update.message.reply_text(f"✅ Active time updated!\nStart: {format_time(START_HOUR)}\nEnd/Sleep: {format_time(END_HOUR)}")
        return True
    except: return False

async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.message.from_user.id): return
    msg_text = " ".join(context.args)
    if not msg_text: return
    users = load_known_users()
    await update.message.reply_text(f"📢 Broadcasting to {len(users)} users...")
    sent, failed = 0, 0
    for uid in list(users):
        try:
            await context.bot.send_message(chat_id=uid, text=msg_text)
            sent += 1
            await asyncio.sleep(0.05)
        except: failed += 1
    await update.message.reply_text(f"✅ Finished.\nSuccess: {sent}\nFailed: {failed}")

async def msg_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    try:
        target_id = int(context.args[0])
        message = " ".join(context.args[1:])
        await context.bot.send_message(chat_id=target_id, text=f"👨‍💻 <b>Message from Developer:</b>\n\n{message}", parse_mode='HTML')
        await update.message.reply_text("✅ Message sent successfully.")
        return True
    except:
        await update.message.reply_text("❌ Format: /msg <user_id> <message>")
        return False

async def ban_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.message.from_user
    if not is_owner_or_admin(user.id): return False
    try:
        target = int(context.args[0])
        reason = " ".join(context.args[1:]) if len(context.args) > 1 else "No reason provided."
        banned = load_banned_users()
        banned[target] = reason
        with open("banned_users.txt", "w", encoding="utf-8") as f:
            for u, r in banned.items(): f.write(f"{u},{r}\n")

        pq = load_persistent_queue()
        original_len = len(pq)
        pq = [j for j in pq if j['user_id'] != target]
        pq = recalculate_queues(pq)
        save_persistent_queue(pq)
        cleared_count = original_len - len(pq)

        await update.message.reply_text(f"🚫 User <code>{target}</code> banned.\n<b>Reason:</b> {html.escape(reason)}\n🗑 <b>Cleared {cleared_count} pending posts.</b>", parse_mode='HTML')
        await log_admin_action(context, "Ban", user, target, f"{reason} (Cleared {cleared_count} posts)")
        record_staff_action(user, 'ban', 'Ban', target_id=target, details=f"{reason} (Cleared {cleared_count} posts)")
        return True
    except: return False

async def unban_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.message.from_user
    if not is_owner_or_admin(user.id): return False
    try:
        target = int(context.args[0])
        banned = load_banned_users()
        if target in banned:
            del banned[target]
            with open("banned_users.txt", "w", encoding="utf-8") as f:
                for u, r in banned.items(): f.write(f"{u},{r}\n")
            await update.message.reply_text(f"✅ User <code>{target}</code> unbanned.", parse_mode='HTML')
            await log_admin_action(context, "Unban", user, target, "Ban lifted")
            record_staff_action(user, 'ban', 'Unban', target_id=target, details='Ban lifted')
            return True
        else: return False
    except: return False

async def timeout_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.message.from_user
    if not is_owner_or_mod(user.id): return False
    try:
        target_id = int(context.args[0])
        minutes = int(context.args[1])
        reason = " ".join(context.args[2:]) if len(context.args) > 2 else "No reason provided."
        expiry_time = datetime.datetime.now() + datetime.timedelta(minutes=minutes)

        timeouts = load_timeouts()
        timeouts[target_id] = {'expiry': expiry_time.timestamp(), 'reason': reason}
        save_timeouts_to_disk(timeouts)

        pq = load_persistent_queue()
        original_len = len(pq)
        pq = [j for j in pq if j['user_id'] != target_id]
        pq = recalculate_queues(pq)
        save_persistent_queue(pq)
        cleared_count = original_len - len(pq)

        duration_str = format_duration(minutes * 60)
        await update.message.reply_text(f"⏳ User <code>{target_id}</code> timed out for {duration_str}.\n🗑 <b>Cleared {cleared_count} pending posts.</b>", parse_mode='HTML')
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text=(
                    f"📢 <b>Timeout Notice</b>\nYou have been timed out for {duration_str}.\n"
                    f"<b>Reason:</b> {html.escape(reason)}\n\n"
                    f"💡 <i>Tip: You can instantly lift this timeout by purchasing a 'Clear Timeout' pass for 200 Stars in our store: {SUB_BOT_URL}</i>\n"
                    f"🎫 <i>If you believe this was a mistake, tap the button below or send /ticket to submit an appeal.</i>"
                ),
                parse_mode='HTML',
                reply_markup=get_ticket_keyboard()
            )
        except: pass
        await log_admin_action(context, "Timeout", user, target_id, f"{reason} (Cleared {cleared_count} posts)", duration_str)
        record_staff_action(user, 'timeout', 'Timeout', target_id=target_id, duration=duration_str, details=f"{reason} (Cleared {cleared_count} posts)")
        return True
    except: return False

async def remove_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.message.from_user
    if not is_owner_or_mod(user.id): return False
    try:
        target_id = int(context.args[0])
        timeouts = load_timeouts()
        if target_id in timeouts:
            del timeouts[target_id]
            save_timeouts_to_disk(timeouts)
            await update.message.reply_text(f"✅ Timeout removed for <code>{target_id}</code>.", parse_mode='HTML')
            await log_admin_action(context, "Remove Timeout", user, target_id, "Timeout lifted early")
            record_staff_action(user, 'timeout', 'Remove Timeout', target_id=target_id, details='Timeout lifted early')
            return True
        else: return False
    except: return False

async def add_banned_word(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner_or_admin(update.message.from_user.id): return False
    try:
        word = " ".join(context.args).lower()
        if not word: raise IndexError
        words = load_banned_words()
        words.add(word)
        with open("banned_words.txt", "w", encoding="utf-8") as f:
            for w in words: f.write(f"{w}\n")
        await update.message.reply_text(f"🚫 Banned word added: <code>{html.escape(word)}</code>", parse_mode='HTML')
        record_staff_action(update.message.from_user, 'word', 'Add Banned Word', details=f"Added banned word: {word}")
        return True
    except: return False

async def remove_banned_word(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner_or_admin(update.message.from_user.id): return False
    try:
        word = " ".join(context.args).lower()
        if not word: raise IndexError
        words = load_banned_words()
        words.discard(word)
        with open("banned_words.txt", "w", encoding="utf-8") as f:
            for w in words: f.write(f"{w}\n")
        await update.message.reply_text(f"✅ Banned word removed: <code>{html.escape(word)}</code>", parse_mode='HTML')
        record_staff_action(update.message.from_user, 'word', 'Remove Banned Word', details=f"Removed banned word: {word}")
        return True
    except: return False

async def clear_queue(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user: return
    user_id = update.message.from_user.id
    if await is_user_restricted(user_id, update): return
    pq = load_persistent_queue()
    original_len = len(pq)
    pq = [j for j in pq if j['user_id'] != user_id]
    pq = recalculate_queues(pq)
    save_persistent_queue(pq)
    count = original_len - len(pq)
    await update.message.reply_text(f"✅ Cleared {count} of your pending posts from the queue.")

async def clear_all_queue(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user: return
    if not is_owner_or_mod(update.message.from_user.id): return
    save_persistent_queue([])
    save_tier_times({})
    await update.message.reply_text("✅ Master Queue and all Tier Databases have been cleared.")
    record_staff_action(update.message.from_user, 'other', 'Clear All Queues', details='Cleared Master Confession Queue')

async def gift_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    try:
        target_uid = int(context.args[0])
        tier_code = context.args[1].lower()
        days = int(context.args[2])
        if tier_code == 'partner': tier_code = 'p'
        if tier_code not in TIER_CONFIG or tier_code == 'b' or days <= 0: return False
        now = time.time()
        expiry = now + (days * 86400)
        method = 'Partner' if tier_code == 'p' else 'Gift'

        sync_active_subscriptions_txt(target_uid, tier_code, expiry)
        upsert_subscription_record(target_uid, tier_code, method, days, now, expiry)

        tier_name = TIER_CONFIG[tier_code]['name']
        await update.message.reply_text(f"🎁 Successfully granted <b>{tier_name} ({TIER_CONFIG[tier_code]['code']})</b> ({days} days) to user <code>{target_uid}</code>!", parse_mode='HTML')
        await log_admin_action(context, "Grant Subscription", update.message.from_user, target_uid, f"Granted {tier_name} ({method})", f"{days} days")
        record_staff_action(update.message.from_user, 'subscription', 'Grant Subscription', target_id=target_uid, duration=f"{days} days", details=f"Granted {tier_name} ({method})")
        try:
            if tier_code == 'p':
                await context.bot.send_message(
                    chat_id=target_uid,
                    text=f"🤝 <b>Partner Access Activated!</b>\nThe Developer has granted you <b>Partner</b> access for {days} days. You can advertise directly in the Main Channel with instant posting and unlimited media.",
                    parse_mode='HTML'
                )
            else:
                await context.bot.send_message(
                    chat_id=target_uid,
                    text=f"🎁 <b>You've received a gift!</b>\nThe Developer has granted you <b>{tier_name}</b> access for {days} days.",
                    parse_mode='HTML'
                )
        except: pass
        return True
    except: return False

async def revoke_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner(update.message.from_user.id): return False
    try:
        target_uid = int(context.args[0])
        reason = " ".join(context.args[1:]) if len(context.args) > 1 else "No reason provided"
        revoked = False
        if os.path.exists("active_subscriptions.txt"):
            with open("active_subscriptions.txt", "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip() and "," in line:
                        parts = line.strip().split(',')
                        if parts[0].isdigit() and int(parts[0]) == target_uid:
                            revoked = True
                            break
        if revoked:
            sync_active_subscriptions_txt(target_uid, None, None)
            delete_subscription_record(target_uid)
            await update.message.reply_text(f"✅ Subscription for user <code>{target_uid}</code> has been REVOKED.", parse_mode='HTML')
            await log_admin_action(context, "Revoke Subscription", update.message.from_user, target_uid, reason)
            record_staff_action(update.message.from_user, 'subscription', 'Revoke Subscription', target_id=target_uid, details=reason)
            try: await context.bot.send_message(chat_id=target_uid, text=f"⚠️ <b>Subscription Revoked</b>\nYour subscription has been revoked by the Developer.\n<b>Reason:</b> {html.escape(reason)}", parse_mode='HTML')
            except: pass
            return True
        else: return False
    except: return False

async def force_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not is_owner_or_admin(update.message.from_user.id): return False
    try:
        count_to_post = int(context.args[0])
        if count_to_post <= 0: raise ValueError
        pq = load_persistent_queue()
        if not pq:
            await update.message.reply_text("The queue is currently empty.")
            return True

        pq.sort(key=lambda x: x.get('scheduled_time', 0))
        to_post = pq[:count_to_post]
        remaining = pq[count_to_post:]
        remaining = recalculate_queues(remaining)
        save_persistent_queue(remaining)

        await update.message.reply_text(f"🚀 Force posting {len(to_post)} items right now... Remaining queue times updated!")
        for job in to_post:
            if job['type'] == 'text': await execute_post_text(context.bot, job)
            else: await execute_post_photo(context.bot, job)
            await asyncio.sleep(0.5)

        await update.message.reply_text(f"✅ Successfully force posted {len(to_post)} items!")
        await log_admin_action(context, "Force Post", update.message.from_user, 0, f"Force posted {len(to_post)} queued items ({len(remaining)} remaining)")
        record_staff_action(update.message.from_user, 'other', 'Force Post', details=f"Force posted {len(to_post)} queued items ({len(remaining)} remaining)")
        return True
    except:
        await update.message.reply_text("❌ Format: /forcepost <number>")
        return False

async def ticket_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user: return
    upsert_user_directory(update.message.from_user)
    markup = get_ticket_keyboard()
    if not markup:
        await update.message.reply_text("❌ Support Ticket Mini App is not configured yet.")
        return
    await update.message.reply_text(
        "🎫 <b>Support & Appeal Tickets</b>\n\nTap the button below to open the ticket desk, check your existing tickets, or submit a new issue/appeal:",
        parse_mode='HTML',
        reply_markup=markup
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    if is_owner_or_admin(user_id):
        help_text = (
            "🛠️ <b>Admin & Dev Commands:</b>\n"
            "/ticket - Open Dashboard & Ticket Mini App\n"
            "/forcepost &lt;count&gt; - Force post queued items\n"
            "/ban &lt;id&gt; [reason] - Ban user\n"
            "/unban &lt;id&gt; - Unban user\n"
            "/timeout &lt;id&gt; &lt;mins&gt; [reason] - Timeout user\n"
            "/untimeout &lt;id&gt; - Remove timeout\n"
            "/addmod &lt;id&gt; - Add moderator\n"
            "/removemod &lt;id&gt; - Remove moderator\n"
            "/addadmin &lt;id&gt; - Add admin (Dev only)\n"
            "/removeadmin &lt;id&gt; - Remove admin (Dev only)\n"
            "/watch &lt;id&gt; - Silently watch user posts (Dev only)\n"
            "/unwatch &lt;id&gt; - Remove user from watchlist (Dev only)\n"
            "/watchlist - List watched users (Dev only)\n"
            "/addban &lt;word&gt; - Add banned word\n"
            "/removeban &lt;word&gt; - Remove banned word\n"
            "/settime &lt;start&gt; &lt;end&gt; - Set active hours (24h)\n"
            "/gift &lt;id&gt; &lt;b+/a/s/c+/c/p&gt; &lt;days&gt; - Grant sub or Partner (Dev only)\n"
            "/revoke &lt;id&gt; &lt;reason&gt; - Revoke sub (Dev only)\n"
            "/clearqueue - Clear your pending items\n"
            "/clearallqueue - Clear ENTIRE queue\n"
            "/broadcast &lt;msg&gt; - Send to all users (Dev only)\n"
            "/msg &lt;id&gt; &lt;msg&gt; - Message specific user (Dev only)\n"
        )
        await update.message.reply_text(help_text, parse_mode='HTML')
        return ConversationHandler.END
    elif is_owner_or_mod(user_id):
        help_text = (
            "🛠️ <b>Moderator Commands:</b>\n"
            "/ticket - Open Dashboard & Ticket Mini App\n"
            "/timeout &lt;id&gt; &lt;mins&gt; [reason] - Timeout user\n"
            "/untimeout &lt;id&gt; - Remove timeout\n"
            "/clearqueue - Clear your pending items\n"
            "/clearallqueue - Clear ENTIRE queue\n"
        )
        await update.message.reply_text(help_text, parse_mode='HTML')
        return ConversationHandler.END

    if user_id not in load_agreed_users() and not is_owner(user_id):
        await update.message.reply_text(TNC_TEXT, reply_markup=get_tnc_keyboard())
        return ConversationHandler.END
    if await is_user_restricted(user_id, update): return ConversationHandler.END
    await update.message.reply_text("Send your query. It will be forwarded to the owner.")
    return AWAITING_HELP_MESSAGE

async def forward_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await context.bot.forward_message(chat_id=OWNER_ID, from_chat_id=update.message.chat_id, message_id=update.message.message_id)
    await update.message.reply_text("Sent to owner.")
    return ConversationHandler.END

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user: return ConversationHandler.END
    user_id = update.message.from_user.id
    if user_id in action_states:
        del action_states[user_id]
        await update.message.reply_text("✅ Action cancelled. Returned to normal mode.")
        return ConversationHandler.END
    await update.message.reply_text("Cancelled.")
    return ConversationHandler.END

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user: return
    upsert_user_directory(update.message.from_user)
    user_id = update.message.from_user.id
    if user_id not in load_agreed_users() and not is_owner(user_id):
        await update.message.reply_text(TNC_TEXT, reply_markup=get_tnc_keyboard())
        return
    if await is_user_restricted(user_id, update): return
    save_user(user_id)
    if user_id in action_states: del action_states[user_id]

    role_title, reply_markup = get_main_menu(user_id)
    greeting = f"👋 Hello! (Role: {role_title})\n\n" if role_title != "User" else "👋 Hello!\n\n"
    await update.message.reply_text(
        f"{greeting}Send any text or photo to post it anonymously to the confession channel.\n\nClick a button below for more options:",
        reply_markup=reply_markup
    )

async def menu_button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global LINKS_ENABLED, PHOTOS_ENABLED, AUTO_REPLY_ENABLED
    query = update.callback_query
    await query.answer()
    upsert_user_directory(query.from_user)
    user_id = query.from_user.id

    if query.data == 'req_mod':
        safe_uid = query.from_user.id
        safe_user = html.escape(query.from_user.first_name)
        safe_username = f"@{html.escape(query.from_user.username)}" if query.from_user.username else "N/A"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Approve Mod", callback_data=f"app_mod_{safe_uid}"), InlineKeyboardButton("❌ Reject", callback_data=f"rej_mod_{safe_uid}")]
        ])
        await context.bot.send_message(chat_id=OWNER_ID, text=f"🛡️ <b>New Moderator Request</b>\n\n<b>User:</b> {safe_user}\n<b>Username:</b> {safe_username}\n<b>ID:</b> <code>{safe_uid}</code>", parse_mode='HTML', reply_markup=markup)
        await query.edit_message_text("✅ Your request to become a Moderator has been sent to the Developer. You will be notified if approved.")
        return

    elif query.data.startswith('app_mod_'):
        if not is_owner_or_admin(user_id): return
        target_uid = int(query.data.split('_')[2])
        mods = load_moderators()
        mods.add(target_uid)
        with open("moderators.txt", "w", encoding="utf-8") as f:
            for m in mods: f.write(f"{m}\n")
        await query.edit_message_text(f"✅ Approved User {target_uid} as Moderator.")
        record_staff_action(query.from_user, 'role', 'Approve Moderator', target_id=target_uid, details='Approved moderator request')
        try: await context.bot.send_message(chat_id=target_uid, text="🎉 Congratulations! Your request to become a Moderator has been approved.")
        except: pass
        return

    elif query.data.startswith('rej_mod_'):
        if not is_owner_or_admin(user_id): return
        target_uid = int(query.data.split('_')[2])
        await query.edit_message_text(f"❌ Rejected User {target_uid} as Moderator.")
        record_staff_action(query.from_user, 'role', 'Reject Moderator', target_id=target_uid, details='Declined moderator request')
        try: await context.bot.send_message(chat_id=target_uid, text="❌ Thank you for your interest, but your request to become a Moderator has been declined.")
        except: pass
        return

    elif query.data == 'submit_confession':
        submission = pending_submissions.get(user_id)
        if not submission:
            await query.edit_message_text("❌ Session expired. Please send your message again.")
            return

        await query.edit_message_text("✅ Processing post...")
        await _schedule_post_direct(query.from_user, context, submission, CHANNEL_ID)
        del pending_submissions[user_id]
        return

    elif query.data == 'submit_cancel':
        if user_id in pending_submissions: del pending_submissions[user_id]
        await query.edit_message_text("❌ Submission cancelled.")
        return

    if query.data == 'tc_agree':
        save_agreed_user(user_id)
        role_title, reply_markup = get_main_menu(user_id)
        greeting = f"👋 Hello! (Role: {role_title})\n\n" if role_title != "User" else "👋 Hello!\n\n"
        await query.edit_message_text(
            f"✅ Thank you for agreeing to the Terms and Conditions!\n\n{greeting}Send any text or photo to post it anonymously to the channel.\n\nClick a button below for more options:",
            reply_markup=reply_markup
        )
        return
    elif query.data == 'tc_guide':
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back to T&C", callback_data='tc_back')]])
        await query.edit_message_text(text=GUIDE_TEXT, parse_mode='HTML', reply_markup=markup)
        return
    elif query.data == 'tc_back':
        await query.edit_message_text(text=TNC_TEXT, reply_markup=get_tnc_keyboard())
        return
    if query.data == 'menu_back':
        if user_id in action_states: del action_states[user_id]
        role_title, reply_markup = get_main_menu(user_id)
        greeting = f"👋 Hello! (Role: {role_title})\n\n" if role_title != "User" else "👋 Hello!\n\n"
        await query.edit_message_text(f"{greeting}Send any text or photo to post it anonymously to the channel.\n\nClick a button below for more options:", reply_markup=reply_markup)
    elif query.data == 'menu_guide':
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_back')]])
        await query.edit_message_text(text=GUIDE_TEXT, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_clear':
        pq = load_persistent_queue()
        original_len = len(pq)
        pq = [j for j in pq if j['user_id'] != user_id]
        pq = recalculate_queues(pq)
        save_persistent_queue(pq)
        count = original_len - len(pq)
        await query.edit_message_text(text=f"✅ Cleared {count} of your pending posts from the queue.")

    elif query.data == 'menu_clear_global':
        if not is_owner_or_mod(user_id): return
        save_persistent_queue([])
        save_tier_times({})
        await query.edit_message_text(text="✅ Master Queue and all Tier Databases have been cleared.")
        record_staff_action(query.from_user, 'other', 'Clear All Queues', details='Cleared Master Confession Queue via menu')

    elif query.data == 'menu_close':
        if user_id in action_states: del action_states[user_id]
        await query.edit_message_text(text="👋 Menu closed. Send a message or photo to confess.")

    elif query.data == 'menu_matrix':
        txt = "📊 <b>Tier Matrix (Confessions)</b>\n\n"
        for t_code, cfg in TIER_CONFIG.items():
            if t_code in ('c', 'p'): continue
            queue_str = "Instant" if cfg['queue'] == 0 else f"{cfg['queue']}s"
            limit_str = "Unlimited" if cfg['limit'] < 0 else f"{cfg['limit']}/day"
            txt += f"<b>Tier: {cfg['name']} ({cfg['code']})</b>\n• {cfg['price']}\n• Queue: {queue_str}\n• Image/Link Limit: {limit_str}\n• Deletion: {cfg['delete'].title()} posts\n\n"
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_my_status')]])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_my_status':
        tier = get_user_tier(user_id)
        cfg = TIER_CONFIG[tier]
        queue_text = "Instant (No Queue)" if cfg['queue'] == 0 else format_duration(cfg['queue'])
        limit_text = "Unlimited" if cfg['limit'] < 0 else f"{cfg['limit']} items/day"

        txt = (
            f"👤 <b>Runtime Profile Audit</b>\n\n"
            f"🎫 <b>Owned Access Tier:</b> <code>{cfg['name']} ({cfg['code']})</code>\n\n"
            f"📊 <b>Active Tier Privileges:</b>\n"
            f"• Personal Queue Duration: <code>{queue_text}</code>\n"
            f"• Daily Image/Link Limit: <code>{limit_text}</code>\n"
            f"• Deletion Access: <code>{cfg['delete'].title()} posts ({cfg.get('delete_cooldown', 60)}s cooldown)</code>"
        )
        if tier == 'p':
            txt += "\n• Main Channel Ads: <code>Allowed (Verified Partner)</code>"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("📊 View Tier Matrix", callback_data='menu_matrix')],
            [InlineKeyboardButton("◀️ Back", callback_data='menu_back')]
        ])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_insights':
        if not is_owner_or_mod(user_id):
            tier = get_user_tier(user_id)
            cfg = TIER_CONFIG[tier]
            usage = get_daily_usage(user_id)
            rem_text = "Unlimited" if cfg['limit'] < 0 else f"{max(0, cfg['limit'] - usage)} / {cfg['limit']}"
            sub_end = "Lifetime (Free)"
            if tier != 'b':
                try:
                    with open("active_subscriptions.txt", "r", encoding="utf-8") as f:
                        for line in f:
                            parts = line.strip().split(',')
                            if len(parts) >= 3 and int(parts[0]) == user_id and float(parts[2]) > time.time():
                                sub_end = datetime.datetime.fromtimestamp(float(parts[2]), TIMEZONE).strftime('%Y-%m-%d %I:%M %p')
                except: pass

            queue_str = "Instant" if cfg['queue'] == 0 else f"{cfg['queue']} seconds"

            txt = (
                f"👤 <b>Your Status Insights</b>\n\n"
                f"🎫 <b>Tier:</b> {cfg['name']} ({cfg['code']})\n"
                f"⏳ <b>Your Queue Time:</b> {queue_str}\n"
                f"🖼️ <b>Daily Image/Link Remaining:</b> {rem_text}\n"
                f"📅 <b>Subscription Ends:</b> {sub_end}\n"
            )
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_back')]])
            await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)
            return

        pq = load_persistent_queue()
        tier_counts = {}
        for j in pq:
            t = j.get('tier', 'b')
            tier_counts[t] = tier_counts.get(t, 0) + 1

        tier_times = load_tier_times()
        now_tz = datetime.datetime.now(TIMEZONE)

        lines = ["📈 <b>Queue Insights (Current Wait Times)</b>\n"]
        lines.append("<b>-- CONFESSIONS --</b>")
        for tier_code, cfg in TIER_CONFIG.items():
            if tier_code == 'c': continue
            count = tier_counts.get(tier_code, 0)
            if cfg['queue'] == 0:
                lines.append(f"• <b>{cfg['name']}:</b> Instant ({count} queuing)")
            else:
                last_scheduled = tier_times.get(tier_code, now_tz)
                wait_sec = max(0, (last_scheduled - now_tz).total_seconds())
                tier_wait = wait_sec + cfg['queue']
                lines.append(f"• <b>{cfg['name']}:</b> {format_duration(tier_wait)} ({count} queuing)")

        lines.append("\n<i>*Wait times reflect the current active traffic load for each individual tier.</i>")

        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_back')]])
        await query.edit_message_text(text="\n".join(lines), parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_stats':
        if not is_owner(user_id): return
        uptime_str = str(datetime.datetime.now() - BOT_START_TIME).split('.')[0]
        msg = (
            f"📊 <b>Bot Statistics</b>\n\n"
            f"👥 <b>Total Users:</b> <code>{len(load_known_users())}</code>\n"
            f"✅ <b>Agreed Users (Main):</b> <code>{len(load_agreed_users())}</code>\n"
            f"🚫 <b>Banned Users:</b> <code>{len(load_banned_users())}</code>\n"
            f"👁️ <b>Watched Users:</b> <code>{len(load_watched_users())}</code>\n"
            f"🛡️ <b>Admins:</b> <code>{len(load_admins())}</code>\n"
            f"👮‍♂️ <b>Moderators:</b> <code>{len(load_moderators())}</code>\n"
            f"⏳ <b>Uptime:</b> <code>{uptime_str}</code>\n\n"
            f"<b>Feature Status:</b>\n"
            f"🔗 Links: {'✅ Enabled' if LINKS_ENABLED else '❌ Disabled'}\n"
            f"📸 Photos: {'✅ Enabled' if PHOTOS_ENABLED else '❌ Disabled'}\n"
            f"🌙 Active Mode: {'✅ Yes' if is_bot_active() else '❌ No (Sleep/Queue Mode)'}"
        )
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_back')]])
        await query.edit_message_text(text=msg, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_tnc_stats':
        if not is_owner(user_id): return
        total_users = len(load_known_users())
        agreed_users = len(load_agreed_users())
        pending_users = total_users - agreed_users
        msg = (
            f"📜 <b>Terms & Conditions Stats</b>\n\n"
            f"👥 <b>Total Users:</b> <code>{total_users}</code>\n"
            f"✅ <b>Agreed (Main):</b> <code>{agreed_users}</code>\n"
            f"⏳ <b>Pending Agreement:</b> <code>{pending_users}</code>\n\n"
            f"<i>Note: Users in the 'Pending' list cannot send confessions or use the bot until they click 'I Agree' to the new rules.</i>"
        )
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_back')]])
        await query.edit_message_text(text=msg, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_toggle_links':
        if not is_owner(user_id): return
        LINKS_ENABLED = not LINKS_ENABLED
        status = 'ENABLED' if LINKS_ENABLED else 'DISABLED'
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_back')]])
        await query.edit_message_text(text=f"🔗 Link restriction is now {'OFF' if LINKS_ENABLED else 'ON'}.", reply_markup=markup)
        await context.bot.send_message(chat_id=CHANNEL_ID, text=f"📢 Notice: Link sharing has been {status} by the administrator.")

    elif query.data == 'menu_toggle_photos':
        if not is_owner(user_id): return
        PHOTOS_ENABLED = not PHOTOS_ENABLED
        status = 'ENABLED' if PHOTOS_ENABLED else 'DISABLED'
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_back')]])
        await query.edit_message_text(text=f"📸 Photo posts are now {'ENABLED' if PHOTOS_ENABLED else 'DISABLED'}.", reply_markup=markup)
        await context.bot.send_message(chat_id=CHANNEL_ID, text=f"📢 Notice: Photo confessions have been {status} by the administrator.")

    elif query.data == 'menu_autoreply':
        if not is_owner(user_id): return
        status = "✅ Enabled" if AUTO_REPLY_ENABLED else "❌ Disabled"
        txt = f"🤖 <b>Auto-Reply Management</b>\n\n<b>Current Status:</b> {status}\n\n<b>Current Auto-Reply Message:</b>\n<code>{html.escape(AUTO_REPLY_TEXT)}</code>\n\nChoose an action below:"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("✏️ Edit Message", callback_data='trig_setautoreply'), InlineKeyboardButton("🔄 Toggle Status", callback_data='toggle_autoreply_btn')],
            [InlineKeyboardButton("◀️ Back", callback_data='menu_back')]
        ])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'toggle_autoreply_btn':
        if not is_owner(user_id): return
        AUTO_REPLY_ENABLED = not AUTO_REPLY_ENABLED
        save_autoreply_settings()
        status = "✅ Enabled" if AUTO_REPLY_ENABLED else "❌ Disabled"
        txt = f"🤖 <b>Auto-Reply Management</b>\n\n<b>Current Status:</b> {status}\n\n<b>Current Auto-Reply Message:</b>\n<code>{html.escape(AUTO_REPLY_TEXT)}</code>\n\nChoose an action below:"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("✏️ Edit Message", callback_data='trig_setautoreply'), InlineKeyboardButton("🔄 Toggle Status", callback_data='toggle_autoreply_btn')],
            [InlineKeyboardButton("◀️ Back", callback_data='menu_back')]
        ])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_active_time':
        if not is_owner(user_id): return
        txt = (
            f"⏰ <b>Active Time Panel</b>\n\n<b>Current Start Time:</b> {format_time(START_HOUR)}\n<b>Current End (Sleep) Time:</b> {format_time(END_HOUR)}\n\n"
            f"<b>How to change it:</b>\nType <code>/settime &lt;start_hour&gt; &lt;end_hour&gt;</code> using the 24-hour clock.\n\n<i>Example for 9 PM to 6 PM:</i>\n<code>/settime 21 18</code>"
        )
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_back')]])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_manage_admins':
        if not is_owner(user_id): return
        txt = "👑 <b>Admin Management</b>\nChoose an action below:"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Add Admin", callback_data='trig_addadmin'), InlineKeyboardButton("➖ Remove Admin", callback_data='trig_rmadmin')],
            [InlineKeyboardButton("◀️ Back", callback_data='menu_back')]
        ])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_manage_mods':
        if not is_owner(user_id): return
        txt = "👮‍♂️ <b>Moderator Management</b>\nChoose an action below:"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Add Mod", callback_data='trig_addmod'), InlineKeyboardButton("➖ Remove Mod", callback_data='trig_rmmod')],
            [InlineKeyboardButton("◀️ Back", callback_data='menu_back')]
        ])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_manage_watch':
        if not is_owner(user_id): return
        txt = "👁️ <b>Silent Watchlist Management (Dev Only)</b>\nWatched users are never notified. You will receive an alert whenever a watched user's post is published."
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("👁️ View Watched", callback_data='menu_view_watch')],
            [InlineKeyboardButton("➕ Watch User", callback_data='trig_watch'), InlineKeyboardButton("➖ Unwatch User", callback_data='trig_unwatch')],
            [InlineKeyboardButton("◀️ Back", callback_data='menu_back')]
        ])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_view_watch':
        if not is_owner(user_id): return
        watched = sorted(load_watched_users())
        body = "\n".join(f"• <code>{uid}</code>" for uid in watched) if watched else "None."
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data='menu_manage_watch')]])
        await query.edit_message_text(text=f"👁️ <b>Watched Users:</b>\n{body}", parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_manage_bans':
        if not is_owner_or_admin(user_id): return
        txt = "🚫 <b>Ban Management (Admin Only)</b>\nChoose an action below:"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔨 Ban User", callback_data='trig_ban'), InlineKeyboardButton("✅ Unban User", callback_data='trig_unban')],
            [InlineKeyboardButton("◀️ Back", callback_data='menu_back')]
        ])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_manage_timeouts':
        if not is_owner_or_mod(user_id): return
        txt = "⏳ <b>Timeout Management</b>\nChoose an action below:"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("⏱️ Timeout User", callback_data='trig_timeout'), InlineKeyboardButton("✅ Remove Timeout", callback_data='trig_rmtimeout')],
            [InlineKeyboardButton("◀️ Back", callback_data='menu_back')]
        ])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_manage_words':
        if not is_owner_or_admin(user_id): return
        txt = "🤬 <b>Banned Words Management (Admin Only)</b>\nChoose an action below:"
        buttons = [[InlineKeyboardButton("👁️ View Words", callback_data='menu_view_words')]]
        buttons.append([InlineKeyboardButton("➕ Add Word", callback_data='trig_addword'), InlineKeyboardButton("➖ Remove Word", callback_data='trig_rmword')])
        buttons.append([InlineKeyboardButton("◀️ Back", callback_data='menu_back')])
        markup = InlineKeyboardMarkup(buttons)
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data == 'menu_view_words':
        current_words = load_banned_words()
        msg = ", ".join(sorted(current_words)) if current_words else "None."
        txt = f"🤬 <b>Current Banned Words:</b>\n<code>{html.escape(msg)}</code>"
        back_btn = 'menu_manage_words' if is_owner_or_admin(user_id) else 'menu_back'
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data=back_btn)]])
        await query.edit_message_text(text=txt, parse_mode='HTML', reply_markup=markup)

    elif query.data.startswith('trig_'):
        owner_only_actions = ['trig_addmod', 'trig_rmmod', 'trig_settime', 'trig_setautoreply', 'trig_gift', 'trig_revoke', 'trig_addadmin', 'trig_rmadmin', 'trig_watch', 'trig_unwatch']
        admin_only_actions = ['trig_ban', 'trig_unban', 'trig_addword', 'trig_rmword', 'trig_forcepost']

        if query.data in owner_only_actions and not is_owner(user_id):
            await query.edit_message_text("❌ Only the Owner/Developer can perform this action.")
            return
        if query.data in admin_only_actions and not is_owner_or_admin(user_id):
            await query.edit_message_text("❌ Only Admins or the Developer can perform this action.")
            return

        action_states[user_id] = query.data
        prompts = {
            'trig_ban': "🔨 <b>Ban User</b>\nPlease send the target User ID and Reason.\n<i>Example:</i> <code>123456789 Spamming</code>",
            'trig_unban': "✅ <b>Unban User</b>\nPlease send the target User ID to unban.\n<i>Example:</i> <code>123456789</code>",
            'trig_timeout': "⏱️ <b>Timeout User</b>\nPlease send the User ID, Minutes, and Reason.\n<i>Example:</i> <code>123456789 60 Flooding chat</code>",
            'trig_rmtimeout': "✅ <b>Remove Timeout</b>\nPlease send the target User ID to remove timeout.\n<i>Example:</i> <code>123456789</code>",
            'trig_addmod': "➕ <b>Add Moderator</b>\nPlease send the User ID to promote.\n<i>Example:</i> <code>123456789</code>",
            'trig_rmmod': "➖ <b>Remove Moderator</b>\nPlease send the User ID to demote.\n<i>Example:</i> <code>123456789</code>",
            'trig_addadmin': "➕ <b>Add Admin</b>\nPlease send the User ID to promote.\n<i>Example:</i> <code>123456789</code>",
            'trig_rmadmin': "➖ <b>Remove Admin</b>\nPlease send the User ID to demote.\n<i>Example:</i> <code>123456789</code>",
            'trig_watch': "👁️ <b>Watch User</b>\nPlease send the User ID to silently watch.\n<i>Example:</i> <code>123456789</code>",
            'trig_unwatch': "➖ <b>Unwatch User</b>\nPlease send the User ID to remove from watchlist.\n<i>Example:</i> <code>123456789</code>",
            'trig_addword': "➕ <b>Add Banned Word</b>\nPlease send the word you want to ban.\n<i>Example:</i> <code>badword</code>",
            'trig_rmword': "➖ <b>Remove Banned Word</b>\nPlease send the word you want to unban.\n<i>Example:</i> <code>badword</code>",
            'trig_settime': "✏️ <b>Set Active Time</b>\nPlease send the Start and End hours (24h format).\n<i>Example for 9PM to 6PM:</i> <code>21 18</code>",
            'trig_setautoreply': "✏ <b>Set Auto-Reply</b>\nPlease send the new auto-reply message you want the bot to say.",
            'trig_gift': "🎁 <b>Grant Subscription / Partner</b>\nPlease send the target User ID, Tier Code (<code>b+</code>, <code>a</code>, <code>s</code>, <code>c+</code>, <code>c</code>, or <code>p</code> for Partner), and Days.\n<i>Example:</i> <code>123456789 p 30</code>",
            'trig_revoke': "❌ <b>Revoke Subscription</b>\nPlease send the User ID and Reason.\n<i>Example:</i> <code>123456789 Rule violation</code>",
            'trig_forcepost': "🚀 <b>Force Post Pending Items</b>\nHow many items would you like to bypass the queue and post instantly?\n<i>Example:</i> <code>5</code>"
        }
        cancel_markup = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data='menu_back')]])
        await query.edit_message_text(text=prompts.get(query.data, "Please provide input.") + "\n\nType /cancel to abort.", parse_mode='HTML', reply_markup=cancel_markup)

async def handle_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user: return
    upsert_user_directory(update.message.from_user)
    user_id = update.message.from_user.id
    if user_id not in load_agreed_users() and not is_owner(user_id):
        await update.message.reply_text(TNC_TEXT, reply_markup=get_tnc_keyboard())
        return

    text_stripped = update.message.text.strip()

    if is_owner_or_mod(user_id):
        test_text = text_stripped
        if test_text.startswith('/'): test_text = test_text[1:]
        parts = test_text.split()
        first_word = parts[0].lower() if parts else ""

        admin_commands = {
            'timeout': timeout_user, 'untimeout': remove_timeout, 'ban': ban_user, 'unban': unban_user,
            'addmod': add_mod, 'removemod': remove_mod, 'addadmin': add_admin, 'removeadmin': remove_admin,
            'watch': watch_user, 'unwatch': unwatch_user, 'watchlist': list_watched_users,
            'addban': add_banned_word, 'removeban': remove_banned_word,
            'settime': set_time, 'gift': gift_subscription, 'revoke': revoke_subscription,
            'clearqueue': clear_queue, 'clearallqueue': clear_all_queue, 'broadcast': broadcast, 'msg': msg_user,
            'forcepost': force_post
        }
        if first_word in admin_commands:
            context.args = parts[1:]
            if user_id in action_states: del action_states[user_id]
            await admin_commands[first_word](update, context)
            return

    if user_id in action_states:
        state = action_states[user_id]
        context.args = text_stripped.split()
        success = False
        if state == 'trig_ban': success = await ban_user(update, context)
        elif state == 'trig_unban': success = await unban_user(update, context)
        elif state == 'trig_timeout': success = await timeout_user(update, context)
        elif state == 'trig_rmtimeout': success = await remove_timeout(update, context)
        elif state == 'trig_addmod': success = await add_mod(update, context)
        elif state == 'trig_rmmod': success = await remove_mod(update, context)
        elif state == 'trig_addadmin': success = await add_admin(update, context)
        elif state == 'trig_rmadmin': success = await remove_admin(update, context)
        elif state == 'trig_watch': success = await watch_user(update, context)
        elif state == 'trig_unwatch': success = await unwatch_user(update, context)
        elif state == 'trig_addword': success = await add_banned_word(update, context)
        elif state == 'trig_rmword': success = await remove_banned_word(update, context)
        elif state == 'trig_settime': success = await set_time(update, context)
        elif state == 'trig_gift': success = await gift_subscription(update, context)
        elif state == 'trig_revoke': success = await revoke_subscription(update, context)
        elif state == 'trig_setautoreply':
            global AUTO_REPLY_TEXT
            AUTO_REPLY_TEXT = update.message.text
            save_autoreply_settings()
            await update.message.reply_text("✅ Auto-reply message updated successfully!")
            success = True
        elif state == 'trig_forcepost':
            success = await force_post(update, context)

        if success: del action_states[user_id]
        return

    if text_stripped.lower() == 'delete':
        is_privileged = is_owner_or_mod(user_id)
        if not is_privileged:
            expiry_time = time.time() + 60
            timeouts = load_timeouts()
            timeouts[user_id] = {'expiry': expiry_time, 'reason': "Invalid deletion attempt."}
            save_timeouts_to_disk(timeouts)
            pq = load_persistent_queue()
            pq = [j for j in pq if j['user_id'] != user_id]
            pq = recalculate_queues(pq)
            save_persistent_queue(pq)

            await update.message.reply_text(f"⚠️ <b>Timeout Applied (1 Minute)</b>\n\nYou typed 'delete'. To delete a confession, you must forward the actual message from the channel here.\n\n{GUIDE_TEXT}", parse_mode='HTML')
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"📢 <b>Timeout Notice</b>\nYou have been timed out for 1 minute.\n"
                        f"<b>Reason:</b> Invalid deletion attempt.\n\n"
                        f"💡 <i>Tip: You can instantly lift this timeout by purchasing a 'Clear Timeout' pass for 200 Stars in our store: {SUB_BOT_URL}</i>\n"
                        f"🎫 <i>Need help or want to appeal? Tap the button below or send /ticket.</i>"
                    ),
                    parse_mode='HTML',
                    reply_markup=get_ticket_keyboard()
                )
            except: pass
            await log_admin_action(context, "Timeout (Auto)", "System", user_id, "Invalid deletion attempt ('delete')", "1 minute")
            return
        else:
            await update.message.reply_text("To delete a post, you need to forward the message from the channel. Just typing 'delete' does not work.")
            return

    is_partner = (get_user_tier(user_id) == 'p')
    extra_note = ""
    if not is_partner:
        reminders = load_ad_reminders()
        uid_str = str(user_id)
        rem_count = reminders.get(uid_str, 0)
        if rem_count < 2:
            extra_note = "\n\n⚠️ <i>Reminder: If you want to post an Advertisement, DO NOT post it here. Use our dedicated marketplace bot: <b>@MarketTapahBot</b></i>"
            reminders[uid_str] = rem_count + 1
            save_ad_reminders(reminders)

    pending_submissions[user_id] = {'type': 'text', 'text': text_stripped, 'photo': None}
    btn_text = "🤝 Submit to Main Channel (Partner)" if is_partner else "🗣️ Submit as Confession"
    keyboard = [[InlineKeyboardButton(btn_text, callback_data="submit_confession")], [InlineKeyboardButton("❌ Cancel", callback_data="submit_cancel")]]
    await update.message.reply_text(f"Where would you like to post this?{extra_note}", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')

async def handle_photo_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.from_user: return
    upsert_user_directory(update.message.from_user)
    user_id = update.message.from_user.id
    if user_id not in load_agreed_users() and not is_owner(user_id):
        await update.message.reply_text(TNC_TEXT, reply_markup=get_tnc_keyboard())
        return
    if user_id in action_states:
        await update.message.reply_text("❌ Action cancelled. I was expecting text for the command.")
        del action_states[user_id]
        return

    is_partner = (get_user_tier(user_id) == 'p')
    extra_note = ""
    if not is_partner:
        reminders = load_ad_reminders()
        uid_str = str(user_id)
        rem_count = reminders.get(uid_str, 0)
        if rem_count < 2:
            extra_note = "\n\n⚠️ <i>Reminder: If you want to post an Advertisement, DO NOT post it here. Use our dedicated marketplace bot: <b>@MarketTapahBot</b></i>"
            reminders[uid_str] = rem_count + 1
            save_ad_reminders(reminders)

    text_stripped = update.message.caption.strip() if update.message.caption else ""
    pending_submissions[user_id] = {'type': 'photo', 'text': text_stripped, 'photo': update.message.photo[-1].file_id}
    btn_text = "🤝 Submit to Main Channel (Partner)" if is_partner else "🗣️ Submit as Confession"
    keyboard = [[InlineKeyboardButton(btn_text, callback_data="submit_confession")], [InlineKeyboardButton("❌ Cancel", callback_data="submit_cancel")]]
    await update.message.reply_text(f"Where would you like to post this photo?{extra_note}", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')

async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if isinstance(context.error, NetworkError): return
    print(f"Update {update} caused error {context.error}")

async def post_init(application: Application):
    now_str = datetime.datetime.now(TIMEZONE).strftime('%Y-%m-%d %H:%M:%S')
    try: await application.bot.send_message(chat_id=OWNER_ID, text=f"✅ Main Confession Bot is up! Started at {now_str}")
    except: pass

def main():
    init_shared_db()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    application = ApplicationBuilder().token(TOKEN).post_init(post_init).read_timeout(30).connect_timeout(30).build()

    application.job_queue.run_repeating(persistent_queue_worker, interval=5, first=5)
    application.add_error_handler(error_handler)

    for cmd, func in [("start", start), ("ticket", ticket_command), ("cancel", cancel), ("settime", set_time), ("broadcast", broadcast), ("ban", ban_user), ("unban", unban_user), ("addmod", add_mod), ("removemod", remove_mod), ("watch", watch_user), ("unwatch", unwatch_user), ("watchlist", list_watched_users), ("timeout", timeout_user), ("untimeout", remove_timeout), ("addban", add_banned_word), ("removeban", remove_banned_word), ("revoke", revoke_subscription), ("gift", gift_subscription), ("clearqueue", clear_queue), ("clearallqueue", clear_all_queue), ("forcepost", force_post), ("msg", msg_user), ("addadmin", add_admin), ("removeadmin", remove_admin)]:
        application.add_handler(CommandHandler(cmd, func))

    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler('help', help_command)],
        states={AWAITING_HELP_MESSAGE: [MessageHandler(filters.ALL & ~filters.COMMAND, forward_help)]},
        fallbacks=[CommandHandler('cancel', cancel)]
    ))

    application.add_handler(CallbackQueryHandler(menu_button_handler, pattern='^(menu_|trig_|toggle_|tc_|submit_|req_mod|app_mod_|rej_mod_)'))
    application.add_handler(MessageHandler(filters.FORWARDED, handle_delete))
    application.add_handler(MessageHandler((filters.ChatType.SUPERGROUP | filters.ChatType.GROUPS) & ~filters.COMMAND, group_auto_reply))
    application.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.PHOTO, handle_photo_input))
    application.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, handle_text_input))

    print("--- Main Confession Bot is Online ---")
    application.run_polling()

if __name__ == '__main__':
    main()
