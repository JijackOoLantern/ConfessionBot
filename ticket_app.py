import os
import sys
import re
import hmac
import hashlib
import gzip
import json
import time
import uuid
import sqlite3
import datetime
import threading
import urllib.parse
import html
from functools import wraps
from typing import Optional, Dict, Any, Set, List, Union, Tuple

import httpx
import pytz
from flask import Flask, request, jsonify, send_from_directory, abort, Response
from waitress import serve

# Ensure logs appear immediately in journalctl
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

# Lock working directory to /root/ConfessionBot so shared .env and data files are found
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(SCRIPT_DIR)

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=os.path.join(SCRIPT_DIR, '.env'))
except ImportError:
    pass

BOT_TOKEN = (os.environ.get('BOT_TOKEN') or '').strip()
MARKET_BOT_TOKEN = (os.environ.get('MARKET_BOT_TOKEN') or '').strip()
OWNER_ID_STR = (os.environ.get('OWNER_ID') or '').strip()
TICKET_APP_URL = (os.environ.get('TICKET_APP_URL') or '').strip().rstrip('/')
TICKET_APP_PORT = int(os.environ.get('TICKET_APP_PORT', '5050'))
SUB_BOT_URL = (os.environ.get('SUB_BOT_URL') or 'https://t.me/').strip()
CHANNEL_ID = (os.environ.get('CHANNEL_ID') or '').strip()
AD_CHANNEL_ID = (os.environ.get('AD_CHANNEL_ID') or '').strip()
LOG_CHANNEL_ID = (os.environ.get('LOG_CHANNEL_ID') or '').strip()
MOD_LOG_CHANNEL_ID = (os.environ.get('MOD_LOG_CHANNEL_ID') or '').strip()

OLLAMA_BASE_URL = (os.environ.get('OLLAMA_BASE_URL') or 'http://127.0.0.1:11434').strip().rstrip('/')
OLLAMA_MODEL = (os.environ.get('OLLAMA_MODEL') or 'gemma3:4b').strip()

if not BOT_TOKEN or not OWNER_ID_STR:
    print("CRITICAL ERROR: BOT_TOKEN and OWNER_ID must be set in .env", flush=True)
    sys.exit(1)

VALID_BOT_TOKENS = [t for t in (BOT_TOKEN, MARKET_BOT_TOKEN) if t]
OWNER_ID = int(OWNER_ID_STR)
TIMEZONE = pytz.timezone('Asia/Kuala_Lumpur')

DB_PATH = os.path.join(SCRIPT_DIR, 'tickets.db')
UPLOAD_DIR = os.path.join(SCRIPT_DIR, 'ticket_uploads')
WEB_DIR = os.path.join(SCRIPT_DIR, 'ticket_web')

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(WEB_DIR, exist_ok=True)

ALLOWED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.mp4', '.mov', '.pdf'}
IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
VIDEO_EXTENSIONS = {'.mp4', '.mov'}
MAX_FILE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_OPEN_TICKETS_PER_USER = 2
NOTIFY_COOLDOWN_SECONDS = 15
AUTO_CLOSE_HOURS = 48
UNANSWERED_REMINDER_HOURS = 4
AI_MAX_EXAMPLES_PER_CLASS = 5

# Background Telegram identity resolver state
TG_LOOKUP_FAIL_CACHE: Dict[int, float] = {}
TG_LOOKUP_RETRY_SECONDS = 1800
IDENTITY_QUEUE: Set[int] = set()
IDENTITY_LOCK = threading.Lock()
IDENTITY_EVENT = threading.Event()

# File modification-time cache for fast zero-overhead disk reads
FILE_CACHE: Dict[str, Tuple[float, Any]] = {}
FILE_CACHE_LOCK = threading.Lock()

# Telegram getFile path cache (file_id -> (file_path, cached_ts))
TG_FILE_PATH_CACHE: Dict[str, Tuple[str, float]] = {}
TG_FILE_PATH_TTL = 2700  # 45 minutes

# Shared pooled HTTP clients
TG_HTTP_CLIENT = httpx.Client(
    timeout=10.0,
    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10)
)
OLLAMA_HTTP_CLIENT = httpx.Client(
    timeout=45.0,
    limits=httpx.Limits(max_connections=4, max_keepalive_connections=2)
)

# Local AI concurrency & priority controls (1 request at a time on 4-core CPU)
AI_LOCK = threading.Lock()
AI_HIGH_PRIORITY_WAITING = 0
AI_PRIORITY_LOCK = threading.Lock()

# Compiled Malaysian student ad-clue regex patterns (Step 1 fast pre-filter)
AD_CLUE_PATTERNS = [
    re.compile(r'\brm\s*\d+', re.IGNORECASE),
    re.compile(r'\b\d+\s*(ringgit|sen)\b', re.IGNORECASE),
    re.compile(r'\b(harga|price|promo|promosi|murah|diskaun|discount|free\s*delivery|cod|pickup|pick\s*up)\b', re.IGNORECASE),
    re.compile(r'\b(jual|menjual|sewa|menyewa|preloved|pre-loved|open\s*order|open\s*slot|slot|servis|service)\b', re.IGNORECASE),
    re.compile(r'\b(print|printing|runner|tutor|topup|top\s*up|swap|for\s*sale|wts|wtb|ready\s*stock|preorder|pre-order|tempah|booking)\b', re.IGNORECASE),
    re.compile(r'\b(ws|whatsapp|whatapps|wasap|pm|dm|contact|hubungi|order|beli)\b', re.IGNORECASE),
    re.compile(r'(https?://|www\.|t\.me/|wa\.me/|shopee\.com|tiktok\.com|instagram\.com)', re.IGNORECASE),
    re.compile(r'@[a-zA-Z0-9_]{4,}'),
    re.compile(r'(\+?6?01\d[\d\s\-]{7,10})')
]

MSG_ID_PATTERN = re.compile(r'Msg #(\d+)')

CATEGORIES = [
    "Report a Post",
    "Timeout / Ban Appeal",
    "Subscription Issue",
    "Bug / Improvement",
    "Other"
]

TIER_META = {
    'b':  {'name': 'Biasa',      'code': 'B',  'queue': 120},
    'b+': {'name': 'Bos',        'code': 'B+', 'queue': 30},
    'a':  {'name': 'Along',      'code': 'A',  'queue': 15},
    's':  {'name': 'Sultan',     'code': 'S',  'queue': 0},
    'c+': {'name': 'Club',       'code': 'C+', 'queue': 0},
    'c':  {'name': 'Cepat Kaya', 'code': 'C',  'queue': 120},
    'p':  {'name': 'Partner',    'code': 'P',  'queue': 0}
}

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = MAX_FILE_BYTES


# ==========================================
# RESPONSE GZIP COMPRESSION (SPEEDS UP MINI APP OVER TUNNEL)
# ==========================================

@app.after_request
def compress_response(response: Response) -> Response:
    try:
        if (
            response.status_code < 200
            or response.status_code >= 300
            or response.direct_passthrough
            or 'Content-Encoding' in response.headers
            or 'gzip' not in request.headers.get('Accept-Encoding', '').lower()
        ):
            return response

        ctype = response.headers.get('Content-Type', '')
        if not ('application/json' in ctype or 'text/html' in ctype or 'text/plain' in ctype):
            return response

        raw = response.get_data()
        if len(raw) < 1024:
            return response

        compressed = gzip.compress(raw, compresslevel=5)
        response.set_data(compressed)
        response.headers['Content-Encoding'] = 'gzip'
        response.headers['Content-Length'] = str(len(compressed))
        vary = response.headers.get('Vary', '')
        if 'Accept-Encoding' not in vary:
            response.headers['Vary'] = f"{vary}, Accept-Encoding".strip(', ')
    except Exception:
        pass
    return response


# ==========================================
# GENERAL HELPERS
# ==========================================

def format_duration(seconds: Union[int, float]) -> str:
    seconds = int(seconds)
    if seconds <= 0:
        return "0 seconds"
    if seconds < 60:
        return f"{seconds} second" + ("s" if seconds != 1 else "")
    days = seconds // 86400
    hours = (seconds % 86400) // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    parts = []
    if days > 0:
        parts.append(f"{days} day" + ("s" if days != 1 else ""))
    if hours > 0:
        parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
    if minutes > 0 and days == 0:
        parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
    if secs > 0 and days == 0 and hours == 0:
        parts.append(f"{secs} second" + ("s" if secs != 1 else ""))
    return " ".join(parts)


def get_active_hours() -> tuple:
    start_h, end_h = 21, 18
    path = os.path.join(SCRIPT_DIR, 'active_time.txt')
    try:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                parts = f.read().strip().split(',')
                if len(parts) >= 2:
                    start_h = int(parts[0])
                    end_h = int(parts[1])
    except Exception:
        pass
    return start_h, end_h


def is_bot_active() -> bool:
    start_h, end_h = get_active_hours()
    now = datetime.datetime.now(TIMEZONE)
    if start_h <= end_h:
        return start_h <= now.hour < end_h
    return now.hour >= start_h or now.hour < end_h


def get_seconds_until_active() -> float:
    start_h, _ = get_active_hours()
    now = datetime.datetime.now(TIMEZONE)
    target = now.replace(hour=start_h, minute=0, second=0, microsecond=0)
    if now.hour >= start_h:
        target += datetime.timedelta(days=1)
    return max(0.0, (target - now).total_seconds())


# ==========================================
# DATABASE SETUP & HELPERS
# ==========================================

def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    conn.execute("PRAGMA cache_size = -16000;")
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS staff_profiles (
                user_id INTEGER PRIMARY KEY,
                display_name TEXT NOT NULL,
                is_available INTEGER NOT NULL DEFAULT 1,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                user_name TEXT NOT NULL,
                username TEXT,
                category TEXT NOT NULL,
                subject TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                assigned_to INTEGER,
                assigned_role TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                closed_at REAL,
                closed_by INTEGER
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                sender_role TEXT NOT NULL,
                sender_label TEXT NOT NULL,
                body TEXT,
                media_path TEXT,
                media_type TEXT,
                media_name TEXT,
                is_internal INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                FOREIGN KEY (ticket_id) REFERENCES tickets(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS notification_log (
                ticket_id INTEGER NOT NULL,
                recipient_id INTEGER NOT NULL,
                last_sent_ts REAL NOT NULL,
                PRIMARY KEY (ticket_id, recipient_id)
            );

            CREATE TABLE IF NOT EXISTS ticket_sla_reminders (
                ticket_id INTEGER PRIMARY KEY,
                last_reminded_msg_id INTEGER NOT NULL,
                reminded_at REAL NOT NULL
            );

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
                actioned_at REAL,
                ai_verdict TEXT,
                ai_confidence INTEGER,
                ai_reason TEXT,
                ai_checked_at REAL,
                ai_exclude_example INTEGER NOT NULL DEFAULT 0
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

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
        """)

        # Migrate existing post_logs table if AI columns are missing
        existing_cols = {
            row['name'] for row in conn.execute("PRAGMA table_info(post_logs)").fetchall()
        }
        ai_migrations = [
            ('ai_verdict', 'TEXT'),
            ('ai_confidence', 'INTEGER'),
            ('ai_reason', 'TEXT'),
            ('ai_checked_at', 'REAL'),
            ('ai_exclude_example', 'INTEGER NOT NULL DEFAULT 0')
        ]
        for col_name, col_type in ai_migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE post_logs ADD COLUMN {col_name} {col_type};")

        # Performance indexes for fast dashboard queries
        conn.executescript("""
            CREATE INDEX IF NOT EXISTS idx_post_logs_ch_created ON post_logs(channel_type, created_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_post_logs_msg_id ON post_logs(message_id, user_id);
            CREATE INDEX IF NOT EXISTS idx_post_logs_ai ON post_logs(channel_type, ai_verdict, id DESC);
            CREATE INDEX IF NOT EXISTS idx_post_logs_ai_examples ON post_logs(channel_type, ai_exclude_example, ai_verdict, action_taken);
            CREATE INDEX IF NOT EXISTS idx_tickets_updated ON tickets(updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_tickets_assigned ON tickets(assigned_to, status);
            CREATE INDEX IF NOT EXISTS idx_messages_ticket_id ON messages(ticket_id, id);
            CREATE INDEX IF NOT EXISTS idx_staff_actions_created ON staff_actions(id DESC);
        """)

        # Default AI setting: enabled
        conn.execute(
            "INSERT OR IGNORE INTO app_settings (key, value, updated_at) VALUES ('ai_ad_scan_enabled', '1', ?)",
            (time.time(),)
        )
        conn.commit()


def get_app_setting(conn: sqlite3.Connection, key: str, default: str = '') -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return str(row['value']) if row else default


def set_app_setting(conn: sqlite3.Connection, key: str, value: str):
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, str(value), time.time())
    )
    conn.commit()


def is_ai_scan_enabled() -> bool:
    try:
        with get_db() as conn:
            return get_app_setting(conn, 'ai_ad_scan_enabled', '1') == '1'
    except Exception:
        return True


def upsert_user_directory_from_tg(tg_user: Dict[str, Any]):
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO user_directory (user_id, user_name, username, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET user_name = excluded.user_name, username = excluded.username, updated_at = excluded.updated_at",
                (int(tg_user['id']), tg_user['name'], tg_user.get('username') or '', time.time())
            )
            conn.commit()
    except Exception:
        pass


def get_directory_map(conn: sqlite3.Connection) -> Dict[int, Dict[str, str]]:
    result: Dict[int, Dict[str, str]] = {}
    for row in conn.execute("SELECT user_id, user_name, username FROM user_directory").fetchall():
        result[int(row['user_id'])] = {
            'user_name': row['user_name'] or '',
            'username': row['username'] or ''
        }
    return result


def queue_identity_lookups(uids: List[int]):
    """Queues missing user IDs for non-blocking background Telegram getChat lookup."""
    now = time.time()
    added = False
    with IDENTITY_LOCK:
        for uid in uids:
            try:
                u = int(uid)
            except (TypeError, ValueError):
                continue
            if u <= 0:
                continue
            last_fail = TG_LOOKUP_FAIL_CACHE.get(u)
            if last_fail and (now - last_fail) < TG_LOOKUP_RETRY_SECONDS:
                continue
            if u not in IDENTITY_QUEUE:
                IDENTITY_QUEUE.add(u)
                added = True
    if added:
        IDENTITY_EVENT.set()


def identity_resolver_worker():
    """Background thread that resolves Telegram Names & @usernames without slowing down page loads."""
    while True:
        IDENTITY_EVENT.wait(timeout=10.0)
        IDENTITY_EVENT.clear()

        while True:
            with IDENTITY_LOCK:
                if not IDENTITY_QUEUE:
                    break
                batch = list(IDENTITY_QUEUE)[:25]
                for u in batch:
                    IDENTITY_QUEUE.discard(u)

            try:
                with get_db() as conn:
                    dir_map = get_directory_map(conn)
                    to_fetch = [
                        u for u in batch
                        if not (dir_map.get(u, {}).get('user_name') or dir_map.get(u, {}).get('username'))
                    ]

                if not to_fetch:
                    continue

                for uid in to_fetch:
                    found = False
                    now = time.time()
                    for token in VALID_BOT_TOKENS:
                        try:
                            resp = TG_HTTP_CLIENT.get(
                                f"https://api.telegram.org/bot{token}/getChat",
                                params={'chat_id': uid},
                                timeout=4.0
                            )
                            data = resp.json()
                            if data.get('ok') and data.get('result'):
                                res = data['result']
                                first = str(res.get('first_name') or '').strip()
                                last = str(res.get('last_name') or '').strip()
                                full_name = f"{first} {last}".strip()
                                username = str(res.get('username') or '').strip()
                                if full_name or username:
                                    with get_db() as conn:
                                        conn.execute(
                                            "INSERT INTO user_directory (user_id, user_name, username, updated_at) VALUES (?, ?, ?, ?) "
                                            "ON CONFLICT(user_id) DO UPDATE SET user_name = excluded.user_name, username = excluded.username, updated_at = excluded.updated_at",
                                            (uid, full_name, username, now)
                                        )
                                        conn.execute(
                                            "UPDATE subscriptions SET "
                                            "user_name = CASE WHEN user_name IS NULL OR user_name = '' THEN ? ELSE user_name END, "
                                            "username = CASE WHEN username IS NULL OR username = '' THEN ? ELSE username END "
                                            "WHERE user_id = ?",
                                            (full_name, username, uid)
                                        )
                                        conn.commit()
                                    TG_LOOKUP_FAIL_CACHE.pop(uid, None)
                                    found = True
                                    break
                        except Exception:
                            continue

                    if not found:
                        TG_LOOKUP_FAIL_CACHE[uid] = now
                    time.sleep(0.05)
            except Exception as e:
                print(f"Identity resolver worker error: {e}", flush=True)


def preload_existing_identities():
    """Queues all existing staff, banned, timed-out, watched, and subscribed user IDs at startup."""
    uids: Set[int] = {OWNER_ID}
    uids.update(load_id_file('admins.txt'))
    uids.update(load_id_file('moderators.txt'))
    uids.update(load_id_file('watched_users.txt'))
    uids.update(load_banned_users().keys())
    uids.update(load_timeouts().keys())

    sub_txt_path = os.path.join(SCRIPT_DIR, 'active_subscriptions.txt')
    if os.path.exists(sub_txt_path):
        try:
            with open(sub_txt_path, 'r', encoding='utf-8') as f:
                for line in f:
                    parts = line.strip().split(',')
                    if parts and parts[0].strip().isdigit():
                        uids.add(int(parts[0].strip()))
        except Exception:
            pass

    try:
        with get_db() as conn:
            for row in conn.execute("SELECT user_id FROM subscriptions").fetchall():
                uids.add(int(row['user_id']))
    except Exception:
        pass

    queue_identity_lookups(list(uids))


def record_staff_action(
    actor: Dict[str, Any],
    action_category: str,
    action_type: str,
    target_id: Optional[int] = None,
    details: str = '',
    duration: Optional[str] = None,
    channel_type: Optional[str] = None,
    source: str = 'dashboard'
):
    try:
        actor_id = int(actor.get('id', 0))
        actor_name = str(actor.get('name') or '')
        actor_username = str(actor.get('username') or '')
        actor_role = str(actor.get('role') or get_user_role(actor_id))

        target_name = ''
        target_username = ''
        with get_db() as conn:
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
        print(f"Record staff action error: {e}", flush=True)


# ==========================================
# SHARED FILE READERS / WRITERS (WITH MTIME CACHE)
# ==========================================

def invalidate_file_cache(filename: str):
    with FILE_CACHE_LOCK:
        FILE_CACHE.pop(filename, None)


def load_id_file(filename: str) -> Set[int]:
    path = os.path.join(SCRIPT_DIR, filename)
    if not os.path.exists(path):
        return set()
    try:
        mtime = os.path.getmtime(path)
        with FILE_CACHE_LOCK:
            cached = FILE_CACHE.get(filename)
            if cached and cached[0] == mtime:
                return set(cached[1])

        ids: Set[int] = set()
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                s = line.strip()
                if s.isdigit():
                    ids.add(int(s))

        with FILE_CACHE_LOCK:
            FILE_CACHE[filename] = (mtime, set(ids))
        return ids
    except Exception as e:
        print(f"load_id_file({filename}) error: {e}", flush=True)
        return set()


def save_id_file(filename: str, id_set: Set[int]):
    path = os.path.join(SCRIPT_DIR, filename)
    with open(path, 'w', encoding='utf-8') as f:
        for uid in sorted(id_set):
            f.write(f"{uid}\n")
    invalidate_file_cache(filename)


def get_admins_only() -> Set[int]:
    return load_id_file('admins.txt') - {OWNER_ID}


def get_managers_set() -> Set[int]:
    admins = load_id_file('admins.txt')
    admins.add(OWNER_ID)
    return admins


def get_moderators_only() -> Set[int]:
    return load_id_file('moderators.txt') - get_managers_set()


def get_user_role(user_id: int) -> str:
    if user_id == OWNER_ID:
        return 'owner'
    if user_id in get_admins_only():
        return 'admin'
    if user_id in get_moderators_only():
        return 'moderator'
    return 'user'


def is_owner_role(role: str) -> bool:
    return role == 'owner'


def is_admin_or_owner_role(role: str) -> bool:
    return role in ('owner', 'admin')


def is_staff_role(role: str) -> bool:
    return role in ('owner', 'admin', 'moderator')


def load_timeouts() -> Dict[int, Dict[str, Union[float, str]]]:
    path = os.path.join(SCRIPT_DIR, 'timeouts.txt')
    now = time.time()
    if not os.path.exists(path):
        return {}
    try:
        mtime = os.path.getmtime(path)
        with FILE_CACHE_LOCK:
            cached = FILE_CACHE.get('timeouts.txt')
            if cached and cached[0] == mtime:
                return {
                    uid: dict(data)
                    for uid, data in cached[1].items()
                    if float(data['expiry']) > now
                }

        timeouts: Dict[int, Dict[str, Union[float, str]]] = {}
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                try:
                    raw = line.strip()
                    if not raw or ',' not in raw:
                        continue
                    parts = raw.split(',', 2)
                    uid_str = parts[0].strip()
                    if not uid_str.isdigit():
                        continue
                    uid = int(uid_str)
                    expiry = float(parts[1].strip())
                    reason = parts[2].strip() if len(parts) > 2 else "No reason provided."
                    if expiry > now:
                        timeouts[uid] = {'expiry': expiry, 'reason': reason or "No reason provided."}
                except Exception:
                    continue

        with FILE_CACHE_LOCK:
            FILE_CACHE['timeouts.txt'] = (mtime, {uid: dict(d) for uid, d in timeouts.items()})
        return timeouts
    except Exception as e:
        print(f"load_timeouts error: {e}", flush=True)
        return {}


def save_timeouts(timeouts_dict: Dict[int, Dict[str, Union[float, str]]]):
    path = os.path.join(SCRIPT_DIR, 'timeouts.txt')
    now = time.time()
    with open(path, 'w', encoding='utf-8') as f:
        for uid, data in timeouts_dict.items():
            if float(data['expiry']) > now:
                clean_reason = str(data['reason']).replace('\n', ' ').strip() or "No reason provided."
                f.write(f"{uid},{data['expiry']},{clean_reason}\n")
    invalidate_file_cache('timeouts.txt')


def load_banned_users() -> Dict[int, str]:
    path = os.path.join(SCRIPT_DIR, 'banned_users.txt')
    if not os.path.exists(path):
        return {}
    try:
        mtime = os.path.getmtime(path)
        with FILE_CACHE_LOCK:
            cached = FILE_CACHE.get('banned_users.txt')
            if cached and cached[0] == mtime:
                return dict(cached[1])

        banned: Dict[int, str] = {}
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                try:
                    raw = line.strip()
                    if not raw:
                        continue
                    if ',' in raw:
                        parts = raw.split(',', 1)
                        uid_str = parts[0].strip()
                        reason = parts[1].strip() if len(parts) > 1 else "No reason provided."
                    else:
                        uid_str = raw
                        reason = "No reason provided."
                    if uid_str.isdigit():
                        banned[int(uid_str)] = reason or "No reason provided."
                except Exception:
                    continue

        with FILE_CACHE_LOCK:
            FILE_CACHE['banned_users.txt'] = (mtime, dict(banned))
        return banned
    except Exception as e:
        print(f"load_banned_users error: {e}", flush=True)
        return {}


def save_banned_users(banned_dict: Dict[int, str]):
    path = os.path.join(SCRIPT_DIR, 'banned_users.txt')
    with open(path, 'w', encoding='utf-8') as f:
        for uid, reason in banned_dict.items():
            clean_reason = str(reason).replace('\n', ' ').strip() or "No reason provided."
            f.write(f"{uid},{clean_reason}\n")
    invalidate_file_cache('banned_users.txt')


def load_banned_words() -> Set[str]:
    path = os.path.join(SCRIPT_DIR, 'banned_words.txt')
    if not os.path.exists(path):
        return set()
    try:
        mtime = os.path.getmtime(path)
        with FILE_CACHE_LOCK:
            cached = FILE_CACHE.get('banned_words.txt')
            if cached and cached[0] == mtime:
                return set(cached[1])

        words: Set[str] = set()
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                w = line.strip().lower()
                if w:
                    words.add(w)

        with FILE_CACHE_LOCK:
            FILE_CACHE['banned_words.txt'] = (mtime, set(words))
        return words
    except Exception:
        return set()


def save_banned_words(words_set: Set[str]):
    path = os.path.join(SCRIPT_DIR, 'banned_words.txt')
    with open(path, 'w', encoding='utf-8') as f:
        for w in sorted(words_set):
            f.write(f"{w}\n")
    invalidate_file_cache('banned_words.txt')


def load_json_list_file(filename: str) -> list:
    path = os.path.join(SCRIPT_DIR, filename)
    if not os.path.exists(path):
        return []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def clear_user_pending_queues(target_uid: int) -> int:
    cleared = 0
    for q_file in ('persistent_queue_main.json', 'persistent_queue_market.json'):
        path = os.path.join(SCRIPT_DIR, q_file)
        if not os.path.exists(path):
            continue
        try:
            with open(path, 'r', encoding='utf-8') as f:
                pq = json.load(f)
            if not isinstance(pq, list):
                continue
            filtered = [j for j in pq if int(j.get('user_id', 0)) != target_uid]
            diff = len(pq) - len(filtered)
            if diff > 0:
                cleared += diff
                with open(path, 'w', encoding='utf-8') as f:
                    json.dump(filtered, f, ensure_ascii=False, indent=4)
        except Exception:
            pass
    return cleared


def recalculate_main_queue_times(remaining_jobs: list):
    """Recalculates scheduled_time on remaining Main Channel jobs and updates tier_times_main.json."""
    now_tz = datetime.datetime.now(TIMEZONE)
    now_ts = now_tz.timestamp()
    base_delay = get_seconds_until_active() if not is_bot_active() else 0.0
    start_ts = now_ts + base_delay
    new_tier_times: Dict[str, float] = {}

    for job in remaining_jobs:
        t = str(job.get('tier', 'b')).lower()
        q_dur = TIER_META.get(t, TIER_META['b']).get('queue', 120)
        queue_start = max(start_ts, new_tier_times.get(t, start_ts))
        new_sched = queue_start + q_dur
        job['scheduled_time'] = new_sched
        new_tier_times[t] = new_sched

    tt_path = os.path.join(SCRIPT_DIR, 'tier_times_main.json')
    current_tt: Dict[str, float] = {}
    try:
        if os.path.exists(tt_path):
            with open(tt_path, 'r', encoding='utf-8') as f:
                raw_tt = json.load(f)
                if isinstance(raw_tt, dict):
                    current_tt = {str(k): float(v) for k, v in raw_tt.items()}
    except Exception:
        pass

    for t_key in list(current_tt.keys()):
        if t_key in new_tier_times:
            current_tt[t_key] = new_tier_times[t_key]
        else:
            current_tt[t_key] = now_ts
    for t_key, sched in new_tier_times.items():
        if t_key not in current_tt:
            current_tt[t_key] = sched

    try:
        with open(tt_path, 'w', encoding='utf-8') as f:
            json.dump(current_tt, f)
    except Exception:
        pass


def sync_active_subscriptions_txt(target_uid: int, tier_code: Optional[str] = None, expiry: Optional[float] = None):
    path = os.path.join(SCRIPT_DIR, 'active_subscriptions.txt')
    lines: List[str] = []
    now = time.time()
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                raw = line.strip()
                if not raw or ',' not in raw:
                    continue
                parts = raw.split(',')
                if len(parts) >= 3 and parts[0].strip().isdigit():
                    if int(parts[0].strip()) == target_uid:
                        continue
                    try:
                        if float(parts[2].strip()) > now:
                            lines.append(f"{parts[0].strip()},{parts[1].strip()},{parts[2].strip()}\n")
                    except ValueError:
                        continue
    if tier_code is not None and expiry is not None:
        lines.append(f"{target_uid},{tier_code},{expiry}\n")
    with open(path, 'w', encoding='utf-8') as f:
        f.writelines(lines)


def collect_active_subscribers(conn: sqlite3.Connection) -> tuple:
    """Merges SQLite subscriptions and legacy active_subscriptions.txt into one clean active list."""
    now = time.time()
    subs_by_uid: Dict[int, Dict[str, Any]] = {}
    missing_uids: List[int] = []
    dir_map = get_directory_map(conn)

    for row in conn.execute("SELECT * FROM subscriptions WHERE expiry > ?", (now,)).fetchall():
        uid = int(row['user_id'])
        t_code = (row['tier'] or 'b').lower()
        if t_code == 'partner':
            t_code = 'p'
        t_meta = TIER_META.get(t_code, {'name': t_code.upper(), 'code': t_code.upper()})
        d_info = dir_map.get(uid, {})
        u_name = row['user_name'] or d_info.get('user_name') or ''
        u_handle = row['username'] or d_info.get('username') or ''
        if not (u_name or u_handle):
            missing_uids.append(uid)
        rem_sec = max(0.0, float(row['expiry']) - now)
        subs_by_uid[uid] = {
            'user_id': uid,
            'user_name': u_name,
            'username': u_handle,
            'tier': t_code,
            'tier_name': t_meta['name'],
            'tier_code': t_meta['code'],
            'method': row['method'] or 'Legacy',
            'duration_days': int(row['duration_days']),
            'started_at': float(row['started_at']),
            'expiry': float(row['expiry']),
            'remaining_seconds': rem_sec,
            'remaining_str': format_duration(rem_sec)
        }

    sub_txt_path = os.path.join(SCRIPT_DIR, 'active_subscriptions.txt')
    if os.path.exists(sub_txt_path):
        try:
            with open(sub_txt_path, 'r', encoding='utf-8') as f:
                for line in f:
                    try:
                        raw = line.strip()
                        if not raw or ',' not in raw:
                            continue
                        parts = raw.split(',')
                        if len(parts) < 3 or not parts[0].strip().isdigit():
                            continue
                        uid = int(parts[0].strip())
                        exp = float(parts[2].strip())
                        if exp <= now:
                            continue
                        t_code = parts[1].strip().lower()
                        if t_code == 'tier1':
                            t_code = 's'
                        elif t_code == 'tier2':
                            t_code = 'a'
                        elif t_code == 'club':
                            t_code = 'c+'
                        elif t_code == 'partner':
                            t_code = 'p'

                        if uid not in subs_by_uid or exp > subs_by_uid[uid]['expiry']:
                            t_meta = TIER_META.get(t_code, {'name': t_code.upper(), 'code': t_code.upper()})
                            d_info = dir_map.get(uid, {})
                            u_name = d_info.get('user_name') or ''
                            u_handle = d_info.get('username') or ''
                            if not (u_name or u_handle):
                                missing_uids.append(uid)
                            rem_sec = max(0.0, exp - now)
                            subs_by_uid[uid] = {
                                'user_id': uid,
                                'user_name': u_name,
                                'username': u_handle,
                                'tier': t_code,
                                'tier_name': t_meta['name'],
                                'tier_code': t_meta['code'],
                                'method': 'Partner' if t_code == 'p' else 'Legacy',
                                'duration_days': None,
                                'started_at': None,
                                'expiry': exp,
                                'remaining_seconds': rem_sec,
                                'remaining_str': format_duration(rem_sec)
                            }
                    except Exception:
                        continue
        except Exception as e:
            print(f"collect_active_subscribers txt error: {e}", flush=True)

    ordered = sorted(subs_by_uid.values(), key=lambda x: x['expiry'])
    return ordered, missing_uids


def build_restriction_info(user_id: int, banned: Dict[int, str], timeouts: Dict[int, Dict[str, Union[float, str]]], now: float) -> Dict[str, Any]:
    is_banned = user_id in banned
    ban_reason = banned.get(user_id, '') if is_banned else ''

    is_timed_out = False
    timeout_expiry = None
    timeout_remaining = ''
    timeout_reason = ''
    if user_id in timeouts and float(timeouts[user_id]['expiry']) > now:
        is_timed_out = True
        timeout_expiry = float(timeouts[user_id]['expiry'])
        timeout_remaining = format_duration(timeout_expiry - now)
        timeout_reason = str(timeouts[user_id]['reason'])

    return {
        'is_banned': is_banned,
        'ban_reason': ban_reason,
        'is_timed_out': is_timed_out,
        'timeout_expiry': timeout_expiry,
        'timeout_remaining': timeout_remaining,
        'timeout_reason': timeout_reason
    }


def get_user_restriction_info(user_id: int) -> Dict[str, Any]:
    return build_restriction_info(user_id, load_banned_users(), load_timeouts(), time.time())


def get_staff_profile(conn: sqlite3.Connection, user_id: int, role: str) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT user_id, display_name, is_available FROM staff_profiles WHERE user_id = ?",
        (user_id,)
    ).fetchone()
    if row:
        return dict(row)

    if role == 'owner':
        default_name = "Owner"
    elif role in ('admin', 'manager'):
        default_name = f"Admin #{str(user_id)[-4:]}"
    else:
        default_name = f"Moderator #{str(user_id)[-4:]}"

    return {
        'user_id': user_id,
        'display_name': default_name,
        'is_available': 1
    }


def pick_moderator_for_ticket(conn: sqlite3.Connection) -> Optional[int]:
    mods = sorted(get_moderators_only())
    if not mods:
        return None

    candidates = []
    for mod_id in mods:
        prof = get_staff_profile(conn, mod_id, 'moderator')
        if int(prof['is_available']) != 1:
            continue
        open_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM tickets WHERE assigned_to = ? AND status IN ('open', 'assigned')",
            (mod_id,)
        ).fetchone()['cnt']
        last_assigned = conn.execute(
            "SELECT MAX(created_at) AS last_ts FROM tickets WHERE assigned_to = ?",
            (mod_id,)
        ).fetchone()['last_ts'] or 0.0
        candidates.append((open_count, last_assigned, mod_id))

    if not candidates:
        return None

    candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    return candidates[0][2]


# ==========================================
# LOCAL AI ENGINE + LIVE FEW-SHOT LEARNING
# ==========================================

def has_ad_clues(text: str) -> bool:
    """Fast Step-1 filter: checks if text contains any commercial/ad signal before calling AI."""
    if not text or not text.strip():
        return False
    for pat in AD_CLUE_PATTERNS:
        if pat.search(text):
            return True
    return False


def check_ollama_health() -> bool:
    try:
        resp = OLLAMA_HTTP_CLIENT.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=2.0)
        return resp.status_code == 200
    except Exception:
        return False


def get_ai_learning_examples(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """
    Fetches the latest human-reviewed Main Channel posts from post_logs:
      - Dismissed AI flags -> NOT AN AD examples
      - Removed/punished Main posts -> REAL AD examples
    """
    examples: List[Dict[str, Any]] = []

    dismissed_rows = conn.execute(
        "SELECT id, message_id, content, ai_reason, COALESCE(ai_checked_at, created_at) AS event_ts "
        "FROM post_logs "
        "WHERE channel_type = 'main' AND ai_verdict = 'dismissed' "
        "AND COALESCE(ai_exclude_example, 0) = 0 "
        "AND content IS NOT NULL AND TRIM(content) != '' "
        "ORDER BY event_ts DESC, id DESC LIMIT ?",
        (AI_MAX_EXAMPLES_PER_CLASS,)
    ).fetchall()

    for r in dismissed_rows:
        raw_text = str(r['content'] or '').strip()
        one_line = " ".join(raw_text.split())[:190]
        examples.append({
            'id': int(r['id']),
            'message_id': int(r['message_id']),
            'label': 'not_ad',
            'content': raw_text,
            'snippet': one_line,
            'source_note': r['ai_reason'] or 'Dismissed by staff',
            'event_ts': float(r['event_ts'] or 0)
        })

    ad_rows = conn.execute(
        "SELECT id, message_id, content, actioned_by_name, action_taken, COALESCE(actioned_at, created_at) AS event_ts "
        "FROM post_logs "
        "WHERE channel_type = 'main' AND action_taken IS NOT NULL "
        "AND COALESCE(ai_exclude_example, 0) = 0 "
        "AND content IS NOT NULL AND TRIM(content) != '' "
        "ORDER BY event_ts DESC, id DESC LIMIT ?",
        (AI_MAX_EXAMPLES_PER_CLASS,)
    ).fetchall()

    for r in ad_rows:
        raw_text = str(r['content'] or '').strip()
        one_line = " ".join(raw_text.split())[:190]
        by_who = r['actioned_by_name'] or 'Staff'
        examples.append({
            'id': int(r['id']),
            'message_id': int(r['message_id']),
            'label': 'real_ad',
            'content': raw_text,
            'snippet': one_line,
            'source_note': f"Removed by {by_who}",
            'event_ts': float(r['event_ts'] or 0)
        })

    examples.sort(key=lambda x: x['event_ts'], reverse=True)
    return examples


def query_ollama_chat(
    system_prompt: str,
    user_prompt: str,
    json_mode: bool = False,
    max_tokens: int = 180,
    temperature: float = 0.2,
    high_priority: bool = False
) -> str:
    global AI_HIGH_PRIORITY_WAITING

    if high_priority:
        with AI_PRIORITY_LOCK:
            AI_HIGH_PRIORITY_WAITING += 1

    try:
        with AI_LOCK:
            payload: Dict[str, Any] = {
                "model": OLLAMA_MODEL,
                "stream": False,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                "options": {
                    "num_thread": 3,
                    "num_ctx": 2048,
                    "num_predict": max_tokens,
                    "temperature": temperature
                }
            }
            if json_mode:
                payload["format"] = "json"
            if OLLAMA_MODEL.startswith("qwen3"):
                payload["think"] = False

            resp = OLLAMA_HTTP_CLIENT.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload, timeout=45.0)
            resp.raise_for_status()
            data = resp.json()
            return str(data.get("message", {}).get("content", "")).strip()
    finally:
        if high_priority:
            with AI_PRIORITY_LOCK:
                AI_HIGH_PRIORITY_WAITING = max(0, AI_HIGH_PRIORITY_WAITING - 1)


def analyze_post_text_with_ai(text: str, examples: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Asks local gemma3:4b to classify whether a confession post is a commercial ad, guided by live staff examples."""
    system_prompt = (
        "You are a moderator assistant for a university confession channel in Malaysia (UiTM Tapah). "
        "Determine if the post is an ADVERTISEMENT / COMMERCIAL OFFER (selling items, food orders, printing/runner/tutor services, "
        "preloved sales, paid promos, or asking people to PM/WhatsApp to buy/order) versus a normal student CONFESSION or question. "
        "Asking for food recommendations or mentioning a price while complaining/asking is NOT an ad."
    )

    if examples:
        ex_lines = ["\n\nPast decisions by human moderators on this channel (follow these local patterns closely):"]
        for ex in examples:
            clean_snip = ex['snippet'].replace('"', "'")
            if ex['label'] == 'not_ad':
                ex_lines.append(f'- NOT AN AD (Dismissed by staff): "{clean_snip}"')
            else:
                ex_lines.append(f'- REAL AD (Removed by staff): "{clean_snip}"')
        system_prompt += "\n".join(ex_lines)

    system_prompt += (
        "\n\nReply ONLY with valid JSON: {\"verdict\": \"ad\" or \"clean\", \"confidence\": 0-100, \"reason\": \"short explanation\"}"
    )

    raw = query_ollama_chat(
        system_prompt=system_prompt,
        user_prompt=text[:1500],
        json_mode=True,
        max_tokens=110,
        temperature=0.1,
        high_priority=False
    )
    parsed = json.loads(raw)
    raw_verdict = str(parsed.get("verdict", "clean")).strip().lower()
    try:
        confidence = int(parsed.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0
    confidence = max(0, min(100, confidence))
    reason = str(parsed.get("reason", "")).strip()[:220]

    if raw_verdict == "ad" and confidence >= 75:
        verdict = "ad"
    elif (raw_verdict == "ad" and confidence >= 50) or raw_verdict == "maybe":
        verdict = "maybe"
    else:
        verdict = "clean"

    return {
        "verdict": verdict,
        "confidence": confidence,
        "reason": reason or ("Detected commercial/promotional intent." if verdict != "clean" else "Normal confession.")
    }


def ai_ad_scanner_worker():
    """Background worker that checks new non-partner Main Channel posts for disguised ads."""
    time.sleep(8)
    while True:
        try:
            if not is_ai_scan_enabled():
                time.sleep(10)
                continue

            # Yield to any interactive staff ticket draft request
            with AI_PRIORITY_LOCK:
                if AI_HIGH_PRIORITY_WAITING > 0:
                    time.sleep(2)
                    continue

            cutoff_ts = time.time() - 86400  # Only scan posts from last 24h
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT id, content, is_partner, user_tier FROM post_logs "
                    "WHERE channel_type = 'main' AND ai_checked_at IS NULL AND action_taken IS NULL AND created_at >= ? "
                    "ORDER BY id DESC LIMIT 10",
                    (cutoff_ts,)
                ).fetchall()
                learned_examples = get_ai_learning_examples(conn) if rows else []

            if not rows:
                time.sleep(6)
                continue

            for r in rows:
                with AI_PRIORITY_LOCK:
                    if AI_HIGH_PRIORITY_WAITING > 0:
                        break
                if not is_ai_scan_enabled():
                    break

                log_id = int(r['id'])
                is_partner = bool(r['is_partner']) or str(r['user_tier'] or '').lower() == 'p'
                text = (r['content'] or '').strip()
                now = time.time()

                # Partners are allowed to advertise in Main Channel
                if is_partner:
                    with get_db() as conn:
                        conn.execute(
                            "UPDATE post_logs SET ai_verdict = 'clean', ai_confidence = 0, ai_reason = 'Verified Partner (ads allowed)', ai_checked_at = ? WHERE id = ?",
                            (now, log_id)
                        )
                        conn.commit()
                    continue

                # Step 1: Fast clue filter (0 AI CPU for obvious non-ads)
                if not has_ad_clues(text):
                    with get_db() as conn:
                        conn.execute(
                            "UPDATE post_logs SET ai_verdict = 'clean', ai_confidence = 0, ai_reason = 'No ad clues detected', ai_checked_at = ? WHERE id = ?",
                            (now, log_id)
                        )
                        conn.commit()
                    continue

                # Step 2: Local AI semantic check with live few-shot examples
                try:
                    res = analyze_post_text_with_ai(text, examples=learned_examples)
                    with get_db() as conn:
                        conn.execute(
                            "UPDATE post_logs SET ai_verdict = ?, ai_confidence = ?, ai_reason = ?, ai_checked_at = ? WHERE id = ?",
                            (res['verdict'], res['confidence'], res['reason'], time.time(), log_id)
                        )
                        conn.commit()
                        learned_examples = get_ai_learning_examples(conn)
                except Exception as ai_err:
                    print(f"AI ad scan skipped for log #{log_id}: {ai_err}", flush=True)
                    time.sleep(15)
                    break

                time.sleep(0.3)
        except Exception as e:
            print(f"AI ad scanner worker error: {e}", flush=True)
            time.sleep(10)


# ==========================================
# SECURITY: TELEGRAM initData & MEDIA SIGNING
# ==========================================

def verify_telegram_init_data(init_data: str) -> Optional[Dict[str, Any]]:
    if not init_data:
        return None
    try:
        parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop('hash', None)
        if not received_hash:
            return None

        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        matched = False
        for token in VALID_BOT_TOKENS:
            secret_key = hmac.new(b"WebAppData", token.encode('utf-8'), hashlib.sha256).digest()
            calculated_hash = hmac.new(secret_key, data_check_string.encode('utf-8'), hashlib.sha256).hexdigest()
            if hmac.compare_digest(calculated_hash, received_hash):
                matched = True
                break

        if not matched:
            return None

        auth_date = int(parsed.get('auth_date', '0'))
        if time.time() - auth_date > 86400:  # 24-hour session window
            return None

        user_raw = parsed.get('user')
        if not user_raw:
            return None
        user_obj = json.loads(user_raw)
        user_id = int(user_obj['id'])
        first_name = str(user_obj.get('first_name', '')).strip()
        last_name = str(user_obj.get('last_name', '')).strip()
        full_name = f"{first_name} {last_name}".strip() or f"User {user_id}"

        return {
            'id': user_id,
            'name': full_name,
            'username': user_obj.get('username') or ''
        }
    except Exception:
        return None


def sign_media_filename(filename: str) -> str:
    return hmac.new(BOT_TOKEN.encode('utf-8'), f"media:{filename}".encode('utf-8'), hashlib.sha256).hexdigest()[:24]


def sign_tg_photo(channel_type: str, file_id: str) -> str:
    return hmac.new(BOT_TOKEN.encode('utf-8'), f"tgphoto:{channel_type}:{file_id}".encode('utf-8'), hashlib.sha256).hexdigest()[:24]


def media_url_for(filename: Optional[str]) -> Optional[str]:
    if not filename:
        return None
    sig = sign_media_filename(filename)
    return f"/media/{filename}?sig={sig}"


def tg_photo_url_for(channel_type: str, file_id: Optional[str]) -> Optional[str]:
    if not file_id:
        return None
    sig = sign_tg_photo(channel_type, file_id)
    return f"/tg_photo/{channel_type}/{urllib.parse.quote(file_id, safe='')}?sig={sig}"


def require_telegram_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        init_data = request.headers.get('X-Telegram-Init-Data', '')
        tg_user = verify_telegram_init_data(init_data)
        if not tg_user:
            return jsonify({'error': 'Unauthorized. Please open this app inside Telegram.'}), 401
        tg_user['role'] = get_user_role(tg_user['id'])
        return fn(tg_user, *args, **kwargs)
    return wrapper


# ==========================================
# TELEGRAM BOT API HELPERS (NOTIFICATIONS, AUDIT, DELETE)
# ==========================================

def _send_telegram_bg(chat_id: int, text: str, ticket_id: Optional[int] = None, include_ticket_btn: bool = False):
    payload: Dict[str, Any] = {
        'chat_id': chat_id,
        'text': text,
        'parse_mode': 'HTML'
    }
    if ticket_id is not None and TICKET_APP_URL.startswith('https://'):
        payload['reply_markup'] = {
            'inline_keyboard': [[
                {
                    'text': f"🎫 Open Ticket #{ticket_id}",
                    'web_app': {'url': f"{TICKET_APP_URL}?ticket={ticket_id}"}
                }
            ]]
        }
    elif include_ticket_btn and TICKET_APP_URL.startswith('https://'):
        payload['reply_markup'] = {
            'inline_keyboard': [[
                {
                    'text': "🎫 Open Support / Appeal Ticket",
                    'web_app': {'url': TICKET_APP_URL}
                }
            ]]
        }

    try:
        resp = TG_HTTP_CLIENT.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json=payload)
        if resp.status_code != 200 and MARKET_BOT_TOKEN:
            TG_HTTP_CLIENT.post(f"https://api.telegram.org/bot{MARKET_BOT_TOKEN}/sendMessage", json=payload)
    except Exception as e:
        print(f"Notification error to {chat_id}: {e}", flush=True)


def notify_user(recipient_id: int, text: str, ticket_id: Optional[int] = None, bypass_cooldown: bool = False, include_ticket_btn: bool = False):
    now = time.time()
    if ticket_id is not None and not bypass_cooldown:
        try:
            with get_db() as conn:
                row = conn.execute(
                    "SELECT last_sent_ts FROM notification_log WHERE ticket_id = ? AND recipient_id = ?",
                    (ticket_id, recipient_id)
                ).fetchone()
                if row and (now - float(row['last_sent_ts'])) < NOTIFY_COOLDOWN_SECONDS:
                    return
                conn.execute(
                    "INSERT INTO notification_log (ticket_id, recipient_id, last_sent_ts) VALUES (?, ?, ?) "
                    "ON CONFLICT(ticket_id, recipient_id) DO UPDATE SET last_sent_ts = excluded.last_sent_ts",
                    (ticket_id, recipient_id, now)
                )
                conn.commit()
        except Exception:
            pass

    threading.Thread(
        target=_send_telegram_bg,
        args=(recipient_id, text, ticket_id, include_ticket_btn),
        daemon=True
    ).start()


def notify_managers(text: str, ticket_id: Optional[int] = None, exclude_id: Optional[int] = None, bypass_cooldown: bool = False):
    for mgr_id in get_managers_set():
        if exclude_id and mgr_id == exclude_id:
            continue
        notify_user(mgr_id, text, ticket_id=ticket_id, bypass_cooldown=bypass_cooldown)


def _send_audit_bg(owner_log: str, mod_log: Optional[str] = None):
    try:
        if LOG_CHANNEL_ID:
            TG_HTTP_CLIENT.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={'chat_id': LOG_CHANNEL_ID, 'text': owner_log, 'parse_mode': 'HTML'}
            )
        if mod_log and MOD_LOG_CHANNEL_ID:
            TG_HTTP_CLIENT.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={'chat_id': MOD_LOG_CHANNEL_ID, 'text': mod_log, 'parse_mode': 'HTML'}
            )
    except Exception as e:
        print(f"Audit log send error: {e}", flush=True)


def log_dashboard_action(action_type: str, executor: Dict[str, Any], target_id: int, reason: str, duration: Optional[str] = None):
    exec_name = html.escape(str(executor.get('name', 'Staff')))
    exec_uid = executor.get('id', 'System')

    owner_log = (
        f"🛡️ <b>DASHBOARD ACTION: {html.escape(action_type.upper())}</b>\n\n"
        f"👤 <b>Target ID:</b> <code>{target_id}</code>\n"
        f"👮 <b>By:</b> {exec_name} (<code>{exec_uid}</code>)\n"
    )
    if duration:
        owner_log += f"⏳ <b>Duration:</b> {html.escape(duration)}\n"
    owner_log += f"📝 <b>Reason:</b> {html.escape(reason)}"

    mod_log = (
        f"🛡️ <b>MODERATION ACTION: {html.escape(action_type.upper())}</b>\n\n"
        f"👤 <b>Target ID:</b> <code>{target_id}</code>\n"
        f"👮 <b>By:</b> <code>{exec_uid}</code>\n"
    )
    if duration:
        mod_log += f"⏳ <b>Duration:</b> {html.escape(duration)}\n"
    mod_log += f"📝 <b>Reason:</b> {html.escape(reason)}"

    threading.Thread(target=_send_audit_bg, args=(owner_log, mod_log), daemon=True).start()


def delete_telegram_channel_message(channel_type: str, channel_id: str, message_id: int) -> bool:
    token = MARKET_BOT_TOKEN if (channel_type == 'market' and MARKET_BOT_TOKEN) else BOT_TOKEN
    target_chat = channel_id or (AD_CHANNEL_ID if channel_type == 'market' else CHANNEL_ID)
    if not token or not target_chat or not message_id:
        return False
    try:
        resp = TG_HTTP_CLIENT.post(
            f"https://api.telegram.org/bot{token}/deleteMessage",
            json={'chat_id': target_chat, 'message_id': int(message_id)},
            timeout=8.0
        )
        data = resp.json()
        return bool(data.get('ok'))
    except Exception as e:
        print(f"Delete channel message error: {e}", flush=True)
        return False


# ==========================================
# BACKGROUND WORKERS: AUTO-CLOSE & 4-HOUR SLA REMINDER
# ==========================================

def auto_close_worker():
    while True:
        time.sleep(1800)  # Check every 30 minutes
        try:
            cutoff = time.time() - (AUTO_CLOSE_HOURS * 3600)
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT id, user_id, subject FROM tickets WHERE status IN ('assigned', 'escalated') AND updated_at < ?",
                    (cutoff,)
                ).fetchall()
                for t in rows:
                    last_pub = conn.execute(
                        "SELECT sender_role FROM messages WHERE ticket_id = ? AND is_internal = 0 ORDER BY id DESC LIMIT 1",
                        (t['id'],)
                    ).fetchone()
                    if last_pub and last_pub['sender_role'] in ('moderator', 'manager', 'admin', 'owner'):
                        now = time.time()
                        conn.execute(
                            "UPDATE tickets SET status = 'closed', closed_at = ?, updated_at = ? WHERE id = ?",
                            (now, now, t['id'])
                        )
                        conn.execute(
                            "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, is_internal, created_at) "
                            "VALUES (?, 0, 'system', 'System', ?, 0, ?)",
                            (t['id'], f"Ticket automatically closed after {AUTO_CLOSE_HOURS} hours of inactivity.", now)
                        )
                        conn.commit()
                        notify_user(
                            t['user_id'],
                            f"🔒 <b>Ticket #{t['id']} Auto-Closed</b>\n\n"
                            f"<b>Subject:</b> {html.escape(t['subject'])}\n"
                            f"This ticket was closed automatically after {AUTO_CLOSE_HOURS} hours without a reply. "
                            f"If you still need help, feel free to open a new ticket.",
                            ticket_id=t['id'],
                            bypass_cooldown=True
                        )
        except Exception as e:
            print(f"Auto-close worker error: {e}", flush=True)


def ticket_sla_reminder_worker():
    """Reminds Owner and all Admins if any open ticket waits 4+ hours without a staff reply."""
    time.sleep(30)
    threshold_sec = UNANSWERED_REMINDER_HOURS * 3600
    while True:
        try:
            now = time.time()
            reminders_to_send: List[Dict[str, Any]] = []
            with get_db() as conn:
                open_tickets = conn.execute(
                    "SELECT * FROM tickets WHERE status != 'closed'"
                ).fetchall()

                for t in open_tickets:
                    last_pub = conn.execute(
                        "SELECT id, sender_role, created_at FROM messages "
                        "WHERE ticket_id = ? AND is_internal = 0 AND sender_role != 'system' "
                        "ORDER BY id DESC LIMIT 1",
                        (t['id'],)
                    ).fetchone()

                    if not last_pub or last_pub['sender_role'] != 'user':
                        continue

                    wait_sec = now - float(last_pub['created_at'])
                    if wait_sec < threshold_sec:
                        continue

                    rem_row = conn.execute(
                        "SELECT last_reminded_msg_id FROM ticket_sla_reminders WHERE ticket_id = ?",
                        (t['id'],)
                    ).fetchone()
                    if rem_row and int(rem_row['last_reminded_msg_id']) == int(last_pub['id']):
                        continue

                    assigned_name = 'Unassigned'
                    if t['assigned_to']:
                        a_role = t['assigned_role'] or get_user_role(int(t['assigned_to']))
                        assigned_name = get_staff_profile(conn, int(t['assigned_to']), a_role)['display_name']

                    conn.execute(
                        "INSERT INTO ticket_sla_reminders (ticket_id, last_reminded_msg_id, reminded_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(ticket_id) DO UPDATE SET last_reminded_msg_id = excluded.last_reminded_msg_id, reminded_at = excluded.reminded_at",
                        (t['id'], int(last_pub['id']), now)
                    )
                    conn.commit()

                    reminders_to_send.append({
                        'ticket_id': int(t['id']),
                        'subject': t['subject'],
                        'category': t['category'],
                        'user_name': t['user_name'],
                        'user_id': int(t['user_id']),
                        'assigned_name': assigned_name,
                        'wait_str': format_duration(wait_sec)
                    })

            for r in reminders_to_send:
                msg = (
                    f"⏰ <b>Unanswered Ticket Reminder (#{r['ticket_id']})</b>\n\n"
                    f"This ticket has been waiting <b>{html.escape(r['wait_str'])}</b> without a staff reply.\n\n"
                    f"<b>Category:</b> {html.escape(r['category'])}\n"
                    f"<b>Subject:</b> {html.escape(r['subject'])}\n"
                    f"<b>User:</b> {html.escape(r['user_name'])} (<code>{r['user_id']}</code>)\n"
                    f"<b>Assigned To:</b> {html.escape(r['assigned_name'])}"
                )
                notify_managers(msg, ticket_id=r['ticket_id'], bypass_cooldown=True)
        except Exception as e:
            print(f"Ticket SLA reminder worker error: {e}", flush=True)

        time.sleep(300)  # Check every 5 minutes


# ==========================================
# FILE UPLOAD & SERIALIZERS
# ==========================================

def save_uploaded_media(file_storage) -> Dict[str, Optional[str]]:
    if not file_storage or not file_storage.filename:
        return {'media_path': None, 'media_type': None, 'media_name': None}

    orig_name = os.path.basename(file_storage.filename)
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Unsupported file type. Allowed: JPG, PNG, WebP, GIF, MP4, MOV, PDF.")

    unique_name = f"{uuid.uuid4().hex}{ext}"
    save_path = os.path.join(UPLOAD_DIR, unique_name)
    file_storage.save(save_path)

    if ext in IMAGE_EXTENSIONS:
        m_type = 'image'
    elif ext in VIDEO_EXTENSIONS:
        m_type = 'video'
    else:
        m_type = 'file'

    return {
        'media_path': unique_name,
        'media_type': m_type,
        'media_name': orig_name[:120]
    }


def serialize_ticket_fast(
    row: sqlite3.Row,
    viewer_role: str,
    staff_names: Dict[int, str],
    last_msgs: Dict[int, sqlite3.Row],
    banned_map: Dict[int, str],
    timeouts_map: Dict[int, Dict[str, Union[float, str]]],
    now: float
) -> Dict[str, Any]:
    assigned_id = row['assigned_to']
    assigned_name = staff_names.get(int(assigned_id), 'Unassigned') if assigned_id else 'Unassigned'

    last_msg = last_msgs.get(int(row['id']))
    preview = ""
    if last_msg:
        if last_msg['body']:
            preview = last_msg['body'][:80]
        elif last_msg['media_type']:
            preview = f"[Attached {last_msg['media_type']}]"

    item: Dict[str, Any] = {
        'id': row['id'],
        'user_id': row['user_id'],
        'user_name': row['user_name'],
        'username': row['username'] or '',
        'category': row['category'],
        'subject': row['subject'],
        'status': row['status'],
        'assigned_to': assigned_id,
        'assigned_role': row['assigned_role'],
        'assigned_name': assigned_name,
        'created_at': row['created_at'],
        'updated_at': row['updated_at'],
        'closed_at': row['closed_at'],
        'preview': preview
    }

    if is_staff_role(viewer_role):
        item['user_restriction'] = build_restriction_info(int(row['user_id']), banned_map, timeouts_map, now)

    return item


def serialize_ticket(conn: sqlite3.Connection, row: sqlite3.Row, viewer_role: str) -> Dict[str, Any]:
    assigned_name = 'Unassigned'
    if row['assigned_to']:
        a_role = row['assigned_role'] or get_user_role(int(row['assigned_to']))
        assigned_name = get_staff_profile(conn, int(row['assigned_to']), a_role)['display_name']

    last_msg_sql = (
        "SELECT body, media_type, created_at FROM messages WHERE ticket_id = ? "
        + ("" if is_staff_role(viewer_role) else "AND is_internal = 0 ")
        + "ORDER BY id DESC LIMIT 1"
    )
    last_msg = conn.execute(last_msg_sql, (row['id'],)).fetchone()
    last_msgs = {int(row['id']): last_msg} if last_msg else {}
    staff_names = {int(row['assigned_to']): assigned_name} if row['assigned_to'] else {}

    return serialize_ticket_fast(
        row, viewer_role, staff_names, last_msgs,
        load_banned_users(), load_timeouts(), time.time()
    )


def serialize_message(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        'id': row['id'],
        'ticket_id': row['ticket_id'],
        'sender_id': row['sender_id'],
        'sender_role': row['sender_role'],
        'sender_label': row['sender_label'],
        'body': row['body'] or '',
        'media_url': media_url_for(row['media_path']),
        'media_type': row['media_type'],
        'media_name': row['media_name'],
        'is_internal': bool(row['is_internal']),
        'created_at': row['created_at']
    }


def can_view_ticket(ticket: sqlite3.Row, tg_user: Dict[str, Any]) -> bool:
    role = tg_user['role']
    uid = tg_user['id']
    if is_admin_or_owner_role(role):
        return True
    if role == 'moderator':
        return ticket['assigned_to'] == uid or ticket['user_id'] == uid or ticket['assigned_to'] is None
    return ticket['user_id'] == uid


def can_reply_ticket(ticket: sqlite3.Row, tg_user: Dict[str, Any]) -> bool:
    if ticket['status'] == 'closed':
        return False
    role = tg_user['role']
    uid = tg_user['id']
    if is_admin_or_owner_role(role):
        return True
    if role == 'moderator':
        if ticket['user_id'] == uid:
            return True
        if ticket['assigned_role'] in ('owner', 'admin', 'manager'):
            return False  # Locked once an Admin or Owner takes over
        return ticket['assigned_to'] == uid or ticket['assigned_to'] is None
    return ticket['user_id'] == uid


# ==========================================
# STATIC, UPLOADED MEDIA & TELEGRAM PHOTO PROXY
# ==========================================

@app.errorhandler(413)
def file_too_large(_e):
    return jsonify({'error': 'File is too large. Maximum allowed size is 5 MB.'}), 413


@app.route('/')
def index():
    resp = send_from_directory(WEB_DIR, 'index.html')
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return resp


@app.route('/media/<path:filename>')
def serve_media(filename: str):
    sig = request.args.get('sig', '')
    safe_name = os.path.basename(filename)
    if not sig or not hmac.compare_digest(sig, sign_media_filename(safe_name)):
        abort(403)
    return send_from_directory(UPLOAD_DIR, safe_name)


@app.route('/tg_photo/<channel_type>/<path:file_id>')
def proxy_tg_photo(channel_type: str, file_id: str):
    sig = request.args.get('sig', '')
    if channel_type not in ('main', 'market'):
        abort(400)
    if not sig or not hmac.compare_digest(sig, sign_tg_photo(channel_type, file_id)):
        abort(403)

    token = MARKET_BOT_TOKEN if (channel_type == 'market' and MARKET_BOT_TOKEN) else BOT_TOKEN
    if not token:
        abort(404)

    cache_key = f"{channel_type}:{file_id}"
    now = time.time()
    cached_entry = TG_FILE_PATH_CACHE.get(cache_key)
    file_path = cached_entry[0] if (cached_entry and (now - cached_entry[1]) < TG_FILE_PATH_TTL) else None

    try:
        if not file_path:
            meta_resp = TG_HTTP_CLIENT.get(f"https://api.telegram.org/bot{token}/getFile", params={'file_id': file_id}, timeout=8.0)
            meta = meta_resp.json()
            if not meta.get('ok'):
                abort(404)
            file_path = meta['result']['file_path']
            TG_FILE_PATH_CACHE[cache_key] = (file_path, now)

        img_resp = TG_HTTP_CLIENT.get(f"https://api.telegram.org/file/bot{token}/{file_path}", timeout=10.0)
        if img_resp.status_code != 200:
            TG_FILE_PATH_CACHE.pop(cache_key, None)
            abort(404)
        ctype = img_resp.headers.get('content-type', 'image/jpeg')
        resp = Response(img_resp.content, mimetype=ctype)
        resp.headers['Cache-Control'] = 'private, max-age=3600'
        return resp
    except Exception:
        abort(404)


# ==========================================
# PROFILE & STAFF AVAILABILITY
# ==========================================

@app.route('/api/me', methods=['GET'])
@require_telegram_auth
def api_me(tg_user):
    upsert_user_directory_from_tg(tg_user)
    role = tg_user['role']
    with get_db() as conn:
        profile = None
        if is_staff_role(role):
            profile = get_staff_profile(conn, tg_user['id'], role)
        open_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM tickets WHERE user_id = ? AND status != 'closed'",
            (tg_user['id'],)
        ).fetchone()['cnt']
        ai_enabled = get_app_setting(conn, 'ai_ad_scan_enabled', '1') == '1'

    permissions = {
        'view_overview': is_owner_role(role),
        'view_logs': is_staff_role(role),
        'view_log_identities': is_owner_role(role),
        'combo_punish': is_staff_role(role),
        'use_ai_draft': is_staff_role(role),
        'force_post': is_admin_or_owner_role(role),
        'manage_timeouts': is_staff_role(role),
        'manage_bans': is_admin_or_owner_role(role),
        'manage_banned_words': is_admin_or_owner_role(role),
        'takeover_tickets': is_admin_or_owner_role(role),
        'manage_team': is_owner_role(role),
        'manage_subscribers': is_owner_role(role),
        'manage_watchlist': is_owner_role(role),
        'view_staff_actions': is_owner_role(role)
    }

    return jsonify({
        'user': tg_user,
        'staff_profile': profile,
        'permissions': permissions,
        'categories': CATEGORIES,
        'tiers': TIER_META,
        'ai': {
            'enabled': ai_enabled,
            'model': OLLAMA_MODEL
        },
        'open_ticket_count': open_count,
        'max_open_tickets': MAX_OPEN_TICKETS_PER_USER
    })


@app.route('/api/staff/availability', methods=['POST'])
@require_telegram_auth
def api_toggle_availability(tg_user):
    if not is_staff_role(tg_user['role']):
        return jsonify({'error': 'Forbidden'}), 403
    data = request.get_json(silent=True) or {}
    is_avail = 1 if data.get('is_available') else 0

    with get_db() as conn:
        prof = get_staff_profile(conn, tg_user['id'], tg_user['role'])
        conn.execute(
            "INSERT INTO staff_profiles (user_id, display_name, is_available, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET is_available = excluded.is_available, updated_at = excluded.updated_at",
            (tg_user['id'], prof['display_name'], is_avail, time.time())
        )
        conn.commit()
    return jsonify({'ok': True, 'is_available': bool(is_avail)})


# ==========================================
# OWNER-ONLY: OVERVIEW, AI SETTINGS & LEARNED EXAMPLES
# ==========================================

@app.route('/api/owner/ai_settings', methods=['POST'])
@require_telegram_auth
def api_owner_ai_settings(tg_user):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    data = request.get_json(silent=True) or {}
    enabled = bool(data.get('enabled', True))
    with get_db() as conn:
        set_app_setting(conn, 'ai_ad_scan_enabled', '1' if enabled else '0')

    record_staff_action(
        tg_user,
        action_category='other',
        action_type='AI Ad Scanner Toggle',
        details=f"AI background ad scanning turned {'ON' if enabled else 'OFF'}"
    )
    return jsonify({'ok': True, 'enabled': enabled, 'model': OLLAMA_MODEL})


@app.route('/api/owner/ai_examples', methods=['GET'])
@require_telegram_auth
def api_owner_list_ai_examples(tg_user):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    with get_db() as conn:
        examples = get_ai_learning_examples(conn)

    return jsonify({
        'examples': examples,
        'max_per_class': AI_MAX_EXAMPLES_PER_CLASS
    })


@app.route('/api/owner/ai_examples/<int:log_id>', methods=['DELETE'])
@require_telegram_auth
def api_owner_remove_ai_example(tg_user, log_id: int):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    with get_db() as conn:
        row = conn.execute("SELECT id, message_id, user_id FROM post_logs WHERE id = ?", (log_id,)).fetchone()
        if not row:
            return jsonify({'error': 'Log entry not found.'}), 404

        conn.execute("UPDATE post_logs SET ai_exclude_example = 1 WHERE id = ?", (log_id,))
        conn.commit()

    record_staff_action(
        tg_user,
        action_category='other',
        action_type='Remove AI Example',
        target_id=int(row['user_id']),
        channel_type='main',
        details=f"Removed Msg #{row['message_id']} from AI few-shot training examples"
    )
    return jsonify({'ok': True, 'log_id': log_id})


@app.route('/api/owner/overview', methods=['GET'])
@require_telegram_auth
def api_owner_overview(tg_user):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    now = time.time()
    now_tz = datetime.datetime.now(TIMEZONE)
    today_start_ts = now_tz.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    last_24h_ts = now - 86400
    sla_cutoff_sec = UNANSWERED_REMINDER_HOURS * 3600

    with get_db() as conn:
        # 1. Daily & 24h post counts + AI flagged & learned counts
        main_today = conn.execute(
            "SELECT COUNT(*) AS cnt FROM post_logs WHERE channel_type = 'main' AND created_at >= ?",
            (today_start_ts,)
        ).fetchone()['cnt']
        market_today = conn.execute(
            "SELECT COUNT(*) AS cnt FROM post_logs WHERE channel_type = 'market' AND created_at >= ?",
            (today_start_ts,)
        ).fetchone()['cnt']
        main_24h = conn.execute(
            "SELECT COUNT(*) AS cnt FROM post_logs WHERE channel_type = 'main' AND created_at >= ?",
            (last_24h_ts,)
        ).fetchone()['cnt']
        market_24h = conn.execute(
            "SELECT COUNT(*) AS cnt FROM post_logs WHERE channel_type = 'market' AND created_at >= ?",
            (last_24h_ts,)
        ).fetchone()['cnt']

        ai_flagged_pending = conn.execute(
            "SELECT COUNT(*) AS cnt FROM post_logs WHERE channel_type = 'main' AND ai_verdict IN ('ad', 'maybe') AND action_taken IS NULL AND created_at >= ?",
            (last_24h_ts,)
        ).fetchone()['cnt']
        ai_flagged_today = conn.execute(
            "SELECT COUNT(*) AS cnt FROM post_logs WHERE channel_type = 'main' AND ai_verdict IN ('ad', 'maybe') AND created_at >= ?",
            (today_start_ts,)
        ).fetchone()['cnt']
        ai_enabled = get_app_setting(conn, 'ai_ad_scan_enabled', '1') == '1'
        learned_examples_count = len(get_ai_learning_examples(conn))

        # 2. Active subscribers by tier & method
        active_subs, missing_uids = collect_active_subscribers(conn)
        tier_order = ['p', 's', 'a', 'b+', 'c+', 'c']
        tier_counts_map: Dict[str, int] = {k: 0 for k in tier_order}
        method_counts: Dict[str, int] = {'Stars': 0, 'Gift': 0, 'Partner': 0, 'Legacy': 0}

        for s in active_subs:
            t_code = s['tier']
            tier_counts_map[t_code] = tier_counts_map.get(t_code, 0) + 1
            m = s.get('method') or 'Legacy'
            method_counts[m] = method_counts.get(m, 0) + 1

        subs_by_tier = []
        for t_code in tier_order:
            meta = TIER_META.get(t_code, {'name': t_code.upper(), 'code': t_code.upper()})
            subs_by_tier.append({
                'tier': t_code,
                'name': meta['name'],
                'code': meta['code'],
                'count': tier_counts_map.get(t_code, 0)
            })

        # 3. Open tickets & 4h+ overdue count (bulk query, no N+1)
        open_rows = conn.execute("SELECT id, status, assigned_to FROM tickets WHERE status != 'closed'").fetchall()
        last_pub_map: Dict[int, sqlite3.Row] = {}
        if open_rows:
            for m_row in conn.execute(
                "SELECT m.ticket_id, m.sender_role, m.created_at FROM messages m "
                "INNER JOIN (SELECT ticket_id, MAX(id) AS max_id FROM messages WHERE is_internal = 0 AND sender_role != 'system' GROUP BY ticket_id) latest "
                "ON m.id = latest.max_id"
            ).fetchall():
                last_pub_map[int(m_row['ticket_id'])] = m_row

        t_unassigned = 0
        t_assigned = 0
        t_escalated = 0
        t_overdue_4h = 0

        for r in open_rows:
            if r['status'] == 'escalated':
                t_escalated += 1
            elif r['status'] == 'assigned' and r['assigned_to']:
                t_assigned += 1
            else:
                t_unassigned += 1

            last_pub = last_pub_map.get(int(r['id']))
            if last_pub and last_pub['sender_role'] == 'user' and (now - float(last_pub['created_at'])) >= sla_cutoff_sec:
                t_overdue_4h += 1

        closed_today = conn.execute(
            "SELECT COUNT(*) AS cnt FROM tickets WHERE status = 'closed' AND closed_at >= ?",
            (today_start_ts,)
        ).fetchone()['cnt']

    if missing_uids:
        queue_identity_lookups(missing_uids)

    # 4. Bot queue counts (Main + Marketplace)
    main_q = load_json_list_file('persistent_queue_main.json')
    market_q = load_json_list_file('persistent_queue_market.json')

    main_q_by_tier: Dict[str, int] = {}
    for job in main_q:
        t = str(job.get('tier', 'b')).lower()
        main_q_by_tier[t] = main_q_by_tier.get(t, 0) + 1

    main_queue_breakdown = []
    for t_code in ['p', 's', 'a', 'b+', 'c+', 'b']:
        cnt = main_q_by_tier.get(t_code, 0)
        if cnt > 0:
            meta = TIER_META.get(t_code, {'name': t_code.upper(), 'code': t_code.upper()})
            main_queue_breakdown.append({
                'tier': t_code,
                'name': meta['name'],
                'code': meta['code'],
                'count': cnt
            })

    start_h, end_h = get_active_hours()

    return jsonify({
        'generated_at': now,
        'date_label': now_tz.strftime('%a, %d %b %Y'),
        'posts': {
            'main_today': main_today,
            'market_today': market_today,
            'total_today': main_today + market_today,
            'main_24h': main_24h,
            'market_24h': market_24h,
            'total_24h': main_24h + market_24h
        },
        'ai': {
            'enabled': ai_enabled,
            'online': check_ollama_health(),
            'model': OLLAMA_MODEL,
            'flagged_pending': ai_flagged_pending,
            'flagged_today': ai_flagged_today,
            'learned_examples': learned_examples_count
        },
        'subscribers': {
            'total': len(active_subs),
            'by_tier': subs_by_tier,
            'by_method': method_counts
        },
        'tickets': {
            'total_open': len(open_rows),
            'unassigned': t_unassigned,
            'assigned': t_assigned,
            'escalated': t_escalated,
            'overdue_4h': t_overdue_4h,
            'closed_today': closed_today
        },
        'queues': {
            'main_count': len(main_q),
            'market_count': len(market_q),
            'total_count': len(main_q) + len(market_q),
            'main_by_tier': main_queue_breakdown,
            'bot_active': is_bot_active(),
            'active_hours': f"{start_h:02d}:00 - {end_h:02d}:00"
        },
        'moderation': {
            'active_timeouts': len(load_timeouts()),
            'banned_users': len(load_banned_users()),
            'admins': len(get_admins_only()),
            'moderators': len(get_moderators_only())
        }
    })


# ==========================================
# ADMIN & OWNER: FORCE POST MAIN QUEUE
# ==========================================

@app.route('/api/mod/force_post', methods=['POST'])
@require_telegram_auth
def api_force_post(tg_user):
    if not is_admin_or_owner_role(tg_user['role']):
        return jsonify({'error': 'Admins or Owner only.'}), 403

    data = request.get_json(silent=True) or {}
    try:
        count_to_post = int(data.get('count', 1))
    except (TypeError, ValueError):
        return jsonify({'error': 'Enter a valid number of posts to force post.'}), 400

    if count_to_post <= 0:
        return jsonify({'error': 'Count must be at least 1.'}), 400

    pq_path = os.path.join(SCRIPT_DIR, 'persistent_queue_main.json')
    pq = load_json_list_file('persistent_queue_main.json')
    if not pq:
        return jsonify({'error': 'The Main Channel queue is currently empty.'}), 400

    pq.sort(key=lambda x: float(x.get('scheduled_time', 0)))
    actual_count = min(count_to_post, len(pq))
    now_ts = time.time()

    to_post = pq[:actual_count]
    remaining = pq[actual_count:]

    for idx, job in enumerate(to_post):
        job['scheduled_time'] = now_ts - 10 + (idx * 0.01)

    recalculate_main_queue_times(remaining)
    updated_queue = to_post + remaining

    with open(pq_path, 'w', encoding='utf-8') as f:
        json.dump(updated_queue, f, ensure_ascii=False, indent=4)

    record_staff_action(
        tg_user,
        action_category='other',
        action_type='Force Post',
        channel_type='main',
        details=f"Force posted {actual_count} queued Main Channel item(s) via dashboard ({len(remaining)} remaining)"
    )
    log_dashboard_action(
        "Force Post",
        tg_user,
        0,
        f"Force posted {actual_count} queued Main Channel post(s) ({len(remaining)} remaining in queue)"
    )

    return jsonify({
        'ok': True,
        'forced_count': actual_count,
        'remaining_count': len(remaining)
    })


# ==========================================
# TICKETS API & AI DRAFT ASSISTANT
# ==========================================

@app.route('/api/tickets', methods=['GET'])
@require_telegram_auth
def api_list_tickets(tg_user):
    role = tg_user['role']
    uid = tg_user['id']
    status_filter = (request.args.get('status') or 'all').strip().lower()
    search = (request.args.get('q') or '').strip().lower()
    is_staff = is_staff_role(role)

    with get_db() as conn:
        if is_admin_or_owner_role(role):
            rows = conn.execute("SELECT * FROM tickets ORDER BY updated_at DESC").fetchall()
        elif role == 'moderator':
            rows = conn.execute(
                "SELECT * FROM tickets WHERE assigned_to = ? OR assigned_to IS NULL OR user_id = ? ORDER BY updated_at DESC",
                (uid, uid)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tickets WHERE user_id = ? ORDER BY updated_at DESC",
                (uid,)
            ).fetchall()

        staff_names: Dict[int, str] = {}
        for p_row in conn.execute("SELECT user_id, display_name FROM staff_profiles").fetchall():
            staff_names[int(p_row['user_id'])] = p_row['display_name']
        for r in rows:
            a_id = r['assigned_to']
            if a_id and int(a_id) not in staff_names:
                a_role = r['assigned_role'] or get_user_role(int(a_id))
                staff_names[int(a_id)] = get_staff_profile(conn, int(a_id), a_role)['display_name']

        last_msgs: Dict[int, sqlite3.Row] = {}
        if rows:
            msg_filter = "" if is_staff else "WHERE is_internal = 0 "
            for m_row in conn.execute(
                f"SELECT m.ticket_id, m.body, m.media_type, m.created_at FROM messages m "
                f"INNER JOIN (SELECT ticket_id, MAX(id) AS max_id FROM messages {msg_filter}GROUP BY ticket_id) latest "
                f"ON m.id = latest.max_id"
            ).fetchall():
                last_msgs[int(m_row['ticket_id'])] = m_row

    banned_map = load_banned_users() if is_staff else {}
    timeouts_map = load_timeouts() if is_staff else {}
    now = time.time()

    results = []
    for r in rows:
        if status_filter == 'active' and r['status'] == 'closed':
            continue
        elif status_filter == 'escalated' and r['status'] != 'escalated':
            continue
        elif status_filter == 'closed' and r['status'] != 'closed':
            continue

        item = serialize_ticket_fast(r, role, staff_names, last_msgs, banned_map, timeouts_map, now)
        if search:
            haystack = f"#{item['id']} {item['subject']} {item['category']} {item['user_name']} {item['username']} {item['user_id']} {item['assigned_name']}".lower()
            if search not in haystack:
                continue
        results.append(item)

    return jsonify({'tickets': results})


@app.route('/api/tickets', methods=['POST'])
@require_telegram_auth
def api_create_ticket(tg_user):
    upsert_user_directory_from_tg(tg_user)
    category = (request.form.get('category') or 'Other').strip()
    if category not in CATEGORIES:
        category = 'Other'
    subject = (request.form.get('subject') or '').strip()[:120]
    body = (request.form.get('body') or '').strip()[:3000]
    media_file = request.files.get('media')

    if not subject:
        return jsonify({'error': 'Please enter a short subject.'}), 400
    if not body and not (media_file and media_file.filename):
        return jsonify({'error': 'Please describe your issue or attach media.'}), 400

    try:
        media_info = save_uploaded_media(media_file)
    except ValueError as ve:
        return jsonify({'error': str(ve)}), 400

    now = time.time()
    with get_db() as conn:
        if tg_user['role'] == 'user':
            open_cnt = conn.execute(
                "SELECT COUNT(*) AS cnt FROM tickets WHERE user_id = ? AND status != 'closed'",
                (tg_user['id'],)
            ).fetchone()['cnt']
            if open_cnt >= MAX_OPEN_TICKETS_PER_USER:
                return jsonify({'error': f'You already have {open_cnt} open tickets. Please wait for one to close first.'}), 400

        assigned_mod = pick_moderator_for_ticket(conn)
        status = 'assigned' if assigned_mod else 'open'
        assigned_role = 'moderator' if assigned_mod else None

        cur = conn.execute(
            "INSERT INTO tickets (user_id, user_name, username, category, subject, status, assigned_to, assigned_role, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tg_user['id'], tg_user['name'], tg_user['username'], category, subject, status, assigned_mod, assigned_role, now, now)
        )
        ticket_id = cur.lastrowid

        conn.execute(
            "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, media_path, media_type, media_name, is_internal, created_at) "
            "VALUES (?, ?, 'user', ?, ?, ?, ?, ?, 0, ?)",
            (
                ticket_id, tg_user['id'], tg_user['name'], body,
                media_info['media_path'], media_info['media_type'], media_info['media_name'], now
            )
        )

        if assigned_mod:
            mod_prof = get_staff_profile(conn, assigned_mod, 'moderator')
            conn.execute(
                "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, is_internal, created_at) "
                "VALUES (?, 0, 'system', 'System', ?, 0, ?)",
                (ticket_id, f"Ticket automatically assigned to {mod_prof['display_name']}.", now + 0.01)
            )
        else:
            conn.execute(
                "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, is_internal, created_at) "
                "VALUES (?, 0, 'system', 'System', ?, 0, ?)",
                (ticket_id, "Ticket created. Waiting for an available moderator or admin.", now + 0.01)
            )

        conn.commit()
        ticket_row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        serialized = serialize_ticket(conn, ticket_row, tg_user['role'])

    safe_subj = html.escape(subject)
    safe_cat = html.escape(category)
    safe_user = html.escape(tg_user['name'])

    if assigned_mod:
        notify_user(
            assigned_mod,
            f"🆕 <b>New Ticket Assigned (#{ticket_id})</b>\n\n"
            f"<b>Category:</b> {safe_cat}\n"
            f"<b>Subject:</b> {safe_subj}\n"
            f"<b>From:</b> {safe_user} (<code>{tg_user['id']}</code>)",
            ticket_id=ticket_id,
            bypass_cooldown=True
        )
    else:
        notify_managers(
            f"🆕 <b>New Unassigned Ticket (#{ticket_id})</b>\n"
            f"<i>No moderators are currently marked available.</i>\n\n"
            f"<b>Category:</b> {safe_cat}\n"
            f"<b>Subject:</b> {safe_subj}\n"
            f"<b>From:</b> {safe_user} (<code>{tg_user['id']}</code>)",
            ticket_id=ticket_id,
            bypass_cooldown=True
        )

    return jsonify({'ticket': serialized}), 201


@app.route('/api/tickets/<int:ticket_id>', methods=['GET'])
@require_telegram_auth
def api_get_ticket(tg_user, ticket_id: int):
    after_id = int(request.args.get('after', '0'))
    with get_db() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Ticket not found.'}), 404
        if not can_view_ticket(ticket, tg_user):
            return jsonify({'error': 'Access denied.'}), 403

        if is_staff_role(tg_user['role']):
            msg_rows = conn.execute(
                "SELECT * FROM messages WHERE ticket_id = ? AND id > ? ORDER BY id ASC",
                (ticket_id, after_id)
            ).fetchall()
        else:
            msg_rows = conn.execute(
                "SELECT * FROM messages WHERE ticket_id = ? AND is_internal = 0 AND id > ? ORDER BY id ASC",
                (ticket_id, after_id)
            ).fetchall()

        return jsonify({
            'ticket': serialize_ticket(conn, ticket, tg_user['role']),
            'messages': [serialize_message(m) for m in msg_rows],
            'can_reply': can_reply_ticket(ticket, tg_user)
        })


@app.route('/api/tickets/<int:ticket_id>/ai_draft', methods=['POST'])
@require_telegram_auth
def api_ai_draft_ticket(tg_user, ticket_id: int):
    """Generates a polite BM or English reply draft for staff without exposing internal notes."""
    if not is_staff_role(tg_user['role']):
        return jsonify({'error': 'Staff only.'}), 403

    data = request.get_json(silent=True) or {}
    intent = (data.get('intent') or 'auto').strip().lower()
    custom_hint = (data.get('custom_hint') or '').strip()[:300]

    with get_db() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Ticket not found.'}), 404
        if not can_view_ticket(ticket, tg_user):
            return jsonify({'error': 'Access denied.'}), 403

        # ONLY read public non-system messages — NEVER send internal staff notes to AI
        pub_msgs = conn.execute(
            "SELECT sender_role, body, media_type FROM messages "
            "WHERE ticket_id = ? AND is_internal = 0 AND sender_role != 'system' "
            "ORDER BY id DESC LIMIT 8",
            (ticket_id,)
        ).fetchall()

    pub_msgs = list(reversed(pub_msgs))
    restr = get_user_restriction_info(int(ticket['user_id']))

    restr_lines = []
    if restr['is_banned']:
        restr_lines.append(f"Permanently BANNED (Reason: {restr['ban_reason']})")
    if restr['is_timed_out']:
        restr_lines.append(f"Currently TIMED OUT ({restr['timeout_remaining']} left — Reason: {restr['timeout_reason']})")
    if not restr_lines:
        restr_lines.append("No active ban or timeout.")

    convo_lines = []
    for m in pub_msgs:
        speaker = "Student" if m['sender_role'] == 'user' else "Staff"
        txt = (m['body'] or '').strip()
        if not txt and m['media_type']:
            txt = f"[Sent {m['media_type']} attachment]"
        if txt:
            convo_lines.append(f"{speaker}: {txt[:500]}")

    intent_instruction = "Write a helpful, polite reply addressing the student's latest message."
    if intent == 'explain_rule':
        intent_instruction = (
            "Politely decline the appeal and clearly explain the relevant rule so the student understands why the action stands."
        )
    elif intent == 'approve':
        intent_instruction = (
            "Politely confirm that their request/appeal has been approved or resolved, and remind them to follow the channel rules going forward."
        )
    elif intent == 'custom' and custom_hint:
        intent_instruction = f"Turn this short staff instruction into a complete, polite response to the student: \"{custom_hint}\""

    system_prompt = (
        "You are a helpful, polite student support moderator for UiTM Tapah Confession Bot (@TapahConfessionBot) and Marketplace Bot (@MarketTapahBot). "
        "Official rules to reference accurately when relevant:\n"
        "- Advertisements, selling, preloved items, food orders, and paid services are strictly banned in the Main Confession channel (1-week timeout penalty) and must be posted in @MarketTapahBot.\n"
        "- Users can end a timeout early by purchasing a 'Clear Timeout' pass for 200 Stars in the Subscription Store, or wait until the timer ends.\n"
        "- To delete a live post, users must forward the actual post from the channel to the bot (typing the word 'delete' triggers a 1-minute timeout).\n"
        "- Subscriptions improve queue speed and media limits and are non-refundable.\n"
        "Language rule: Match the language used by the student (natural, polite Bahasa Melayu if the student wrote in BM, or natural English if in English). "
        "Use clear BM phrasing (e.g., 'menamatkan tempoh timeout lebih awal', never awkward machine translations). "
        "Keep the reply concise (2 to 4 sentences), warm, and ready to send without placeholders."
    )

    user_prompt = (
        f"Ticket Category: {ticket['category']}\n"
        f"Subject: {ticket['subject']}\n"
        f"Student Restriction Status: {'; '.join(restr_lines)}\n\n"
        f"Conversation:\n" + ("\n".join(convo_lines) if convo_lines else "Student opened a ticket without text.") + "\n\n"
        f"Task: {intent_instruction}"
    )

    t0 = time.time()
    try:
        draft = query_ollama_chat(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=False,
            max_tokens=200,
            temperature=0.35,
            high_priority=True
        )
    except Exception as e:
        print(f"AI ticket draft error: {e}", flush=True)
        return jsonify({'error': 'Local AI (Ollama) is currently busy or offline. Please try again in a few seconds.'}), 503

    elapsed = round(time.time() - t0, 1)
    if not draft:
        return jsonify({'error': 'AI returned an empty draft. Please try again.'}), 502

    return jsonify({
        'ok': True,
        'draft': draft,
        'elapsed': elapsed,
        'model': OLLAMA_MODEL
    })


@app.route('/api/tickets/<int:ticket_id>/messages', methods=['POST'])
@require_telegram_auth
def api_post_message(tg_user, ticket_id: int):
    body = (request.form.get('body') or '').strip()[:3000]
    is_internal = (request.form.get('is_internal') == '1') and is_staff_role(tg_user['role'])
    media_file = request.files.get('media')

    if not body and not (media_file and media_file.filename):
        return jsonify({'error': 'Message cannot be empty.'}), 400

    try:
        media_info = save_uploaded_media(media_file)
    except ValueError as ve:
        return jsonify({'error': str(ve)}), 400

    now = time.time()
    with get_db() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Ticket not found.'}), 404
        if not can_reply_ticket(ticket, tg_user):
            return jsonify({'error': 'You cannot reply to this ticket right now.'}), 403

        if ticket['user_id'] == tg_user['id'] and not is_internal:
            sender_role = 'user'
            sender_label = tg_user['name']
        else:
            sender_role = tg_user['role']
            prof = get_staff_profile(conn, tg_user['id'], sender_role)
            sender_label = prof['display_name']
            if ticket['assigned_to'] is None and sender_role == 'moderator':
                conn.execute(
                    "UPDATE tickets SET assigned_to = ?, assigned_role = 'moderator', status = 'assigned' WHERE id = ?",
                    (tg_user['id'], ticket_id)
                )

        cur = conn.execute(
            "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, media_path, media_type, media_name, is_internal, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ticket_id, tg_user['id'], sender_role, sender_label, body,
                media_info['media_path'], media_info['media_type'], media_info['media_name'],
                1 if is_internal else 0, now
            )
        )
        msg_id = cur.lastrowid
        conn.execute("UPDATE tickets SET updated_at = ? WHERE id = ?", (now, ticket_id))
        conn.commit()

        new_msg = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        serialized_msg = serialize_message(new_msg)

    snippet = html.escape(body[:180]) if body else f"[Attached {media_info['media_type']}]"
    safe_subj = html.escape(ticket['subject'])

    if is_internal:
        note_text = (
            f"🔒 <b>Internal Note on Ticket #{ticket_id}</b>\n"
            f"<b>By:</b> {html.escape(sender_label)}\n\n"
            f"{snippet}"
        )
        notify_managers(note_text, ticket_id=ticket_id, exclude_id=tg_user['id'])
        if ticket['assigned_to'] and ticket['assigned_to'] != tg_user['id'] and ticket['assigned_to'] not in get_managers_set():
            notify_user(ticket['assigned_to'], note_text, ticket_id=ticket_id)
    elif sender_role == 'user':
        user_reply_text = (
            f"💬 <b>New Reply on Ticket #{ticket_id}</b>\n"
            f"<b>Subject:</b> {safe_subj}\n"
            f"<b>From:</b> {html.escape(tg_user['name'])}\n\n"
            f"{snippet}"
        )
        if ticket['status'] == 'escalated' or ticket['assigned_role'] in ('owner', 'admin', 'manager') or not ticket['assigned_to']:
            notify_managers(user_reply_text, ticket_id=ticket_id)
        else:
            notify_user(ticket['assigned_to'], user_reply_text, ticket_id=ticket_id)
    else:
        staff_reply_text = (
            f"💬 <b>New Reply on Ticket #{ticket_id}</b>\n"
            f"<b>Subject:</b> {safe_subj}\n"
            f"<b>From:</b> {html.escape(sender_label)}\n\n"
            f"{snippet}"
        )
        notify_user(ticket['user_id'], staff_reply_text, ticket_id=ticket_id)

    return jsonify({'message': serialized_msg}), 201


@app.route('/api/tickets/<int:ticket_id>/escalate', methods=['POST'])
@require_telegram_auth
def api_escalate_ticket(tg_user, ticket_id: int):
    if not is_staff_role(tg_user['role']):
        return jsonify({'error': 'Forbidden'}), 403
    data = request.get_json(silent=True) or {}
    reason = (data.get('reason') or '').strip()[:400]

    now = time.time()
    with get_db() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Ticket not found.'}), 404
        if ticket['status'] == 'closed':
            return jsonify({'error': 'Cannot escalate a closed ticket.'}), 400
        if tg_user['role'] == 'moderator' and ticket['assigned_to'] != tg_user['id']:
            return jsonify({'error': 'You can only escalate tickets assigned to you.'}), 403

        prof = get_staff_profile(conn, tg_user['id'], tg_user['role'])
        conn.execute(
            "UPDATE tickets SET status = 'escalated', updated_at = ? WHERE id = ?",
            (now, ticket_id)
        )
        conn.execute(
            "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, is_internal, created_at) "
            "VALUES (?, 0, 'system', 'System', ?, 0, ?)",
            (ticket_id, f"{prof['display_name']} escalated this ticket to a Manager.", now)
        )
        if reason:
            conn.execute(
                "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, is_internal, created_at) "
                "VALUES (?, ?, ?, ?, ?, 1, ?)",
                (ticket_id, tg_user['id'], tg_user['role'], prof['display_name'], f"Escalation note: {reason}", now + 0.01)
            )
        conn.commit()
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        serialized = serialize_ticket(conn, ticket, tg_user['role'])

    record_staff_action(
        tg_user,
        action_category='ticket',
        action_type='Escalate Ticket',
        target_id=int(ticket['user_id']),
        details=f"Ticket #{ticket_id} ({ticket['subject']})" + (f" — Note: {reason}" if reason else "")
    )

    notify_managers(
        f"🚨 <b>Ticket #{ticket_id} Escalated</b>\n\n"
        f"<b>Subject:</b> {html.escape(ticket['subject'])}\n"
        f"<b>Escalated By:</b> {html.escape(prof['display_name'])}\n"
        + (f"<b>Note:</b> {html.escape(reason)}" if reason else ""),
        ticket_id=ticket_id,
        bypass_cooldown=True
    )
    notify_user(
        ticket['user_id'],
        f"⬆️ <b>Ticket #{ticket_id} Update</b>\nYour ticket has been escalated to a Manager for further review.",
        ticket_id=ticket_id,
        bypass_cooldown=True
    )
    return jsonify({'ticket': serialized})


@app.route('/api/tickets/<int:ticket_id>/takeover', methods=['POST'])
@require_telegram_auth
def api_takeover_ticket(tg_user, ticket_id: int):
    if not is_admin_or_owner_role(tg_user['role']):
        return jsonify({'error': 'Only Admins or Owner can take over tickets.'}), 403

    now = time.time()
    with get_db() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Ticket not found.'}), 404
        if ticket['status'] == 'closed':
            return jsonify({'error': 'Reopen the ticket before taking over.'}), 400

        prev_mod = ticket['assigned_to']
        mgr_prof = get_staff_profile(conn, tg_user['id'], tg_user['role'])

        conn.execute(
            "UPDATE tickets SET assigned_to = ?, assigned_role = ?, status = 'assigned', updated_at = ? WHERE id = ?",
            (tg_user['id'], tg_user['role'], now, ticket_id)
        )
        conn.execute(
            "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, is_internal, created_at) "
            "VALUES (?, 0, 'system', 'System', ?, 0, ?)",
            (ticket_id, f"{mgr_prof['display_name']} has taken over this ticket.", now)
        )
        conn.commit()
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        serialized = serialize_ticket(conn, ticket, tg_user['role'])

    record_staff_action(
        tg_user,
        action_category='ticket',
        action_type='Takeover Ticket',
        target_id=int(ticket['user_id']),
        details=f"Took over Ticket #{ticket_id} ({ticket['subject']})"
    )

    notify_user(
        ticket['user_id'],
        f"⚡ <b>Ticket #{ticket_id} Update</b>\nA Manager ({html.escape(mgr_prof['display_name'])}) has taken over your ticket.",
        ticket_id=ticket_id,
        bypass_cooldown=True
    )
    if prev_mod and prev_mod != tg_user['id'] and prev_mod not in get_managers_set():
        notify_user(
            prev_mod,
            f"ℹ️ <b>Ticket #{ticket_id} Taken Over</b>\nA Manager has taken over Ticket #{ticket_id}. It is now read-only for moderators.",
            ticket_id=ticket_id,
            bypass_cooldown=True
        )
    return jsonify({'ticket': serialized})


@app.route('/api/tickets/<int:ticket_id>/close', methods=['POST'])
@require_telegram_auth
def api_close_ticket(tg_user, ticket_id: int):
    if not is_staff_role(tg_user['role']):
        return jsonify({'error': 'Only staff can close tickets.'}), 403

    now = time.time()
    with get_db() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Ticket not found.'}), 404
        if ticket['status'] == 'closed':
            return jsonify({'error': 'Ticket is already closed.'}), 400
        if tg_user['role'] == 'moderator' and (ticket['assigned_role'] in ('owner', 'admin', 'manager') or ticket['assigned_to'] != tg_user['id']):
            return jsonify({'error': 'You cannot close this ticket.'}), 403

        prof = get_staff_profile(conn, tg_user['id'], tg_user['role'])
        conn.execute(
            "UPDATE tickets SET status = 'closed', closed_at = ?, closed_by = ?, updated_at = ? WHERE id = ?",
            (now, tg_user['id'], now, ticket_id)
        )
        conn.execute(
            "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, is_internal, created_at) "
            "VALUES (?, 0, 'system', 'System', ?, 0, ?)",
            (ticket_id, f"Ticket marked as closed by {prof['display_name']}.", now)
        )
        conn.commit()
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        serialized = serialize_ticket(conn, ticket, tg_user['role'])

    record_staff_action(
        tg_user,
        action_category='ticket',
        action_type='Close Ticket',
        target_id=int(ticket['user_id']),
        details=f"Closed Ticket #{ticket_id} ({ticket['subject']})"
    )

    notify_user(
        ticket['user_id'],
        f"✅ <b>Ticket #{ticket_id} Closed</b>\n\n"
        f"<b>Subject:</b> {html.escape(ticket['subject'])}\n"
        f"Closed by {html.escape(prof['display_name'])}. You can still view the chat history inside the Mini App.",
        ticket_id=ticket_id,
        bypass_cooldown=True
    )
    return jsonify({'ticket': serialized})


@app.route('/api/tickets/<int:ticket_id>/reopen', methods=['POST'])
@require_telegram_auth
def api_reopen_ticket(tg_user, ticket_id: int):
    if not is_admin_or_owner_role(tg_user['role']):
        return jsonify({'error': 'Only Admins or Owner can reopen tickets.'}), 403

    now = time.time()
    with get_db() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Ticket not found.'}), 404

        prof = get_staff_profile(conn, tg_user['id'], tg_user['role'])
        new_status = 'assigned' if ticket['assigned_to'] else 'open'
        conn.execute(
            "UPDATE tickets SET status = ?, closed_at = NULL, closed_by = NULL, updated_at = ? WHERE id = ?",
            (new_status, now, ticket_id)
        )
        conn.execute(
            "INSERT INTO messages (ticket_id, sender_id, sender_role, sender_label, body, is_internal, created_at) "
            "VALUES (?, 0, 'system', 'System', ?, 0, ?)",
            (ticket_id, f"Ticket reopened by {prof['display_name']}.", now)
        )
        conn.commit()
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        serialized = serialize_ticket(conn, ticket, tg_user['role'])

    record_staff_action(
        tg_user,
        action_category='ticket',
        action_type='Reopen Ticket',
        target_id=int(ticket['user_id']),
        details=f"Reopened Ticket #{ticket_id} ({ticket['subject']})"
    )

    notify_user(
        ticket['user_id'],
        f"🔄 <b>Ticket #{ticket_id} Reopened</b>\nA Manager has reopened your ticket so you can continue the conversation.",
        ticket_id=ticket_id,
        bypass_cooldown=True
    )
    return jsonify({'ticket': serialized})


# ==========================================
# SEPARATE POST LOGS (DEFAULT LAST 24 HOURS, AI FLAGGING) & COMBO PUNISH API
# ==========================================

@app.route('/api/logs', methods=['GET'])
@require_telegram_auth
def api_list_post_logs(tg_user):
    role = tg_user['role']
    if not is_staff_role(role):
        return jsonify({'error': 'Staff only.'}), 403

    channel = (request.args.get('channel') or 'main').strip().lower()
    if channel not in ('main', 'market'):
        channel = 'main'
    search = (request.args.get('q') or '').strip().lower()
    ai_only = request.args.get('ai_only') == '1'

    # Default to previous 24 hours; pass hours=0 for All Time
    try:
        hours = int(request.args.get('hours', '24'))
    except ValueError:
        hours = 24
    if hours < 0:
        hours = 0

    default_limit = 500 if hours > 0 else 150
    try:
        limit = min(max(int(request.args.get('limit', str(default_limit))), 1), 500)
    except ValueError:
        limit = default_limit

    watched_ids = load_id_file('watched_users.txt') if is_owner_role(role) else set()
    owner_view = is_owner_role(role)

    cutoff_ts = (time.time() - (hours * 3600)) if hours > 0 else 0

    sql = "SELECT * FROM post_logs WHERE channel_type = ?"
    params: List[Any] = [channel]
    if hours > 0:
        sql += " AND created_at >= ?"
        params.append(cutoff_ts)
    if ai_only:
        sql += " AND ai_verdict IN ('ad', 'maybe') AND action_taken IS NULL"
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit * 2 if search else limit)

    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
        if hours > 0:
            ai_flagged_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM post_logs WHERE channel_type = ? AND ai_verdict IN ('ad', 'maybe') AND action_taken IS NULL AND created_at >= ?",
                (channel, cutoff_ts)
            ).fetchone()['cnt']
        else:
            ai_flagged_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM post_logs WHERE channel_type = ? AND ai_verdict IN ('ad', 'maybe') AND action_taken IS NULL",
                (channel,)
            ).fetchone()['cnt']
        ai_enabled = get_app_setting(conn, 'ai_ad_scan_enabled', '1') == '1'

    logs = []
    for r in rows:
        uid = int(r['user_id'])
        content = r['content'] or ''
        tier_code = (r['user_tier'] or 'b').lower()
        tier_info = TIER_META.get(tier_code, TIER_META['b'])

        if search:
            if owner_view:
                haystack = f"{uid} {r['user_name']} {r['username'] or ''} {content} {r['message_id']} {r['ai_reason'] or ''}".lower()
            else:
                haystack = f"{uid} {content} {r['message_id']} {r['ai_reason'] or ''}".lower()
            if search not in haystack:
                continue

        entry: Dict[str, Any] = {
            'id': r['id'],
            'channel_type': r['channel_type'],
            'message_id': r['message_id'],
            'user_id': uid,
            'user_tier': tier_code,
            'tier_name': tier_info['name'],
            'tier_code': tier_info['code'],
            'is_partner': bool(r['is_partner']) or (tier_code == 'p'),
            'content_type': r['content_type'],
            'content': content,
            'photo_url': tg_photo_url_for(r['channel_type'], r['photo_file_id']) if r['photo_file_id'] else None,
            'created_at': r['created_at'],
            'actioned_by': r['actioned_by'],
            'actioned_by_name': r['actioned_by_name'],
            'action_taken': r['action_taken'],
            'actioned_at': r['actioned_at'],
            'ai_verdict': r['ai_verdict'],
            'ai_confidence': r['ai_confidence'],
            'ai_reason': r['ai_reason'],
            'user_name': r['user_name'] if owner_view else None,
            'username': (r['username'] or '') if owner_view else None,
            'is_watched': (uid in watched_ids) if owner_view else False
        }
        logs.append(entry)
        if len(logs) >= limit:
            break

    main_queue_count = len(load_json_list_file('persistent_queue_main.json')) if is_admin_or_owner_role(role) else None

    return jsonify({
        'logs': logs,
        'channel': channel,
        'hours': hours,
        'count': len(logs),
        'ai_flagged_count': ai_flagged_count,
        'ai_enabled': ai_enabled,
        'main_queue_count': main_queue_count
    })


@app.route('/api/logs/<int:log_id>/dismiss_ai', methods=['POST'])
@require_telegram_auth
def api_dismiss_ai_flag(tg_user, log_id: int):
    if not is_staff_role(tg_user['role']):
        return jsonify({'error': 'Staff only.'}), 403

    with get_db() as conn:
        row = conn.execute("SELECT id, user_id, message_id FROM post_logs WHERE id = ?", (log_id,)).fetchone()
        if not row:
            return jsonify({'error': 'Log entry not found.'}), 404

        prof = get_staff_profile(conn, tg_user['id'], tg_user['role'])
        staff_name = prof['display_name']
        conn.execute(
            "UPDATE post_logs SET ai_verdict = 'dismissed', ai_reason = ?, ai_checked_at = ?, ai_exclude_example = 0 WHERE id = ?",
            (f"Dismissed by {staff_name}", time.time(), log_id)
        )
        conn.commit()

    record_staff_action(
        tg_user,
        action_category='other',
        action_type='Dismiss AI Flag',
        target_id=int(row['user_id']),
        channel_type='main',
        details=f"Dismissed AI ad flag on Msg #{row['message_id']} (added to AI learning)"
    )
    return jsonify({'ok': True, 'log_id': log_id})


@app.route('/api/logs/<int:log_id>/combo_punish', methods=['POST'])
@require_telegram_auth
def api_combo_punish(tg_user, log_id: int):
    if not is_staff_role(tg_user['role']):
        return jsonify({'error': 'Staff only.'}), 403

    with get_db() as conn:
        log_row = conn.execute("SELECT * FROM post_logs WHERE id = ?", (log_id,)).fetchone()
        if not log_row:
            return jsonify({'error': 'Log entry not found.'}), 404

        if log_row['action_taken']:
            return jsonify({'error': f"Already handled by {log_row['actioned_by_name'] or 'staff'}."}), 400

        channel_type = log_row['channel_type']
        is_partner_post = bool(log_row['is_partner']) or str(log_row['user_tier']).lower() == 'p'
        if channel_type == 'main' and is_partner_post:
            return jsonify({'error': 'Action blocked: Verified Partners are allowed to advertise in the Main Channel.'}), 400

        target_uid = int(log_row['user_id'])
        if get_user_role(target_uid) != 'user':
            return jsonify({'error': 'Cannot timeout a staff member.'}), 400

        staff_prof = get_staff_profile(conn, tg_user['id'], tg_user['role'])
        staff_name = staff_prof['display_name']

        deleted_ok = delete_telegram_channel_message(channel_type, log_row['channel_id'], int(log_row['message_id']))

        minutes = 10080
        reason = (
            "Posted ad in Confession channel"
            if channel_type == 'main'
            else "Posted confession in Ad channel"
        )
        now = time.time()
        expiry = now + (minutes * 60)
        timeouts = load_timeouts()
        timeouts[target_uid] = {'expiry': expiry, 'reason': reason}
        save_timeouts(timeouts)

        cleared_count = clear_user_pending_queues(target_uid)

        action_label = "Deleted + 1-Week Timeout" if deleted_ok else "1-Week Timeout (Post already deleted)"
        conn.execute(
            "UPDATE post_logs SET actioned_by = ?, actioned_by_name = ?, action_taken = ?, actioned_at = ?, ai_exclude_example = 0 WHERE id = ?",
            (tg_user['id'], staff_name, action_label, now, log_id)
        )
        conn.commit()

    duration_str = format_duration(minutes * 60)

    raw_content = (log_row['content'] or '').strip()
    if not raw_content and str(log_row['content_type'] or '') == 'Photo':
        raw_content = "[Photo post with no caption]"
    content_preview = (raw_content[:500] + "...") if len(raw_content) > 500 else raw_content

    details_text = (
        f"{reason} (Msg #{log_row['message_id']} "
        f"{'deleted' if deleted_ok else 'already gone'}, cleared {cleared_count} queued)"
    )
    if content_preview:
        details_text += f"\nDeleted Content:\n{content_preview}"

    record_staff_action(
        tg_user,
        action_category='combo',
        action_type='Delete + 1-Week Timeout',
        target_id=target_uid,
        channel_type=channel_type,
        duration=duration_str,
        details=details_text
    )

    notify_user(
        target_uid,
        f"📢 <b>Timeout Notice</b>\n"
        f"Your post was removed and you have been timed out for <b>{duration_str}</b>.\n"
        f"<b>Reason:</b> {html.escape(reason)}\n\n"
        f"💡 <i>Tip: You can instantly lift this timeout by purchasing a 'Clear Timeout' pass for 200 Stars in our store: {SUB_BOT_URL}</i>\n"
        f"🎫 <i>If you believe this was a mistake, tap the button below or send /ticket to submit an appeal.</i>",
        bypass_cooldown=True,
        include_ticket_btn=True
    )

    log_dashboard_action(
        "Combo Delete + Timeout",
        tg_user,
        target_uid,
        f"{reason} (Msg #{log_row['message_id']} {'deleted' if deleted_ok else 'not found'}, cleared {cleared_count} queued)",
        duration_str
    )

    return jsonify({
        'ok': True,
        'deleted': deleted_ok,
        'cleared_queue': cleared_count,
        'action_taken': action_label,
        'actioned_by_name': staff_name,
        'actioned_at': now
    })


# ==========================================
# MODERATION TAB API (TIMEOUTS, BANS, BANNED WORDS)
# ==========================================

@app.route('/api/mod/timeouts', methods=['GET'])
@require_telegram_auth
def api_list_timeouts(tg_user):
    role = tg_user['role']
    if not is_staff_role(role):
        return jsonify({'error': 'Staff only.'}), 403

    owner_view = is_owner_role(role)
    timeouts = load_timeouts()
    now = time.time()

    with get_db() as conn:
        dir_map = get_directory_map(conn) if owner_view else {}

    missing_uids: List[int] = []
    items = []
    for uid, data in sorted(timeouts.items(), key=lambda x: float(x[1]['expiry'])):
        rem = float(data['expiry']) - now
        if rem <= 0:
            continue
        info = dir_map.get(uid, {}) if owner_view else {}
        if owner_view and not (info.get('user_name') or info.get('username')):
            missing_uids.append(uid)
        items.append({
            'user_id': uid,
            'user_name': (info.get('user_name') or '') if owner_view else None,
            'username': (info.get('username') or '') if owner_view else None,
            'expiry': float(data['expiry']),
            'remaining_str': format_duration(rem),
            'reason': str(data['reason'])
        })

    if owner_view and missing_uids:
        queue_identity_lookups(missing_uids)

    return jsonify({'timeouts': items})


@app.route('/api/mod/timeouts', methods=['POST'])
@require_telegram_auth
def api_add_timeout(tg_user):
    if not is_staff_role(tg_user['role']):
        return jsonify({'error': 'Staff only.'}), 403

    data = request.get_json(silent=True) or {}
    try:
        target_uid = int(data.get('user_id'))
        minutes = int(data.get('minutes'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Valid User ID and Minutes are required.'}), 400

    if minutes <= 0:
        return jsonify({'error': 'Minutes must be greater than 0.'}), 400
    if get_user_role(target_uid) != 'user':
        return jsonify({'error': 'Cannot timeout a staff member.'}), 400

    reason = (data.get('reason') or 'No reason provided.').strip()[:300]
    expiry = time.time() + (minutes * 60)

    timeouts = load_timeouts()
    timeouts[target_uid] = {'expiry': expiry, 'reason': reason}
    save_timeouts(timeouts)
    cleared = clear_user_pending_queues(target_uid)
    queue_identity_lookups([target_uid])

    duration_str = format_duration(minutes * 60)
    record_staff_action(
        tg_user,
        action_category='timeout',
        action_type='Timeout',
        target_id=target_uid,
        duration=duration_str,
        details=f"{reason} (Cleared {cleared} queued)"
    )

    notify_user(
        target_uid,
        f"📢 <b>Timeout Notice</b>\n"
        f"You have been timed out for <b>{duration_str}</b>.\n"
        f"<b>Reason:</b> {html.escape(reason)}\n\n"
        f"💡 <i>Tip: You can instantly lift this timeout by purchasing a 'Clear Timeout' pass for 200 Stars in our store: {SUB_BOT_URL}</i>\n"
        f"🎫 <i>If you believe this was a mistake, tap the button below or send /ticket to submit an appeal.</i>",
        bypass_cooldown=True,
        include_ticket_btn=True
    )
    log_dashboard_action("Timeout", tg_user, target_uid, f"{reason} (Cleared {cleared} queued)", duration_str)
    return jsonify({'ok': True, 'user_id': target_uid, 'duration': duration_str})


@app.route('/api/mod/timeouts/<int:target_id>', methods=['DELETE'])
@require_telegram_auth
def api_lift_timeout(tg_user, target_id: int):
    if not is_staff_role(tg_user['role']):
        return jsonify({'error': 'Staff only.'}), 403

    timeouts = load_timeouts()
    if target_id not in timeouts:
        return jsonify({'error': 'User does not have an active timeout.'}), 404

    del timeouts[target_id]
    save_timeouts(timeouts)

    record_staff_action(
        tg_user,
        action_category='timeout',
        action_type='Remove Timeout',
        target_id=target_id,
        details='Timeout lifted early via dashboard'
    )

    notify_user(
        target_id,
        "✅ <b>Timeout Lifted</b>\nYour timeout has been removed early by staff. You may post again.",
        bypass_cooldown=True
    )
    log_dashboard_action("Remove Timeout", tg_user, target_id, "Timeout lifted via dashboard")
    return jsonify({'ok': True, 'user_id': target_id})


@app.route('/api/mod/bans', methods=['GET'])
@require_telegram_auth
def api_list_bans(tg_user):
    role = tg_user['role']
    if not is_admin_or_owner_role(role):
        return jsonify({'error': 'Admins or Owner only.'}), 403

    owner_view = is_owner_role(role)
    banned = load_banned_users()

    with get_db() as conn:
        dir_map = get_directory_map(conn) if owner_view else {}

    missing_uids: List[int] = []
    items = []
    for uid, reason in sorted(banned.items()):
        info = dir_map.get(uid, {}) if owner_view else {}
        if owner_view and not (info.get('user_name') or info.get('username')):
            missing_uids.append(uid)
        items.append({
            'user_id': uid,
            'user_name': (info.get('user_name') or '') if owner_view else None,
            'username': (info.get('username') or '') if owner_view else None,
            'reason': reason
        })

    if owner_view and missing_uids:
        queue_identity_lookups(missing_uids)

    return jsonify({'bans': items})


@app.route('/api/mod/bans', methods=['POST'])
@require_telegram_auth
def api_ban_user(tg_user):
    if not is_admin_or_owner_role(tg_user['role']):
        return jsonify({'error': 'Admins or Owner only.'}), 403

    data = request.get_json(silent=True) or {}
    try:
        target_uid = int(data.get('user_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Valid User ID is required.'}), 400

    if get_user_role(target_uid) != 'user':
        return jsonify({'error': 'Cannot ban a staff member.'}), 400

    reason = (data.get('reason') or 'No reason provided.').strip()[:300]
    banned = load_banned_users()
    banned[target_uid] = reason
    save_banned_users(banned)
    cleared = clear_user_pending_queues(target_uid)
    queue_identity_lookups([target_uid])

    record_staff_action(
        tg_user,
        action_category='ban',
        action_type='Ban',
        target_id=target_uid,
        details=f"{reason} (Cleared {cleared} queued)"
    )

    notify_user(
        target_uid,
        f"🚫 <b>Permanent Ban Notice</b>\n"
        f"You have been permanently banned.\n"
        f"<b>Reason:</b> {html.escape(reason)}\n\n"
        f"🎫 <i>If you want to submit an appeal, tap the button below or send /ticket.</i>",
        bypass_cooldown=True,
        include_ticket_btn=True
    )
    log_dashboard_action("Ban", tg_user, target_uid, f"{reason} (Cleared {cleared} queued)")
    return jsonify({'ok': True, 'user_id': target_uid})


@app.route('/api/mod/bans/<int:target_id>', methods=['DELETE'])
@require_telegram_auth
def api_unban_user(tg_user, target_id: int):
    if not is_admin_or_owner_role(tg_user['role']):
        return jsonify({'error': 'Admins or Owner only.'}), 403

    banned = load_banned_users()
    if target_id not in banned:
        return jsonify({'error': 'User is not banned.'}), 404

    del banned[target_id]
    save_banned_users(banned)

    record_staff_action(
        tg_user,
        action_category='ban',
        action_type='Unban',
        target_id=target_id,
        details='Ban lifted via dashboard'
    )

    notify_user(
        target_id,
        "✅ <b>Ban Lifted</b>\nYour ban has been lifted by an administrator.",
        bypass_cooldown=True
    )
    log_dashboard_action("Unban", tg_user, target_id, "Ban lifted via dashboard")
    return jsonify({'ok': True, 'user_id': target_id})


@app.route('/api/mod/words', methods=['GET'])
@require_telegram_auth
def api_list_words(tg_user):
    if not is_admin_or_owner_role(tg_user['role']):
        return jsonify({'error': 'Admins or Owner only.'}), 403
    return jsonify({'words': sorted(load_banned_words())})


@app.route('/api/mod/words', methods=['POST'])
@require_telegram_auth
def api_add_word(tg_user):
    if not is_admin_or_owner_role(tg_user['role']):
        return jsonify({'error': 'Admins or Owner only.'}), 403
    data = request.get_json(silent=True) or {}
    word = (data.get('word') or '').strip().lower()
    if not word:
        return jsonify({'error': 'Please enter a word.'}), 400
    words = load_banned_words()
    words.add(word)
    save_banned_words(words)

    record_staff_action(
        tg_user,
        action_category='word',
        action_type='Add Banned Word',
        details=f"Added banned word: {word}"
    )
    return jsonify({'ok': True, 'words': sorted(words)})


@app.route('/api/mod/words', methods=['DELETE'])
@require_telegram_auth
def api_remove_word(tg_user):
    if not is_admin_or_owner_role(tg_user['role']):
        return jsonify({'error': 'Admins or Owner only.'}), 403
    data = request.get_json(silent=True) or {}
    word = (data.get('word') or '').strip().lower()
    if not word:
        return jsonify({'error': 'Word is required.'}), 400
    words = load_banned_words()
    words.discard(word)
    save_banned_words(words)

    record_staff_action(
        tg_user,
        action_category='word',
        action_type='Remove Banned Word',
        details=f"Removed banned word: {word}"
    )
    return jsonify({'ok': True, 'words': sorted(words)})


# ==========================================
# OWNER-ONLY: ACTIVE SUBSCRIBERS MANAGEMENT
# ==========================================

@app.route('/api/owner/subscribers', methods=['GET'])
@require_telegram_auth
def api_list_subscribers(tg_user):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    with get_db() as conn:
        ordered, missing_uids = collect_active_subscribers(conn)

    if missing_uids:
        queue_identity_lookups(missing_uids)

    return jsonify({'subscribers': ordered})


@app.route('/api/owner/subscribers', methods=['POST'])
@require_telegram_auth
def api_grant_subscriber(tg_user):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    data = request.get_json(silent=True) or {}
    try:
        target_uid = int(data.get('user_id'))
        days = int(data.get('days'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Valid User ID and Days are required.'}), 400

    tier_code = (data.get('tier') or '').strip().lower()
    if tier_code == 'partner':
        tier_code = 'p'
    if tier_code not in TIER_META or tier_code == 'b':
        return jsonify({'error': 'Invalid tier code. Choose b+, a, s, c+, c, or p.'}), 400
    if days <= 0:
        return jsonify({'error': 'Days must be greater than 0.'}), 400

    now = time.time()
    expiry = now + (days * 86400)
    method = 'Partner' if tier_code == 'p' else 'Gift'
    t_meta = TIER_META[tier_code]

    sync_active_subscriptions_txt(target_uid, tier_code, expiry)
    with get_db() as conn:
        dir_map = get_directory_map(conn)
        info = dir_map.get(target_uid, {})
        u_name = info.get('user_name') or ''
        u_handle = info.get('username') or ''
        conn.execute(
            "INSERT INTO subscriptions (user_id, user_name, username, tier, method, duration_days, started_at, expiry) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name ELSE subscriptions.user_name END, "
            "username = CASE WHEN excluded.username != '' THEN excluded.username ELSE subscriptions.username END, "
            "tier = excluded.tier, method = excluded.method, duration_days = excluded.duration_days, "
            "started_at = excluded.started_at, expiry = excluded.expiry",
            (target_uid, u_name, u_handle, tier_code, method, days, now, expiry)
        )
        conn.commit()

    if not (u_name or u_handle):
        queue_identity_lookups([target_uid])

    record_staff_action(
        tg_user,
        action_category='subscription',
        action_type='Grant Subscription',
        target_id=target_uid,
        duration=f"{days} days",
        details=f"Granted {t_meta['name']} ({method})"
    )

    if tier_code == 'p':
        notify_user(
            target_uid,
            f"🤝 <b>Partner Access Activated!</b>\nThe Developer has granted you <b>Partner</b> access for {days} days. "
            f"You can advertise directly in the Main Channel with instant posting and unlimited media.",
            bypass_cooldown=True
        )
    else:
        notify_user(
            target_uid,
            f"🎁 <b>You've received a gift!</b>\nThe Developer has granted you <b>{t_meta['name']} ({t_meta['code']})</b> access for {days} days.",
            bypass_cooldown=True
        )

    log_dashboard_action("Grant Subscription", tg_user, target_uid, f"Granted {t_meta['name']} ({method})", f"{days} days")
    return jsonify({'ok': True, 'user_id': target_uid, 'tier': tier_code, 'expiry': expiry})


@app.route('/api/owner/subscribers/<int:target_id>/extend', methods=['POST'])
@require_telegram_auth
def api_extend_subscriber(tg_user, target_id: int):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    data = request.get_json(silent=True) or {}
    try:
        add_days = int(data.get('days'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Valid number of days is required.'}), 400
    if add_days <= 0:
        return jsonify({'error': 'Days to add must be greater than 0.'}), 400

    now = time.time()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM subscriptions WHERE user_id = ?", (target_id,)).fetchone()
        dir_map = get_directory_map(conn)
        info = dir_map.get(target_id, {})
        u_name = (row['user_name'] if row and row['user_name'] else (info.get('user_name') or ''))
        u_handle = (row['username'] if row and row['username'] else (info.get('username') or ''))

        tier_code = None
        method = 'Legacy'
        started_at = now
        cur_duration = 0
        cur_expiry = now

        if row and float(row['expiry']) > now:
            tier_code = row['tier']
            method = row['method']
            started_at = float(row['started_at'])
            cur_duration = int(row['duration_days'])
            cur_expiry = float(row['expiry'])
        else:
            sub_txt_path = os.path.join(SCRIPT_DIR, 'active_subscriptions.txt')
            if os.path.exists(sub_txt_path):
                with open(sub_txt_path, 'r', encoding='utf-8') as f:
                    for line in f:
                        try:
                            parts = line.strip().split(',')
                            if len(parts) >= 3 and parts[0].strip().isdigit() and int(parts[0].strip()) == target_id and float(parts[2].strip()) > now:
                                tier_code = parts[1].strip().lower()
                                if tier_code == 'partner':
                                    tier_code = 'p'
                                cur_expiry = float(parts[2].strip())
                                cur_duration = max(1, int((cur_expiry - now) // 86400))
                                method = 'Partner' if tier_code == 'p' else 'Legacy'
                        except Exception:
                            continue

        if not tier_code:
            return jsonify({'error': 'No active subscription found for this user.'}), 404

        new_expiry = cur_expiry + (add_days * 86400)
        new_duration = cur_duration + add_days

        conn.execute(
            "INSERT INTO subscriptions (user_id, user_name, username, tier, method, duration_days, started_at, expiry) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "user_name = excluded.user_name, username = excluded.username, tier = excluded.tier, "
            "method = excluded.method, duration_days = excluded.duration_days, started_at = excluded.started_at, expiry = excluded.expiry",
            (target_id, u_name, u_handle, tier_code, method, new_duration, started_at, new_expiry)
        )
        conn.commit()

    sync_active_subscriptions_txt(target_id, tier_code, new_expiry)
    t_meta = TIER_META.get(tier_code, {'name': tier_code.upper(), 'code': tier_code.upper()})
    expiry_str = datetime.datetime.fromtimestamp(new_expiry, TIMEZONE).strftime('%Y-%m-%d %I:%M %p')

    record_staff_action(
        tg_user,
        action_category='subscription',
        action_type='Extend Subscription',
        target_id=target_id,
        duration=f"+{add_days} days",
        details=f"Extended {t_meta['name']} by {add_days} days"
    )

    notify_user(
        target_id,
        f"➕ <b>Subscription Extended!</b>\nYour <b>{t_meta['name']} ({t_meta['code']})</b> access has been extended by <b>{add_days} days</b>.\n"
        f"📅 <b>New Expiry:</b> {expiry_str}",
        bypass_cooldown=True
    )
    log_dashboard_action("Extend Subscription", tg_user, target_id, f"Extended {t_meta['name']} by {add_days} days", f"+{add_days} days")
    return jsonify({'ok': True, 'user_id': target_id, 'new_expiry': new_expiry})


@app.route('/api/owner/subscribers/<int:target_id>', methods=['DELETE'])
@require_telegram_auth
def api_revoke_subscriber(tg_user, target_id: int):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    data = request.get_json(silent=True) or {}
    reason = (data.get('reason') or 'Revoked by Developer').strip()[:300]

    sync_active_subscriptions_txt(target_id, None, None)
    with get_db() as conn:
        conn.execute("DELETE FROM subscriptions WHERE user_id = ?", (target_id,))
        conn.commit()

    record_staff_action(
        tg_user,
        action_category='subscription',
        action_type='Revoke Subscription',
        target_id=target_id,
        details=reason
    )

    notify_user(
        target_id,
        f"⚠️ <b>Subscription Revoked</b>\nYour subscription has been revoked by the Developer.\n<b>Reason:</b> {html.escape(reason)}",
        bypass_cooldown=True
    )
    log_dashboard_action("Revoke Subscription", tg_user, target_id, reason)
    return jsonify({'ok': True, 'user_id': target_id})


# ==========================================
# OWNER-ONLY: SILENT WATCHLIST MANAGEMENT
# ==========================================

@app.route('/api/owner/watchlist', methods=['GET'])
@require_telegram_auth
def api_list_watchlist(tg_user):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    watched = sorted(load_id_file('watched_users.txt'))
    with get_db() as conn:
        dir_map = get_directory_map(conn)

    missing_uids: List[int] = []
    items = []
    for uid in watched:
        info = dir_map.get(uid, {})
        if not (info.get('user_name') or info.get('username')):
            missing_uids.append(uid)
        items.append({
            'user_id': uid,
            'user_name': info.get('user_name') or '',
            'username': info.get('username') or ''
        })

    if missing_uids:
        queue_identity_lookups(missing_uids)

    return jsonify({'watchlist': items})


@app.route('/api/owner/watchlist/<int:target_id>', methods=['POST'])
@require_telegram_auth
def api_watch_user(tg_user, target_id: int):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403
    watched = load_id_file('watched_users.txt')
    watched.add(target_id)
    save_id_file('watched_users.txt', watched)
    queue_identity_lookups([target_id])
    return jsonify({'ok': True, 'user_id': target_id, 'is_watched': True})


@app.route('/api/owner/watchlist/<int:target_id>', methods=['DELETE'])
@require_telegram_auth
def api_unwatch_user(tg_user, target_id: int):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403
    watched = load_id_file('watched_users.txt')
    watched.discard(target_id)
    save_id_file('watched_users.txt', watched)
    return jsonify({'ok': True, 'user_id': target_id, 'is_watched': False})


# ==========================================
# OWNER-ONLY: TEAM PROFILES & STAFF ACTIONS AUDIT
# ==========================================

@app.route('/api/manager/staff', methods=['GET'])
@require_telegram_auth
def api_list_staff(tg_user):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    staff_list: List[Dict[str, Any]] = []
    missing_uids: List[int] = []

    with get_db() as conn:
        dir_map = get_directory_map(conn)

        open_counts: Dict[int, int] = {}
        for c_row in conn.execute(
            "SELECT assigned_to, COUNT(*) AS cnt FROM tickets WHERE assigned_to IS NOT NULL AND status != 'closed' GROUP BY assigned_to"
        ).fetchall():
            open_counts[int(c_row['assigned_to'])] = int(c_row['cnt'])

        # Owner first
        owner_prof = get_staff_profile(conn, OWNER_ID, 'owner')
        owner_info = dir_map.get(OWNER_ID, {})
        if not (owner_info.get('user_name') or owner_info.get('username')):
            missing_uids.append(OWNER_ID)
        staff_list.append({
            'user_id': OWNER_ID,
            'role': 'owner',
            'real_name': owner_info.get('user_name') or '',
            'username': owner_info.get('username') or '',
            'display_name': owner_prof['display_name'],
            'is_available': bool(owner_prof['is_available']),
            'open_tickets': open_counts.get(OWNER_ID, 0)
        })

        # Admins
        for uid in sorted(get_admins_only()):
            prof = get_staff_profile(conn, uid, 'admin')
            info = dir_map.get(uid, {})
            if not (info.get('user_name') or info.get('username')):
                missing_uids.append(uid)
            staff_list.append({
                'user_id': uid,
                'role': 'admin',
                'real_name': info.get('user_name') or '',
                'username': info.get('username') or '',
                'display_name': prof['display_name'],
                'is_available': bool(prof['is_available']),
                'open_tickets': open_counts.get(uid, 0)
            })

        # Moderators
        for uid in sorted(get_moderators_only()):
            prof = get_staff_profile(conn, uid, 'moderator')
            info = dir_map.get(uid, {})
            if not (info.get('user_name') or info.get('username')):
                missing_uids.append(uid)
            staff_list.append({
                'user_id': uid,
                'role': 'moderator',
                'real_name': info.get('user_name') or '',
                'username': info.get('username') or '',
                'display_name': prof['display_name'],
                'is_available': bool(prof['is_available']),
                'open_tickets': open_counts.get(uid, 0)
            })

    if missing_uids:
        queue_identity_lookups(missing_uids)

    return jsonify({'staff': staff_list})


@app.route('/api/manager/staff/<int:target_id>', methods=['POST'])
@require_telegram_auth
def api_update_staff(tg_user, target_id: int):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    target_role = get_user_role(target_id)
    if target_role == 'user':
        return jsonify({'error': 'Target user is not a staff member.'}), 400

    data = request.get_json(silent=True) or {}
    display_name = (data.get('display_name') or '').strip()[:40]
    if not display_name:
        return jsonify({'error': 'Display name cannot be empty.'}), 400
    is_avail = 1 if data.get('is_available', True) else 0

    with get_db() as conn:
        conn.execute(
            "INSERT INTO staff_profiles (user_id, display_name, is_available, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET display_name = excluded.display_name, is_available = excluded.is_available, updated_at = excluded.updated_at",
            (target_id, display_name, is_avail, time.time())
        )
        conn.commit()

    return jsonify({'ok': True, 'user_id': target_id, 'display_name': display_name, 'is_available': bool(is_avail)})


@app.route('/api/owner/staff_actions', methods=['GET'])
@require_telegram_auth
def api_list_staff_actions(tg_user):
    if not is_owner_role(tg_user['role']):
        return jsonify({'error': 'Owner only.'}), 403

    actor_filter = (request.args.get('actor_id') or 'all').strip()
    category = (request.args.get('category') or 'all').strip().lower()
    search = (request.args.get('q') or '').strip().lower()
    limit = min(max(int(request.args.get('limit', '80')), 1), 200)

    sql = "SELECT * FROM staff_actions WHERE 1=1"
    params: List[Any] = []

    if actor_filter != 'all' and actor_filter.isdigit():
        sql += " AND actor_id = ?"
        params.append(int(actor_filter))

    if category == 'deletion':
        sql += " AND action_category IN ('deletion', 'combo')"
    elif category == 'timeout':
        sql += " AND action_category IN ('timeout', 'combo')"
    elif category == 'ban':
        sql += " AND action_category = 'ban'"
    elif category == 'ticket':
        sql += " AND action_category = 'ticket'"
    elif category == 'other':
        sql += " AND action_category IN ('subscription', 'word', 'role', 'other')"

    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit * 2 if search else limit)

    missing_uids: List[int] = []
    with get_db() as conn:
        dir_map = get_directory_map(conn)
        rows = conn.execute(sql, params).fetchall()

        staff_names: Dict[int, str] = {}
        for p_row in conn.execute("SELECT user_id, display_name FROM staff_profiles").fetchall():
            staff_names[int(p_row['user_id'])] = p_row['display_name']

        # Backfill deleted content from post_logs for older combo actions that only stored Msg #<id>
        missing_msg_ids: Set[int] = set()
        for r in rows:
            det = str(r['details'] or '')
            if (r['action_category'] in ('combo', 'deletion')) and 'Deleted Content:' not in det:
                m = MSG_ID_PATTERN.search(det)
                if m:
                    missing_msg_ids.add(int(m.group(1)))

        post_content_by_msg: Dict[int, str] = {}
        if missing_msg_ids:
            placeholders = ",".join("?" for _ in missing_msg_ids)
            for p_row in conn.execute(
                f"SELECT message_id, content, content_type FROM post_logs WHERE message_id IN ({placeholders}) ORDER BY id DESC",
                list(missing_msg_ids)
            ).fetchall():
                mid = int(p_row['message_id'])
                if mid not in post_content_by_msg:
                    c_txt = (p_row['content'] or '').strip()
                    if not c_txt and str(p_row['content_type'] or '') == 'Photo':
                        c_txt = "[Photo post with no caption]"
                    if c_txt:
                        post_content_by_msg[mid] = (c_txt[:500] + "...") if len(c_txt) > 500 else c_txt

        actions = []
        for r in rows:
            a_id = int(r['actor_id'])
            a_role = r['actor_role'] or get_user_role(a_id)
            if a_id > 0:
                a_disp = staff_names.get(a_id) or get_staff_profile(conn, a_id, a_role)['display_name']
            else:
                a_disp = 'System'

            a_info = dir_map.get(a_id, {}) if a_id > 0 else {}
            actor_real_name = r['actor_name'] or a_info.get('user_name') or ''
            actor_username = r['actor_username'] or a_info.get('username') or ''
            if a_id > 0 and not (actor_real_name or actor_username):
                missing_uids.append(a_id)

            t_id = int(r['target_id']) if r['target_id'] is not None else None
            target_name = ''
            target_username = ''
            if t_id is not None:
                t_info = dir_map.get(t_id, {})
                target_name = r['target_name'] or t_info.get('user_name') or ''
                target_username = r['target_username'] or t_info.get('username') or ''
                if not (target_name or target_username):
                    missing_uids.append(t_id)

            details_val = str(r['details'] or '')
            if (r['action_category'] in ('combo', 'deletion')) and 'Deleted Content:' not in details_val:
                m = MSG_ID_PATTERN.search(details_val)
                if m:
                    found_txt = post_content_by_msg.get(int(m.group(1)))
                    if found_txt:
                        details_val = f"{details_val}\nDeleted Content:\n{found_txt}"

            entry = {
                'id': r['id'],
                'actor_id': a_id,
                'actor_display_name': a_disp,
                'actor_name': actor_real_name,
                'actor_username': actor_username,
                'actor_role': a_role,
                'action_category': r['action_category'],
                'action_type': r['action_type'],
                'target_id': t_id,
                'target_name': target_name,
                'target_username': target_username,
                'channel_type': r['channel_type'],
                'duration': r['duration'],
                'details': details_val,
                'source': r['source'] or 'dashboard',
                'created_at': r['created_at']
            }

            if search:
                haystack = (
                    f"{a_id} {entry['actor_display_name']} {actor_real_name} {actor_username} "
                    f"{t_id or ''} {target_name} {target_username} "
                    f"{entry['action_type']} {entry['details']} {entry['source']}"
                ).lower()
                if search not in haystack:
                    continue

            actions.append(entry)
            if len(actions) >= limit:
                break

    if missing_uids:
        queue_identity_lookups(missing_uids)

    return jsonify({'actions': actions})


if __name__ == '__main__':
    init_db()
    threading.Thread(target=auto_close_worker, daemon=True).start()
    threading.Thread(target=ticket_sla_reminder_worker, daemon=True).start()
    threading.Thread(target=ai_ad_scanner_worker, daemon=True).start()
    threading.Thread(target=identity_resolver_worker, daemon=True).start()
    preload_existing_identities()
    print(f"--- Dashboard & Ticket Mini App Backend listening on 0.0.0.0:{TICKET_APP_PORT} (AI: {OLLAMA_MODEL}) ---", flush=True)
    serve(app, host='0.0.0.0', port=TICKET_APP_PORT, threads=8)
