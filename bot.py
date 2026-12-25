import telebot
from telebot.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
    BotCommand,
    BotCommandScopeDefault,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllChatAdministrators,
    BotCommandScopeChat,
    InputMediaPhoto,
)
from flask import Flask, render_template, request, jsonify
from flask_socketio import SocketIO, emit, join_room, leave_room
import random, string
from flask_cors import CORS
import threading, os, time, io, re, gzip
import json
import html
from datetime import datetime, timedelta
from fpdf import FPDF
import urllib.request
import tempfile
from apscheduler.schedulers.background import BackgroundScheduler
import pytz

# Chart & Math Image Rendering (Headless / Thread-Safe)
from PIL import Image, ImageDraw, ImageFont
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm

# ==========================================
# ⚙️ CONFIGURATION
# ==========================================
BOT_TOKEN = os.environ.get("BOT_TOKEN")
WEB_APP_URL = os.environ.get("WEB_APP_URL", "https://aapka-app-name.onrender.com")

ADMIN_ID = 8718760365

# Apne Group Ki ID yahan daalein
GROUP_ID = -1002436183030
BOT_USERNAME = "@Bseb_2026_2027_bot"
CLEAN_BOT_USERNAME = BOT_USERNAME.replace('@', '')

# Channel Details
CHANNEL_USERNAME = "@errorkids"
CHANNEL_LINK = "https://t.me/errorkids"
CHANNEL_LINK1 = "https://t.me/+H3-K7T29hVdhYzY1"

DEFAULT_MAINT_MSG = "❄️ BSEB Quiz Pro is currently undergoing a frosty upgrade! We'll be back online very soon."

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)
CORS(app)
app.config['SECRET_KEY'] = 'secret!'
socketio = SocketIO(app, cors_allowed_origins="*")

render_lock = threading.Lock()
rank_cooldowns = {}

# ==========================================
# 🗄️ DATABASE (MongoDB)
# ==========================================
from pymongo import MongoClient
MONGO_URI = os.environ.get("MONGO_URI")
client = MongoClient(MONGO_URI)
db = client['bseb_quiz_db']
db_collection = db['app_data']

def ensure_db_defaults(data):
    if not isinstance(data, dict):
        data = {}
    data.setdefault("users", {})
    data.setdefault("questions", [])
    data.setdefault("logs", [])
    data.setdefault("settings", {})
    data["settings"].setdefault("maintenance", False)
    data["settings"].setdefault("maintenance_msg", DEFAULT_MAINT_MSG)
    data["settings"].setdefault("data_version", 1)
    data["settings"].setdefault("bandwidth", {"month": "", "bytes": 0})
    data.setdefault("folder_meta", {})
    data["folder_meta"].setdefault("orders", {})
    data["folder_meta"].setdefault("tags", {})
    return data

def load_db():
    try:
        doc = db_collection.find_one({"_id": "main_data"})
        if doc and "data" in doc:
            return ensure_db_defaults(doc["data"])
        return ensure_db_defaults({})
    except Exception:
        return ensure_db_defaults({})

def save_db(data):
    try:
        db_collection.update_one({"_id": "main_data"}, {"$set": {"data": data}}, upsert=True)
    except Exception as e:
        print(f"DB Save Error: {e}")

db_data = load_db()

# ==========================================
# 🛠️ MAINTENANCE, STREAK & TIMEZONE HELPERS
# ==========================================
tz = pytz.timezone('Asia/Kolkata')
waiting_for_maint_msg = set()
pending_battles = {}

def has_devanagari(text):
    return any('\u0900' <= ch <= '\u097f' for ch in str(text))

def is_english_path(path):
    if not path:
        return False
    return not has_devanagari(path[0])

def is_admin(uid):
    return str(uid) == str(ADMIN_ID)

def is_maintenance():
    return bool(db_data.get('settings', {}).get('maintenance', False))

def get_data_version():
    return int(db_data.get('settings', {}).get('data_version', 1) or 1)

def bump_data_version():
    db_data.setdefault('settings', {})
    db_data['settings']['data_version'] = get_data_version() + 1

bandwidth_lock = threading.Lock()
_unsaved_bw_bytes = 0

def get_ist_month():
    return datetime.now(tz).strftime('%Y-%m')

def record_outbound_bytes(n_bytes):
    global _unsaved_bw_bytes
    if not n_bytes or n_bytes <= 0:
        return
    need_flush = False
    with bandwidth_lock:
        cur_month = get_ist_month()
        bw = db_data.setdefault('settings', {}).setdefault('bandwidth', {"month": cur_month, "bytes": 0})
        if bw.get('month') != cur_month:
            bw['month'] = cur_month
            bw['bytes'] = 0
        bw['bytes'] = int(bw.get('bytes', 0)) + int(n_bytes)
        _unsaved_bw_bytes += int(n_bytes)
        if _unsaved_bw_bytes >= 1048576:  # Flush every 1 MB
            _unsaved_bw_bytes = 0
            need_flush = True
    if need_flush:
        save_db(db_data)

def format_bandwidth(n_bytes):
    mb = float(n_bytes or 0) / (1024.0 * 1024.0)
    if mb >= 1024.0:
        return f"{mb / 1024.0:.2f} GB"
    return f"{mb:.1f} MB"

def get_maintenance_msg():
    return db_data.get('settings', {}).get('maintenance_msg', DEFAULT_MAINT_MSG)

def get_ist_today():
    return datetime.now(tz).strftime('%Y-%m-%d')

def get_ist_yesterday():
    return (datetime.now(tz) - timedelta(days=1)).strftime('%Y-%m-%d')

def ensure_user_record(uid, name="Student"):
    uid = str(uid)
    if uid not in db_data['users']:
        db_data['users'][uid] = {
            "_id": uid, "name": name, "xp": 0, "mistakes": [],
            "streak": 0, "best_streak": 0, "last_active_date": "",
            "stats": {"quizzes_played": 0, "total_correct": 0, "total_wrong": 0, "total_questions": 0}
        }
    u = db_data['users'][uid]
    u.setdefault("streak", 0)
    u.setdefault("best_streak", 0)
    u.setdefault("last_active_date", "")
    u.setdefault("stats", {"quizzes_played": 0, "total_correct": 0, "total_wrong": 0, "total_questions": 0})
    return u

def update_user_daily_streak(user, uid, name, award_bonus=True):
    today = get_ist_today()
    yesterday = get_ist_yesterday()
    streak_updated = False
    streak_bonus = 0

    if user.get('last_active_date') != today:
        if user.get('last_active_date') == yesterday:
            user['streak'] = user.get('streak', 0) + 1
        else:
            user['streak'] = 1
        user['last_active_date'] = today
        if user['streak'] > user.get('best_streak', 0):
            user['best_streak'] = user['streak']
        if award_bonus:
            streak_bonus = 50 if (user['streak'] % 7 == 0) else 10
            user['xp'] = user.get('xp', 0) + streak_bonus
            db_data['logs'].append({"uid": str(uid), "name": name, "score": streak_bonus, "ts": time.time()})
        streak_updated = True
    return streak_updated, streak_bonus

def get_ordered_keys(lang, path_list, raw_keys):
    orders = db_data.get('folder_meta', {}).get('orders', {})
    path_key = f"{lang}::{'/'.join(path_list)}"
    saved_order = orders.get(path_key, [])
    if not saved_order:
        return sorted(raw_keys)
    order_map = {name: idx for idx, name in enumerate(saved_order)}
    return sorted(raw_keys, key=lambda k: (order_map.get(k, 999999), k.lower()))

def get_maint_panel():
    status = is_maintenance()
    reason = html.escape(get_maintenance_msg())
    markup = InlineKeyboardMarkup()
    if status:
        markup.add(InlineKeyboardButton("🟢 Turn Maintenance OFF (Go Live)", callback_data="maint_off", style="success"))
    else:
        markup.add(InlineKeyboardButton("🔴 Turn Maintenance ON", callback_data="maint_on", style="danger"))
    markup.add(InlineKeyboardButton("✏️ Change Maintenance Message", callback_data="maint_edit_msg", style="primary"))

    status_txt = "🔴 <b>ACTIVE (Locked for Users)</b>" if status else "🟢 <b>OFF (Bot is Live)</b>"
    text = (
        f"🛠️ <b>MAINTENANCE CONTROL PANEL</b>\n\n"
        f"📡 <b>Status:</b> {status_txt}\n"
        f"💬 <b>Message:</b> <i>{reason}</i>\n\n"
        f"<i>Note: Admin ({ADMIN_ID}) bypasses maintenance automatically.</i>"
    )
    return text, markup

# ==========================================
# 📋 ROLE-BASED SLASH COMMAND MENU
# ==========================================
def setup_bot_commands():
    try:
        user_private_cmds = [
            BotCommand("start", "Launch BSEB Quiz Pro & Mini App"),
            BotCommand("rank", "View Top 10 Leaderboard Chart"),
            BotCommand("language", "Switch Hindi / English Medium"),
            BotCommand("settings", "Bot & Language Settings"),
        ]
        group_member_cmds = [
            BotCommand("rank", "View Top 10 Leaderboard Chart"),
        ]
        group_admin_cmds = [
            BotCommand("quiz", "Start a Group Quiz"),
            BotCommand("stopquiz", "Stop Active Group Quiz"),
            BotCommand("rank", "View Top 10 Leaderboard Chart"),
        ]
        admin_private_cmds = [
            BotCommand("start", "Launch BSEB Quiz Pro & Mini App"),
            BotCommand("rank", "View Top 10 Leaderboard Chart"),
            BotCommand("stats", "Bot Analytics & Usage Stats (Admin)"),
            BotCommand("maintenance", "Maintenance Control Panel (Admin)"),
            BotCommand("broadcast", "Broadcast Message to Users (Admin)"),
            BotCommand("backup", "Download MongoDB Backup JSON (Admin)"),
            BotCommand("language", "Switch Hindi / English Medium"),
        ]

        bot.set_my_commands(user_private_cmds, scope=BotCommandScopeDefault())
        bot.set_my_commands(user_private_cmds, scope=BotCommandScopeAllPrivateChats())
        bot.set_my_commands(group_member_cmds, scope=BotCommandScopeAllGroupChats())
        bot.set_my_commands(group_admin_cmds, scope=BotCommandScopeAllChatAdministrators())
        bot.set_my_commands(admin_private_cmds, scope=BotCommandScopeChat(chat_id=ADMIN_ID))
        print("✅ Role-based bot commands registered successfully.")
    except Exception as e:
        print(f"⚠️ Command menu setup warning: {e}")

# ==========================================
# 🎨 WINTER IMAGE & MATH RENDERING ENGINE
# ==========================================
_FONT_CACHE = {}

def get_pil_font(size, bold=False):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]

    candidates = []
    try:
        mpl_data = matplotlib.get_data_path()
        fname = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        candidates.append(os.path.join(mpl_data, "fonts", "ttf", fname))
    except Exception:
        pass

    if bold:
        candidates.extend([
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ])
    else:
        candidates.extend([
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ])

    for path in candidates:
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, size)
                _FONT_CACHE[key] = font
                return font
            except Exception:
                continue

    font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font

def sanitize_chart_text(text, max_len=16):
    # Remove emoji / astral symbols that DejaVuSans cannot render cleanly
    cleaned = "".join(ch for ch in str(text) if ord(ch) < 0x10000).replace("@", "").strip()
    if not cleaned:
        cleaned = "Student"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len - 1].rstrip() + "…"
    return cleaned

def format_time_short(seconds):
    sec = float(seconds or 0)
    if sec < 60:
        return f"{sec:.1f}s"
    mins = int(sec // 60)
    rem = sec % 60
    return f"{mins}m {rem:.0f}s"

def draw_winter_backdrop(width, height):
    img = Image.new("RGBA", (width, height), (4, 11, 24, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    # Subtle vertical arctic gradient
    for y in range(height):
        t = y / max(1, height - 1)
        r = int(6 + (4 - 6) * t)
        g = int(20 + (10 - 20) * t)
        b = int(46 + (22 - 46) * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b, 255))

    # Aurora & glacier glow rings (decorative circles on edges)
    glow_circles = [
        (-90, -80, 260, (56, 189, 248, 28)),
        (-60, -50, 170, (125, 211, 252, 20)),
        (width - 150, -90, 290, (129, 140, 248, 24)),
        (width - 190, height - 140, 280, (56, 189, 248, 22)),
        (-110, height - 150, 240, (14, 165, 233, 18)),
    ]
    for cx, cy, rad, col in glow_circles:
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=col)

    # Subtle crisp outer border
    draw.rounded_rectangle(
        [14, 14, width - 15, height - 15],
        radius=26,
        outline=(125, 211, 252, 75),
        width=2
    )
    return img, draw

def generate_rank_chart_image(filter_type, top_list):
    """Generates a sleek Winter-themed horizontal bar chart for /rank (Top 10)."""
    count = max(1, len(top_list))
    width = 960
    header_h = 138
    row_h = 56
    footer_h = 56
    height = header_h + (count * row_h) + footer_h

    img, draw = draw_winter_backdrop(width, height)

    f_title = get_pil_font(40, bold=True)
    f_sub = get_pil_font(20, bold=True)
    f_name = get_pil_font(22, bold=True)
    f_rank = get_pil_font(20, bold=True)
    f_score = get_pil_font(20, bold=True)
    f_foot = get_pil_font(16, bold=False)

    # Title centered
    title_txt = "BSEB LEADERBOARD"
    bbox = draw.textbbox((0, 0), title_txt, font=f_title)
    tw = bbox[2] - bbox[0]
    draw.text(((width - tw) // 2, 32), title_txt, font=f_title, fill=(224, 242, 254, 255))

    # Filter pill badge under title
    label_map = {"daily": "DAILY TOP 10", "weekly": "WEEKLY TOP 10", "all": "OVERALL TOP 10"}
    pill_txt = label_map.get(filter_type, "TOP 10")
    pb = draw.textbbox((0, 0), pill_txt, font=f_sub)
    pw = (pb[2] - pb[0]) + 44
    px = (width - pw) // 2
    draw.rounded_rectangle([px, 86, px + pw, 120], radius=17, fill=(56, 189, 248, 38), outline=(56, 189, 248, 170), width=2)
    draw.text((px + 22, 92), pill_txt, font=f_sub, fill=(186, 230, 253, 255))

    # Bar geometry
    left_pad = 44
    name_col_w = 230
    bar_x = left_pad + name_col_w
    max_bar_w = width - bar_x - 48
    max_score = max((u['score'] for u in top_list), default=1) or 1

    for i, u in enumerate(top_list):
        y_top = header_h + i * row_h
        y_mid = y_top + row_h // 2

        # Subtle frosted row card
        row_bg = (14, 34, 66, 130) if i % 2 == 0 else (10, 25, 50, 95)
        draw.rounded_rectangle([34, y_top + 4, width - 34, y_top + row_h - 4], radius=14, fill=row_bg)

        # Rank badge circle
        if i == 0:
            badge_col, badge_txt_col = (251, 191, 36, 255), (15, 23, 42, 255)
        elif i == 1:
            badge_col, badge_txt_col = (226, 232, 240, 255), (15, 23, 42, 255)
        elif i == 2:
            badge_col, badge_txt_col = (245, 158, 11, 255), (15, 23, 42, 255)
        else:
            badge_col, badge_txt_col = (30, 58, 95, 230), (186, 230, 253, 255)

        draw.ellipse([left_pad, y_mid - 16, left_pad + 32, y_mid + 16], fill=badge_col)
        r_str = str(u['rank'])
        rb = draw.textbbox((0, 0), r_str, font=f_rank)
        rw, rh = rb[2] - rb[0], rb[3] - rb[1]
        draw.text((left_pad + 16 - rw // 2, y_mid - rh // 2 - 2), r_str, font=f_rank, fill=badge_txt_col)

        # Player name
        clean_name = sanitize_chart_text(u['name'], max_len=14)
        draw.text((left_pad + 44, y_mid - 13), clean_name, font=f_name, fill=(240, 249, 255, 255))

        # Background track for bar
        bar_y1 = y_top + 11
        bar_y2 = y_top + row_h - 11
        draw.rounded_rectangle([bar_x, bar_y1, bar_x + max_bar_w, bar_y2], radius=14, fill=(8, 20, 42, 200))

        # Proportional active bar
        ratio = max(0.10, min(1.0, u['score'] / max_score))
        fill_w = max(92, int(max_bar_w * ratio))

        if i == 0:
            c_start, c_end = (250, 204, 21), (56, 189, 248)
        elif i == 1:
            c_start, c_end = (125, 211, 252), (56, 189, 248)
        elif i == 2:
            c_start, c_end = (96, 165, 250), (129, 140, 248)
        else:
            c_start, c_end = (14, 165, 233), (56, 189, 248)

        # Draw horizontal gradient bar via mask
        bar_h = bar_y2 - bar_y1
        grad = Image.new("RGBA", (fill_w, bar_h))
        gdraw = ImageDraw.Draw(grad)
        for x in range(fill_w):
            t = x / max(1, fill_w - 1)
            rc = int(c_start[0] + (c_end[0] - c_start[0]) * t)
            gc = int(c_start[1] + (c_end[1] - c_start[1]) * t)
            bc = int(c_start[2] + (c_end[2] - c_start[2]) * t)
            gdraw.line([(x, 0), (x, bar_h)], fill=(rc, gc, bc, 240))

        mask = Image.new("L", (fill_w, bar_h), 0)
        mdraw = ImageDraw.Draw(mask)
        mdraw.rounded_rectangle([0, 0, fill_w - 1, bar_h - 1], radius=14, fill=255)
        img.paste(grad, (bar_x, bar_y1), mask)

        # Score label inside bar
        sc_txt = f"{u['score']:,} XP"
        sb = draw.textbbox((0, 0), sc_txt, font=f_score)
        sw, sh = sb[2] - sb[0], sb[3] - sb[1]
        if fill_w >= sw + 28:
            tx = bar_x + fill_w - sw - 14
            t_col = (6, 16, 34, 255) if i == 0 else (248, 250, 252, 255)
        else:
            tx = bar_x + fill_w + 10
            t_col = (186, 230, 253, 255)
        draw.text((tx, y_mid - sh // 2 - 2), sc_txt, font=f_score, fill=t_col)

    # Footer
    foot_txt = f"BSEB Quiz Pro  •  @{CLEAN_BOT_USERNAME}"
    fb = draw.textbbox((0, 0), foot_txt, font=f_foot)
    fw = fb[2] - fb[0]
    draw.text(((width - fw) // 2, height - 38), foot_txt, font=f_foot, fill=(148, 163, 184, 220))

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    buf.seek(0)
    return buf

def generate_group_quiz_result_image(topic_name, total_q, timer_sec, sorted_players):
    """Generates a Winter-themed detailed stats chart for Group Quiz end results."""
    top10 = sorted_players[:10]
    count = max(1, len(top10))
    width = 1040
    header_h = 152
    col_header_h = 46
    row_h = 54
    footer_h = 54
    height = header_h + col_header_h + (count * row_h) + footer_h

    img, draw = draw_winter_backdrop(width, height)

    f_title = get_pil_font(36, bold=True)
    f_meta = get_pil_font(19, bold=False)
    f_col = get_pil_font(17, bold=True)
    f_cell = get_pil_font(20, bold=True)
    f_name = get_pil_font(21, bold=True)
    f_foot = get_pil_font(16, bold=False)

    # Title
    title_txt = "GROUP QUIZ RESULTS"
    tb = draw.textbbox((0, 0), title_txt, font=f_title)
    draw.text(((width - (tb[2] - tb[0])) // 2, 30), title_txt, font=f_title, fill=(224, 242, 254, 255))

    # Topic & Meta pill
    safe_topic = sanitize_chart_text(topic_name, max_len=36)
    meta_txt = f"Topic: {safe_topic}   |   {total_q} Qs   |   {timer_sec}s / Q"
    mb = draw.textbbox((0, 0), meta_txt, font=f_meta)
    mw = (mb[2] - mb[0]) + 44
    mx = (width - mw) // 2
    draw.rounded_rectangle([mx, 84, mx + mw, 120], radius=16, fill=(56, 189, 248, 34), outline=(125, 211, 252, 130), width=2)
    draw.text((mx + 22, 91), meta_txt, font=f_meta, fill=(186, 230, 253, 255))

    # Column positions
    cols = {
        "rank": 64,
        "name": 140,
        "att": 470,
        "corr": 610,
        "wrong": 735,
        "time": 875,
    }

    # Column header bar
    ch_y = header_h
    draw.rounded_rectangle([34, ch_y, width - 34, ch_y + col_header_h - 4], radius=12, fill=(18, 44, 82, 220))
    draw.text((cols["rank"], ch_y + 11), "RANK", font=f_col, fill=(125, 211, 252, 255))
    draw.text((cols["name"], ch_y + 11), "PLAYER", font=f_col, fill=(125, 211, 252, 255))
    draw.text((cols["att"], ch_y + 11), "ATTEMPTED", font=f_col, fill=(125, 211, 252, 255))
    draw.text((cols["corr"], ch_y + 11), "CORRECT", font=f_col, fill=(52, 211, 153, 255))
    draw.text((cols["wrong"], ch_y + 11), "WRONG", font=f_col, fill=(251, 113, 133, 255))
    draw.text((cols["time"], ch_y + 11), "TIME", font=f_col, fill=(250, 204, 21, 255))

    # Rows
    start_y = header_h + col_header_h + 4
    for i, (uid, u) in enumerate(top10):
        ry = start_y + i * row_h
        rmid = ry + row_h // 2

        if i == 0:
            row_fill = (38, 36, 20, 215)
            row_outline = (251, 191, 36, 190)
        elif i % 2 == 0:
            row_fill = (14, 34, 66, 135)
            row_outline = None
        else:
            row_fill = (10, 25, 50, 95)
            row_outline = None

        draw.rounded_rectangle([34, ry + 3, width - 34, ry + row_h - 3], radius=12, fill=row_fill, outline=row_outline, width=1 if row_outline else 0)

        # Rank pill
        if i == 0:
            bcol, tcol = (251, 191, 36, 255), (15, 23, 42, 255)
        elif i == 1:
            bcol, tcol = (226, 232, 240, 255), (15, 23, 42, 255)
        elif i == 2:
            bcol, tcol = (245, 158, 11, 255), (15, 23, 42, 255)
        else:
            bcol, tcol = (30, 58, 95, 230), (186, 230, 253, 255)

        draw.ellipse([cols["rank"] + 6, rmid - 15, cols["rank"] + 36, rmid + 15], fill=bcol)
        r_str = str(i + 1)
        rb = draw.textbbox((0, 0), r_str, font=f_cell)
        draw.text((cols["rank"] + 21 - (rb[2] - rb[0]) // 2, rmid - (rb[3] - rb[1]) // 2 - 2), r_str, font=f_cell, fill=tcol)

        # Name
        pname = sanitize_chart_text(u['name'], max_len=17)
        draw.text((cols["name"], rmid - 12), pname, font=f_name, fill=(240, 249, 255, 255))

        # Attempted
        att_str = f"{u['attempted']}/{total_q}"
        draw.text((cols["att"] + 16, rmid - 11), att_str, font=f_cell, fill=(203, 213, 225, 255))

        # Correct
        draw.text((cols["corr"] + 24, rmid - 11), str(u['correct']), font=f_cell, fill=(52, 211, 153, 255))

        # Wrong
        draw.text((cols["wrong"] + 22, rmid - 11), str(u['wrong']), font=f_cell, fill=(251, 113, 133, 255))

        # Time
        t_str = format_time_short(u['total_time'])
        draw.text((cols["time"] - 4, rmid - 11), t_str, font=f_cell, fill=(253, 224, 71, 255))

    # Footer
    foot_txt = f"+2 XP / Correct Synced to Leaderboard  •  @{CLEAN_BOT_USERNAME}"
    fb = draw.textbbox((0, 0), foot_txt, font=f_foot)
    draw.text(((width - (fb[2] - fb[0])) // 2, height - 36), foot_txt, font=f_foot, fill=(148, 163, 184, 220))

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    buf.seek(0)
    return buf

# --- Math Detection, Unicode Fallback & Matplotlib Math Card ---
MATH_PATTERN = re.compile(r'\$[^$]+\$')

def question_has_math(q_obj):
    if MATH_PATTERN.search(str(q_obj.get('q', ''))):
        return True
    for opt in q_obj.get('opts', []):
        if MATH_PATTERN.search(str(opt)):
            return True
    return False

def latex_to_unicode(text):
    """Clean fallback converter so raw LaTeX never leaks into Telegram polls."""
    s = str(text)
    s = s.replace('$$', '').replace('$', '')
    # Common fractions
    vulgar = {
        ('1', '2'): '½', ('1', '3'): '⅓', ('2', '3'): '⅔', ('1', '4'): '¼',
        ('3', '4'): '¾', ('1', '5'): '⅕', ('2', '5'): '⅖', ('3', '5'): '⅗', ('4', '5'): '⅘',
    }
    def repl_frac(m):
        a, b = m.group(1).strip(), m.group(2).strip()
        return vulgar.get((a, b), f"({a}/{b})")
    s = re.sub(r'\\d?frac\{([^{}]+)\}\{([^{}]+)\}', repl_frac, s)
    s = re.sub(r'\\sqrt\{([^{}]+)\}', r'√(\1)', s)

    replacements = {
        r'\times': '×', r'\cdot': '·', r'\div': '÷', r'\pm': '±', r'\mp': '∓',
        r'\le': '≤', r'\leq': '≤', r'\ge': '≥', r'\geq': '≥', r'\ne': '≠', r'\neq': '≠',
        r'\approx': '≈', r'\infty': '∞', r'\pi': 'π', r'\theta': 'θ', r'\alpha': 'α',
        r'\beta': 'β', r'\gamma': 'γ', r'\delta': 'δ', r'\Delta': 'Δ', r'\omega': 'ω',
        r'\Omega': 'Ω', r'\lambda': 'λ', r'\mu': 'μ', r'\sigma': 'σ', r'\phi': 'φ',
        r'\int': '∫', r'\sum': '∑', r'\rightarrow': '→', r'\to': '→', r'\Rightarrow': '⇒',
        r'\degree': '°', r'^\circ': '°', r'\,': ' ', r'\;': ' ', r'\ ': ' ',
    }
    for k, v in replacements.items():
        s = s.replace(k, v)

    sup_map = str.maketrans('0123456789+-=()', '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾')
    sub_map = str.maketrans('0123456789+-=()', '₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎')
    s = re.sub(r'\^\{([0-9+\-=()]+)\}', lambda m: m.group(1).translate(sup_map), s)
    s = re.sub(r'\^([0-9])', lambda m: m.group(1).translate(sup_map), s)
    s = re.sub(r'_\{([0-9+\-=()]+)\}', lambda m: m.group(1).translate(sub_map), s)
    s = re.sub(r'_([0-9])', lambda m: m.group(1).translate(sub_map), s)
    s = re.sub(r'\\[a-zA-Z]+', '', s)
    s = s.replace('{', '').replace('}', '')
    return re.sub(r'\s+', ' ', s).strip()

def _wrap_math_aware(text, max_chars=56):
    """Wraps text into lines without splitting inside $...$ math expressions."""
    tokens = re.split(r'(\$[^$]+\$|\s+)', str(text))
    lines = []
    curr = ""
    for tok in tokens:
        if not tok:
            continue
        if len(curr) + len(tok) > max_chars and curr.strip():
            lines.append(curr.rstrip())
            curr = tok.lstrip()
        else:
            curr += tok
    if curr.strip():
        lines.append(curr.rstrip())
    return lines or [""]

def generate_math_question_card(q_num, total_q, q_text, opts):
    """Renders a crisp Winter-themed Question + Options PNG with real math equations using matplotlib mathtext."""
    q_clean = str(q_text).replace('$$', '$')
    q_lines = _wrap_math_aware(q_clean, max_chars=52)
    opt_labels = ['(A)', '(B)', '(C)', '(D)']
    opt_lines_list = []
    for i, opt in enumerate(opts[:4]):
        lbl = opt_labels[i] if i < 4 else f"({i+1})"
        ol = _wrap_math_aware(f"{lbl}  {str(opt).replace('$$', '$')}", max_chars=50)
        opt_lines_list.append(ol)

    total_text_lines = len(q_lines) + sum(len(ol) for ol in opt_lines_list)
    fig_h = max(4.2, 2.3 + total_text_lines * 0.48 + 1.1)

    with render_lock:
        fig = plt.figure(figsize=(8.6, fig_h), dpi=165, facecolor='#040b18')
        try:
            ax = fig.add_axes([0, 0, 1, 1])
            ax.set_facecolor('#040b18')
            ax.set_xlim(0, 1)
            ax.set_ylim(0, 1)
            ax.axis('off')

            # Outer frosted card border
            from matplotlib.patches import FancyBboxPatch
            outer = FancyBboxPatch(
                (0.025, 0.03), 0.95, 0.94,
                boxstyle="round,pad=0.01,rounding_size=0.035",
                facecolor='#071429', edgecolor='#38bdf8', linewidth=1.6, alpha=0.95
            )
            ax.add_patch(outer)

            # Header bar
            header_y = 0.905
            ax.text(0.06, header_y, f"QUESTION {q_num} / {total_q}", color='#7dd3fc',
                    fontsize=12.5, fontweight='bold', va='center', family='DejaVu Sans')
            ax.text(0.94, header_y, "BSEB QUIZ PRO", color='#64748b',
                    fontsize=10.5, fontweight='bold', va='center', ha='right', family='DejaVu Sans')
            ax.plot([0.055, 0.945], [0.865, 0.865], color='#1e3a5f', linewidth=1.2)

            # Render Question lines
            line_step = 0.72 / max(6, total_text_lines + 3.2)
            y = 0.815
            for ln in q_lines:
                ax.text(0.06, y, ln, color='#f0f9ff', fontsize=14.5,
                        fontweight='medium', va='top', family='DejaVu Sans')
                y -= line_step * 1.18

            y -= line_step * 0.45

            # Render Options in neat frosted boxes
            for ol in opt_lines_list:
                box_h = max(line_step * 1.15, len(ol) * line_step * 1.08 + 0.022)
                opt_box = FancyBboxPatch(
                    (0.055, y - box_h + 0.012), 0.89, box_h,
                    boxstyle="round,pad=0.006,rounding_size=0.018",
                    facecolor='#0c1e3b', edgecolor='#1e4b7a', linewidth=1.1
                )
                ax.add_patch(opt_box)
                inner_y = y - 0.008
                for sub_ln in ol:
                    ax.text(0.08, inner_y, sub_ln, color='#e0f2fe', fontsize=13.2,
                            va='top', family='DejaVu Sans')
                    inner_y -= line_step * 1.05
                y -= (box_h + 0.024)

            ax.text(0.5, 0.052, "Tap your answer (Option A / B / C / D) in the poll below",
                    color='#94a3b8', fontsize=9.5, ha='center', va='center', family='DejaVu Sans')

            buf = io.BytesIO()
            fig.savefig(buf, format='png', facecolor=fig.get_facecolor())
            buf.seek(0)
            return buf
        finally:
            plt.close(fig)

# ==========================================
# ⚔️ CRASH-PROOF 1v1 FROST BATTLE ENGINE
# ==========================================
battle_rooms = {}
battle_lock = threading.Lock()

def cleanup_old_battles():
    now = time.time()
    expired = []
    for code, r in battle_rooms.items():
        age = now - r.get('updated_at', now)
        if (r['status'] == 'finished' and age > 300) or (age > 900):
            expired.append(code)
    for code in expired:
        battle_rooms.pop(code, None)

def get_battle_topics_list(lang='en'):
    topics = {}
    total_all = 0
    for doc in db_data.get('questions', []):
        if doc.get('medium', 'hi') != lang:
            continue
        path = doc.get('path', [])
        if lang == 'en' and not is_english_path(path):
            continue
        qs = doc.get('data', [])
        if not qs:
            continue
        total_all += len(qs)
        if len(path) >= 2 and path[0].strip().lower() == 'class 12':
            subject = path[1].strip()
        elif len(path) >= 1:
            subject = path[0].strip()
        else:
            subject = "General"
        topics[subject] = topics.get(subject, 0) + len(qs)
    res = [{"name": "ALL", "label": f"🔀 All Random Mix ({total_all} Qs)", "count": total_all}]
    for k in sorted(topics.keys()):
        res.append({"name": k, "label": f"🧊 {k} ({topics[k]} Qs)", "count": topics[k]})
    return res

def collect_battle_questions(topic='ALL', lang='en', chapter_paths=None, folder_prefix=None):
    pool = []
    target_chapters = None
    if chapter_paths:
        target_chapters = {
            "/".join(seg.strip().lower() for seg in str(cp).split("/") if seg.strip())
            for cp in chapter_paths if str(cp).strip()
        }
    prefix_parts = None
    if folder_prefix and str(folder_prefix).strip().upper() != 'ALL':
        prefix_parts = [seg.strip().lower() for seg in str(folder_prefix).split("/") if seg.strip()]

    for doc in db_data.get('questions', []):
        if doc.get('medium', 'hi') != lang:
            continue
        path = doc.get('path', [])
        if lang == 'en' and not is_english_path(path):
            continue
        qs = doc.get('data', [])
        if not qs:
            continue

        norm_parts = [p.strip().lower() for p in path if p.strip()]
        norm_str = "/".join(norm_parts)

        if target_chapters:
            if norm_str in target_chapters:
                pool.extend(qs)
        elif prefix_parts:
            if len(norm_parts) >= len(prefix_parts) and norm_parts[:len(prefix_parts)] == prefix_parts:
                pool.extend(qs)
        elif topic == 'ALL':
            pool.extend(qs)
        else:
            if any(p == topic.strip().lower() for p in norm_parts):
                pool.extend(qs)
    return pool

def advance_battle_state(room):
    now = time.time()
    need_db_save = False

    if room['status'] == 'countdown':
        if now - room['countdown_start'] >= 3.0:
            room['status'] = 'playing'
            room['current_idx'] = 0
            room['q_start_time'] = now
            room['advance_at'] = 0
            room['updated_at'] = now

    elif room['status'] == 'playing':
        idx = room['current_idx']
        p_list = list(room['players'].values())
        all_answered = len(p_list) >= 2 and all(idx in p['answers'] for p in p_list)
        elapsed = now - room['q_start_time']

        if all_answered and room['advance_at'] == 0:
            room['advance_at'] = now + 2.2
            room['updated_at'] = now
        elif elapsed >= room['timer'] and room['advance_at'] == 0:
            for p in p_list:
                if idx not in p['answers']:
                    p['answers'][idx] = {"choice": -1, "points": 0, "is_fast": False}
                    p['streak'] = 0
            room['advance_at'] = now + 2.0
            room['updated_at'] = now

        should_advance = False
        if room['advance_at'] > 0 and now >= room['advance_at']:
            should_advance = True
        elif elapsed >= (room['timer'] + 2.5):
            should_advance = True

        if should_advance:
            for p in p_list:
                if idx not in p['answers']:
                    p['answers'][idx] = {"choice": -1, "points": 0, "is_fast": False}
                    p['streak'] = 0
            room['current_idx'] += 1
            room['advance_at'] = 0
            room['updated_at'] = now

            if room['current_idx'] >= len(room['questions']):
                room['status'] = 'finished'
                if not room['xp_awarded']:
                    room['xp_awarded'] = True
                    scores = sorted(p_list, key=lambda x: (x['score'], x['fast_hits']), reverse=True)
                    is_draw = len(scores) >= 2 and scores[0]['score'] == scores[1]['score']
                    winner_uid = None if is_draw else scores[0]['uid']
                    room['winner_uid'] = winner_uid
                    room['is_draw'] = is_draw

                    for p in p_list:
                        if is_draw:
                            bonus = 10
                        elif p['uid'] == winner_uid:
                            bonus = 25
                        else:
                            bonus = 5
                        p['xp_reward'] = bonus
                        u = ensure_user_record(p['uid'], p['name'])
                        u['xp'] = u.get('xp', 0) + bonus
                        u['name'] = p['name']
                        db_data['logs'].append({"uid": p['uid'], "name": p['name'], "score": bonus, "ts": now})
                    need_db_save = True
            else:
                room['q_start_time'] = now

    return need_db_save

# ==========================================
# ⏰ BACKGROUND SCHEDULER (DAILY TOPPERS + STREAK REMINDER)
# ==========================================
def announce_daily_leaderboard():
    now = time.time()
    valid_logs = [log for log in db_data.get('logs', []) if log['ts'] > (now - 86400)]
    user_scores = {}
    for log in valid_logs:
        uid = log['uid']
        if uid not in user_scores: user_scores[uid] = {"name": log['name'], "score": 0}
        user_scores[uid]['score'] += log['score']

    top_3 = sorted(user_scores.items(), key=lambda x: x[1]['score'], reverse=True)[:3]
    if not top_3: return

    date_str = (datetime.now(tz) - timedelta(hours=1)).strftime('%d %b %Y')
    medals = ["🥇", "🥈", "🥉"]
    tags = ["👑", "🔥", "⚡"]

    rank_lines = []
    for i, user in enumerate(top_3):
        safe_name = html.escape(str(user[1]['name']).replace('@', '').strip() or "Student")
        pts = user[1]['score']
        rank_lines.append(f"{medals[i]}  <b>{safe_name}</b>  —  <code>{pts} XP</code>  {tags[i]}")

    ranks_block = "\n\n".join(rank_lines)

    msg = (
        f"🌟  <b>𝗗𝗔𝗜𝗟𝗬 𝗧𝗢𝗣𝗣𝗘𝗥𝗦</b>  🌟\n"
        f"<i>📅 {date_str}  •  BSEB Quiz Pro</i>\n\n"
        f"🏆  <b>𝗧𝗢𝗗𝗔𝗬'𝗦 𝗖𝗛𝗔𝗠𝗣𝗜𝗢𝗡𝗦</b>\n\n"
        f"<blockquote>{ranks_block}</blockquote>\n\n"
        f"🚀 <b>Sharpen your prep and climb the daily leaderboard!</b>\n"
        f"❄️ <i>1v1 Frost Battle & Practice Arena:</i> @{CLEAN_BOT_USERNAME}"
    )

    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🚀 Practice & Rank Up", url=f"https://t.me/{CLEAN_BOT_USERNAME}?start=rank", style="success"))

    try: bot.send_message(GROUP_ID, msg, reply_markup=markup, parse_mode="HTML")
    except Exception as e: print("Leaderboard Error:", e)

def send_streak_reminders():
    """Runs daily at 9:00 PM IST to rescue active streaks (2+ days) not played today."""
    if is_maintenance():
        return
    yesterday = get_ist_yesterday()
    users = list(db_data.get('users', {}).values())
    for u in users:
        streak = int(u.get('streak', 0) or 0)
        if streak >= 2 and u.get('last_active_date') == yesterday:
            uid = u.get('_id')
            lang = u.get('medium', 'en')
            safe_name = html.escape(str(u.get('name', 'Student')))
            app_url = f"{WEB_APP_URL}?lang={lang}"
            markup = InlineKeyboardMarkup()
            markup.add(InlineKeyboardButton("🔥 Protect My Streak Now", web_app=WebAppInfo(url=app_url), style="success"))
            text = (
                f"🔥 <b>STREAK ALERT, {safe_name}!</b> ❄️\n\n"
                f"<blockquote>Your <b>{streak}-day streak</b> is about to expire at midnight!</blockquote>\n\n"
                f"⚡ Play just <b>1 quick quiz</b> before 12:00 AM IST to keep your streak alive and earn bonus XP."
            )
            try:
                bot.send_message(uid, text, reply_markup=markup, parse_mode="HTML")
                time.sleep(0.08)
            except Exception:
                pass

scheduler = BackgroundScheduler(timezone=tz)
scheduler.add_job(announce_daily_leaderboard, 'cron', hour=0, minute=0)
scheduler.add_job(send_streak_reminders, 'cron', hour=21, minute=0)
scheduler.start()

# ==========================================
# 🔐 SUBSCRIPTION & UTILS
# ==========================================
def check_membership(user_id):
    try:
        member = bot.get_chat_member(CHANNEL_USERNAME, user_id)
        return member.status in ['creator', 'administrator', 'member']
    except Exception: return False

def calculate_grade_stats(xp):
    level = 1; cost = 100; temp_xp = xp
    while temp_xp >= cost: temp_xp -= cost; level += 1; cost += 20
    return {"grade": level, "current_xp": temp_xp, "req_xp": cost, "percent": min((temp_xp / cost) * 100, 100)}

def parse_txt_file(content):
    lines = content.splitlines()
    meta = {"path": [], "mode": "normal", "medium": "hi"}
    questions = []
    for line in lines[:10]:
        lower = line.lower()
        if lower.startswith("medium:"): meta["medium"] = line.split(":", 1)[1].strip().lower()
        if lower.startswith("path:"): meta["path"] = [p.strip() for p in line.split(":", 1)[1].strip().split("/") if p.strip()]
        if lower.startswith("mode:"): meta["mode"] = line.split(":", 1)[1].strip().lower()
    if not meta["path"]: return None, "❌ Header Missing!"
    for line in lines:
        if "|" in line and not line.upper().startswith(("PATH:", "MEDIUM:", "MODE:")):
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 6:
                try:
                    ans = int(parts[5]) - 1
                    if 0 <= ans <= 3: questions.append({"q": parts[0], "opts": parts[1:5], "ans": ans})
                except: pass
    return meta, questions

# ==========================================
# 🏆 /rank INTERACTIVE LEADERBOARD COMMAND
# ==========================================
def get_leaderboard_data(filter_type):
    users_dict = db_data.get('users', {})
    if filter_type == 'all':
        users_list = sorted(
            [u for u in users_dict.values() if u.get('xp', 0) > 0],
            key=lambda x: x.get('xp', 0),
            reverse=True
        )
        all_ranked = [
            {
                "rank": i + 1,
                "uid": str(u['_id']),
                "name": u.get('name', 'Student'),
                "score": int(u.get('xp', 0)),
                "streak": int(u.get('streak', 0) or 0)
            }
            for i, u in enumerate(users_list)
        ]
    else:
        time_limit = time.time() - (86400 if filter_type == 'daily' else 604800)
        valid_logs = [log for log in db_data.get('logs', []) if log['ts'] > time_limit]
        user_scores = {}
        for log in valid_logs:
            uid = str(log['uid'])
            if uid not in user_scores:
                user_scores[uid] = {"name": log.get('name', 'Student'), "score": 0}
            user_scores[uid]['score'] += int(log.get('score', 0))
            if log.get('name'):
                user_scores[uid]['name'] = log['name']
        sorted_users = sorted(user_scores.items(), key=lambda x: x[1]['score'], reverse=True)
        all_ranked = [
            {
                "rank": i + 1,
                "uid": uid,
                "name": info['name'],
                "score": info['score'],
                "streak": int(users_dict.get(uid, {}).get('streak', 0) or 0)
            }
            for i, (uid, info) in enumerate(sorted_users)
            if info['score'] > 0
        ]

    total_players = len(all_ranked)
    total_xp = sum(u['score'] for u in all_ranked)
    return all_ranked[:10], total_players, total_xp

def build_rank_caption_and_markup(filter_type, top10, total_players, total_xp):
    label_map = {"daily": "Daily", "weekly": "Weekly", "all": "Overall"}
    label = label_map.get(filter_type, "Daily")

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, u in enumerate(top10):
        safe_name = html.escape(str(u['name']).replace('@', '').strip() or "Student")
        prefix = medals[i] if i < 3 else f"<b>{u['rank']}.</b>"
        lines.append(f"{prefix} {safe_name}  •  <code>{u['score']:,} XP</code>")

    if lines:
        body = "\n".join(lines)
    else:
        body = "<i>No XP recorded in this period yet. Play a quiz to claim #1!</i> ❄️"

    caption = (
        f"📈 <b>LEADERBOARD</b>  ❄️  <i>{label}</i>\n\n"
        f"{body}\n\n"
        f"👥 <b>Active Players:</b> {total_players}   •   ⚡ <b>Total XP:</b> {total_xp:,}"
    )

    markup = InlineKeyboardMarkup()
    d_lbl = "❄️ Daily ✅" if filter_type == 'daily' else "Daily"
    w_lbl = "❄️ Weekly ✅" if filter_type == 'weekly' else "Weekly"
    a_lbl = "❄️ Overall ✅" if filter_type == 'all' else "Overall"

    markup.row(
        InlineKeyboardButton(d_lbl, callback_data="rank_tab_daily", style="primary" if filter_type == 'daily' else None),
        InlineKeyboardButton(w_lbl, callback_data="rank_tab_weekly", style="primary" if filter_type == 'weekly' else None),
        InlineKeyboardButton(a_lbl, callback_data="rank_tab_all", style="primary" if filter_type == 'all' else None),
    )
    markup.add(InlineKeyboardButton("🚀 Practice & Rank Up", url=f"https://t.me/{CLEAN_BOT_USERNAME}?start=rank", style="success"))
    return caption, markup

@bot.message_handler(commands=['rank'])
def rank_command(m):
    if is_maintenance() and not is_admin(m.from_user.id):
        return bot.reply_to(m, f"❄️ <b>UNDER MAINTENANCE</b> ❄️\n\n{html.escape(get_maintenance_msg())}", parse_mode="HTML")

    filter_type = 'daily'
    top10, total_players, total_xp = get_leaderboard_data(filter_type)
    caption, markup = build_rank_caption_and_markup(filter_type, top10, total_players, total_xp)

    try:
        img_buf = generate_rank_chart_image(filter_type, top10)
        bot.send_photo(m.chat.id, photo=img_buf, caption=caption, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        print(f"/rank image error: {e}")
        bot.send_message(m.chat.id, caption, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("rank_tab_"))
def handle_rank_tab_switch(call):
    if is_maintenance() and not is_admin(call.from_user.id):
        return bot.answer_callback_query(call.id, "❄️ Bot is under maintenance!", show_alert=True)

    filter_type = call.data.replace("rank_tab_", "")
    if filter_type not in ("daily", "weekly", "all"):
        return bot.answer_callback_query(call.id)

    key = (call.message.chat.id, call.message.message_id)
    now = time.time()
    if now - rank_cooldowns.get(key, 0) < 2.0:
        return bot.answer_callback_query(call.id, "⏳ Please wait a moment...")
    rank_cooldowns[key] = now

    top10, total_players, total_xp = get_leaderboard_data(filter_type)
    caption, markup = build_rank_caption_and_markup(filter_type, top10, total_players, total_xp)

    try:
        img_buf = generate_rank_chart_image(filter_type, top10)
        media = InputMediaPhoto(media=img_buf, caption=caption, parse_mode="HTML")
        bot.edit_message_media(
            media=media,
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            reply_markup=markup
        )
        bot.answer_callback_query(call.id, f"❄️ Switched to {filter_type.capitalize()}!")
    except Exception as e:
        if "message is not modified" in str(e).lower():
            bot.answer_callback_query(call.id, "Already viewing this tab!")
        else:
            print(f"Rank tab switch error: {e}")
            try:
                bot.edit_message_caption(
                    caption=caption,
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    reply_markup=markup,
                    parse_mode="HTML"
                )
            except Exception:
                pass
            bot.answer_callback_query(call.id)

# ==========================================
# 📊 ADMIN ANALYTICS (/stats) & MAINTENANCE HANDLERS
# ==========================================
@bot.message_handler(commands=['stats'])
def admin_stats_command(m):
    if not is_admin(m.from_user.id):
        return

    users = db_data.get('users', {})
    questions_docs = db_data.get('questions', [])
    logs = db_data.get('logs', [])

    total_users = len(users)
    today = get_ist_today()
    now = time.time()

    active_today = sum(1 for u in users.values() if u.get('last_active_date') == today)
    active_week_uids = {str(l['uid']) for l in logs if l.get('ts', 0) > (now - 604800)}
    active_week = len(active_week_uids)

    en_q = sum(len(d.get('data', [])) for d in questions_docs if d.get('medium', 'hi') == 'en')
    hi_q = sum(len(d.get('data', [])) for d in questions_docs if d.get('medium', 'hi') != 'en')
    total_q = en_q + hi_q
    total_chapters = len(questions_docs)

    total_quizzes = sum(u.get('stats', {}).get('quizzes_played', 0) for u in users.values())
    total_corr = sum(u.get('stats', {}).get('total_correct', 0) for u in users.values())
    total_wrong = sum(u.get('stats', {}).get('total_wrong', 0) for u in users.values())
    total_ans = total_corr + total_wrong
    avg_acc = round((total_corr / total_ans) * 100, 1) if total_ans > 0 else 0

    maint_txt = "🔴 ON" if is_maintenance() else "🟢 OFF (Live)"

    cur_month = get_ist_month()
    bw_obj = db_data.get('settings', {}).get('bandwidth', {})
    bw_bytes = int(bw_obj.get('bytes', 0)) if bw_obj.get('month') == cur_month else 0
    bw_pct = round((bw_bytes / (5.0 * 1024 * 1024 * 1024)) * 100.0, 2)
    bw_str = f"{format_bandwidth(bw_bytes)} / 5 GB ({bw_pct}%)"

    msg = (
        f"📊 <b>BSEB QUIZ PRO — ADMIN ANALYTICS</b>\n\n"
        f"<blockquote>👥 <b>Total Users:</b> <code>{total_users:,}</code>\n"
        f"🔥 <b>Active Today:</b> <code>{active_today:,}</code>\n"
        f"📅 <b>Active (7 Days):</b> <code>{active_week:,}</code></blockquote>\n\n"
        f"<blockquote>📚 <b>Total Questions:</b> <code>{total_q:,}</code> ({total_chapters} chapters)\n"
        f"🇬🇧 <b>English Medium:</b> <code>{en_q:,}</code>  •  🇮🇳 <b>Hindi:</b> <code>{hi_q:,}</code></blockquote>\n\n"
        f"<blockquote>🎯 <b>Quizzes Played:</b> <code>{total_quizzes:,}</code>\n"
        f"✅ <b>Answers Logged:</b> <code>{total_ans:,}</code> ({avg_acc}% Avg Accuracy)</blockquote>\n\n"
        f"⚔️ <b>Live 1v1 Rooms:</b> <code>{len(battle_rooms)}</code>   •   👥 <b>Live Group Quizzes:</b> <code>{len(active_group_quizzes)}</code>\n"
        f"📶 <b>Est. Bandwidth ({cur_month}):</b> <code>{bw_str}</code>\n"
        f"📡 <b>Maintenance:</b> {maint_txt}"
    )
    bot.send_message(m.chat.id, msg, parse_mode="HTML")

@bot.message_handler(commands=['maintenance'])
def maintenance_command(m):
    if not is_admin(m.from_user.id):
        return
    parts = m.text.split(maxsplit=2)
    if len(parts) >= 2:
        cmd = parts[1].lower()
        if cmd == 'on':
            db_data['settings']['maintenance'] = True
            if len(parts) == 3 and parts[2].strip():
                db_data['settings']['maintenance_msg'] = parts[2].strip()
            save_db(db_data)
            bot.reply_to(m, f"🔴 <b>Maintenance Mode TURNED ON!</b>\n\n💬 Message: <i>{html.escape(get_maintenance_msg())}</i>", parse_mode="HTML")
            return
        elif cmd == 'off':
            db_data['settings']['maintenance'] = False
            save_db(db_data)
            bot.reply_to(m, "🟢 <b>Maintenance Mode TURNED OFF!</b>\nBot & WebApp are now live for everyone.", parse_mode="HTML")
            return
        elif cmd == 'msg' and len(parts) == 3:
            db_data['settings']['maintenance_msg'] = parts[2].strip()
            save_db(db_data)
            bot.reply_to(m, f"✅ <b>Maintenance Message Updated!</b>\n\n<i>{html.escape(get_maintenance_msg())}</i>", parse_mode="HTML")
            return

    text, markup = get_maint_panel()
    bot.send_message(m.chat.id, text, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("maint_"))
def handle_maint_callbacks(call):
    if not is_admin(call.from_user.id):
        return bot.answer_callback_query(call.id, "⛔ Admin Only!", show_alert=True)

    if call.data == "maint_on":
        db_data['settings']['maintenance'] = True
        save_db(db_data)
        bot.answer_callback_query(call.id, "🔴 Maintenance Turned ON!")
        text, markup = get_maint_panel()
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif call.data == "maint_off":
        db_data['settings']['maintenance'] = False
        save_db(db_data)
        bot.answer_callback_query(call.id, "🟢 Maintenance Turned OFF!")
        text, markup = get_maint_panel()
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif call.data == "maint_edit_msg":
        waiting_for_maint_msg.add(str(call.from_user.id))
        bot.answer_callback_query(call.id, "Send new maintenance message!")
        bot.send_message(call.message.chat.id, "✏️ <b>Send the new Maintenance Message now:</b>\n<i>(Send /cancel to abort)</i>", parse_mode="HTML")

@bot.message_handler(func=lambda m: str(m.from_user.id) in waiting_for_maint_msg and m.chat.type == 'private')
def receive_maint_msg(m):
    uid = str(m.from_user.id)
    waiting_for_maint_msg.discard(uid)
    if m.text and m.text.strip().lower() == '/cancel':
        return bot.reply_to(m, "❌ Cancelled.")
    if m.text and m.text.strip():
        db_data['settings']['maintenance_msg'] = m.text.strip()
        save_db(db_data)
        text, markup = get_maint_panel()
        bot.send_message(m.chat.id, f"✅ Message Updated!\n\n{text}", reply_markup=markup, parse_mode="HTML")

# ==========================================
# 👥 ADVANCED GROUP QUIZ ENGINE (ENGLISH ONLY + MATH PHOTO + TIMER + XP SYNC)
# ==========================================
active_group_quizzes = {}
group_setup_sessions = {}
active_polls = {}
group_quiz_lock = threading.Lock()

MIN_READY_PLAYERS = 2
AUTO_PAUSE_EMPTY_LIMIT = 3

def build_quiz_tree(admin_lang='en'):
    tree = {}
    for doc in db_data.get('questions', []):
        if doc.get('medium', 'hi') != admin_lang:
            continue

        path = doc.get('path', [])
        if not path: continue
        if admin_lang == 'en' and not is_english_path(path):
            continue

        current = tree
        for raw_p in path:
            p_str = raw_p.strip()
            if p_str.lower() == 'class 12': p_str = 'Class 12'

            matched_key = p_str
            for existing_key in current.keys():
                if not existing_key.startswith('_') and existing_key.lower() == p_str.lower():
                    matched_key = existing_key
                    break

            if matched_key not in current: current[matched_key] = {}
            current = current[matched_key]

        current['_is_leaf'] = True
        current['_questions'] = current.get('_questions', []) + doc.get('data', [])
    return tree

def get_all_questions_from_node(node):
    qs = []
    if '_questions' in node: qs.extend(node['_questions'])
    for k, v in node.items():
        if not k.startswith('_'): qs.extend(get_all_questions_from_node(v))
    return qs

def get_count_buttons(total_qs):
    if total_qs <= 10: return [total_qs]
    step = int(round(total_qs / 5.0 / 10.0)) * 10
    if step < 10: step = 10
    counts = []
    for i in range(1, 6):
        val = i * step
        if val < total_qs and val not in counts: counts.append(val)
    if total_qs not in counts: counts.append(total_qs)
    return counts

@bot.message_handler(commands=['quiz'])
def setup_group_quiz(m):
    if is_maintenance() and not is_admin(m.from_user.id):
        return bot.reply_to(m, f"❄️ <b>UNDER MAINTENANCE</b> ❄️\n\n{html.escape(get_maintenance_msg())}", parse_mode="HTML")

    if m.chat.type not in ['group', 'supergroup']:
        return bot.reply_to(m, "⚠️ This command is only for Groups. Use the Menu to play in private chat.")
    try:
        member = bot.get_chat_member(m.chat.id, m.from_user.id)
        if member.status not in ['administrator', 'creator'] and not is_admin(m.from_user.id):
            return bot.reply_to(m, "⚠️ <b>Only Group Admins can start a quiz!</b>", parse_mode="HTML")
    except: pass

    if m.chat.id in active_group_quizzes:
        return bot.reply_to(m, "⚠️ A quiz is already active or waiting in this group! Stop it using /stopquiz")

    admin_lang = 'en'
    tree = build_quiz_tree(admin_lang)
    if not tree:
        return bot.reply_to(m, "❌ No English Medium questions available in database right now.")

    root_keys = get_ordered_keys('en', [], [k for k in tree.keys() if not k.startswith('_')])
    start_path = [root_keys[0]] if (len(root_keys) == 1 and '_questions' not in tree[root_keys[0]]) else []

    group_setup_sessions[m.chat.id] = {
        "admin_id": m.from_user.id,
        "admin_lang": admin_lang,
        "nav_path": list(start_path),
        "root_depth": len(start_path),
        "from_mix": False,
        "selected_qs": [],
        "topic_name": ""
    }
    show_nav_menu(m.chat.id, is_new=True)

def show_nav_menu(chat_id, message_id=None, is_new=False):
    session = group_setup_sessions[chat_id]
    session['from_mix'] = False
    tree = build_quiz_tree('en')
    node = tree
    for p in session['nav_path']: node = node.get(p, {})

    raw_keys = [k for k in node.keys() if not k.startswith('_')]
    keys = get_ordered_keys('en', session['nav_path'], raw_keys)
    markup = InlineKeyboardMarkup()

    if len(session['nav_path']) > 0:
        markup.add(InlineKeyboardButton("🔀 Random Mix from Here", callback_data="gq_action_mix", style="danger"))

    for idx, k in enumerate(keys):
        markup.add(InlineKeyboardButton(f"📁 {k}", callback_data=f"gq_nav_{idx}", style="primary"))

    can_go_back = len(session['nav_path']) > session.get('root_depth', 0)
    if can_go_back:
        markup.row(
            InlineKeyboardButton("🔙 Back", callback_data="gq_action_back", style="success"),
            InlineKeyboardButton("❌ Cancel", callback_data="gq_action_cancel", style="danger")
        )
    else:
        markup.add(InlineKeyboardButton("❌ Cancel Setup", callback_data="gq_action_cancel", style="danger"))

    current_dir = session['nav_path'][-1] if session['nav_path'] else "English Archives"
    text = (
        f"⚙️  <b>𝗚𝗥𝗢𝗨𝗣 𝗤𝗨𝗜𝗭 𝗦𝗘𝗧𝗨𝗣</b>\n\n"
        f"📂 <b>Folder:</b> <code>{html.escape(current_dir)}</code>\n\n"
        f"<i>Select a topic to begin:</i>"
    )

    if is_new: bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
    else: bot.edit_message_text(text, chat_id, message_id, reply_markup=markup, parse_mode="HTML")

def show_count_menu(chat_id, message_id):
    session = group_setup_sessions[chat_id]
    total_qs = len(session['selected_qs'])

    if total_qs == 0:
        return bot.edit_message_text("❌ No questions found in this section.", chat_id, message_id)

    counts = get_count_buttons(total_qs)
    markup = InlineKeyboardMarkup()

    row = []
    for c in counts:
        row.append(InlineKeyboardButton(f"{c} Qs", callback_data=f"gq_cnt_{c}", style="primary"))
        if len(row) == 2:
            markup.row(*row); row = []
    if row: markup.row(*row)

    markup.add(InlineKeyboardButton("🔙 Back to Folders", callback_data="gq_action_back", style="danger"))
    text = (
        f"⚙️  <b>𝗦𝗧𝗘𝗣 𝟮  •  𝗤𝗨𝗘𝗦𝗧𝗜𝗢𝗡𝗦</b>\n\n"
        f"<blockquote>📘 <b>Topic:</b> {html.escape(session['topic_name'])}\n"
        f"📊 <b>Available:</b> {total_qs} Questions</blockquote>"
    )
    bot.edit_message_text(text, chat_id, message_id, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("gq_"))
def handle_group_setup(call):
    chat_id = call.message.chat.id
    if chat_id not in group_setup_sessions or group_setup_sessions[chat_id]['admin_id'] != call.from_user.id:
        return bot.answer_callback_query(call.id, "⚠️ Only the admin who started the setup can click this!", show_alert=True)

    session = group_setup_sessions[chat_id]
    action = call.data

    if action == "gq_action_cancel":
        group_setup_sessions.pop(chat_id, None)
        bot.answer_callback_query(call.id, "Setup Cancelled")
        try: bot.delete_message(chat_id, call.message.message_id)
        except: bot.edit_message_text("❌ Quiz setup cancelled.", chat_id, call.message.message_id)
        return

    if action.startswith("gq_nav_"):
        idx = int(action.split("_")[2])
        tree = build_quiz_tree('en')
        node = tree
        for p in session['nav_path']: node = node.get(p, {})
        raw_keys = [k for k in node.keys() if not k.startswith('_')]
        keys = get_ordered_keys('en', session['nav_path'], raw_keys)

        if idx < len(keys):
            selected_folder = keys[idx]
            session['nav_path'].append(selected_folder)
            session['from_mix'] = False

            new_node = node[selected_folder]
            sub_keys = [k for k in new_node.keys() if not k.startswith('_')]

            if not sub_keys and '_questions' in new_node:
                session['selected_qs'] = new_node['_questions']
                session['topic_name'] = selected_folder
                show_count_menu(chat_id, call.message.message_id)
            else:
                show_nav_menu(chat_id, call.message.message_id)

    elif action == "gq_action_back":
        if session.get('from_mix'):
            session['from_mix'] = False
            show_nav_menu(chat_id, call.message.message_id)
        elif len(session['nav_path']) > session.get('root_depth', 0):
            session['nav_path'].pop()
            show_nav_menu(chat_id, call.message.message_id)

    elif action == "gq_action_mix":
        tree = build_quiz_tree('en')
        node = tree
        for p in session['nav_path']: node = node.get(p, {})
        session['selected_qs'] = get_all_questions_from_node(node)
        session['from_mix'] = True
        last_name = session['nav_path'][-1] if session['nav_path'] else "All Topics"
        session['topic_name'] = f"{last_name} (Mix)"
        show_count_menu(chat_id, call.message.message_id)

    elif action.startswith("gq_cnt_"):
        session['count'] = int(action.split("_")[2])
        markup = InlineKeyboardMarkup()
        markup.row(InlineKeyboardButton("15s", callback_data="gq_time_15", style="primary"), InlineKeyboardButton("30s", callback_data="gq_time_30", style="primary"))
        markup.row(InlineKeyboardButton("45s", callback_data="gq_time_45", style="primary"), InlineKeyboardButton("60s", callback_data="gq_time_60", style="primary"))
        text = (
            f"⚙️  <b>𝗦𝗧𝗘𝗣 𝟯  •  𝗧𝗜𝗠𝗘𝗥</b>\n\n"
            f"<blockquote>📘 <b>Topic:</b> {html.escape(session['topic_name'])}\n"
            f"🔢 <b>Questions:</b> {session['count']}</blockquote>"
        )
        bot.edit_message_text(text, chat_id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif action.startswith("gq_time_"):
        session['time'] = int(action.split("_")[2])
        try: bot.delete_message(chat_id, call.message.message_id)
        except: pass
        start_group_quiz(chat_id)

def build_ready_lobby_ui(quiz):
    ready_count = len(quiz['ready_users'])
    safe_topic = html.escape(quiz['topic_name'])
    total_q = len(quiz['questions'])

    if ready_count == 0:
        players_txt = "<i>Waiting for players to join...</i>"
    else:
        players_txt = "\n".join([f"• <b>{html.escape(name)}</b> ✅" for name in quiz['ready_users'].values()])

    text = (
        f"📣  <b>𝗚𝗥𝗢𝗨𝗣 𝗤𝗨𝗜𝗭 𝗟𝗢𝗕𝗕𝗬</b>  📣\n\n"
        f"<blockquote>📘 <b>Topic:</b> {safe_topic}\n"
        f"📝 <b>Questions:</b> {total_q}   •   ⏱ <b>Timer:</b> {quiz['timer']}s / Q</blockquote>\n\n"
        f"👥 <b>Ready Players ({ready_count}/{MIN_READY_PLAYERS} min):</b>\n"
        f"{players_txt}\n\n"
        f"⚡ <i>The quiz will start automatically once {MIN_READY_PLAYERS} players are ready!</i>"
    )
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton(f"✅ I am Ready ({ready_count}/{MIN_READY_PLAYERS})", callback_data="gql_ready", style="success"))
    markup.add(InlineKeyboardButton("❌ Cancel Quiz", callback_data="gql_cancel", style="danger"))
    return text, markup

def start_group_quiz(chat_id):
    session = group_setup_sessions.pop(chat_id, None)
    if not session: return

    selected_qs = list(session['selected_qs'])
    random.shuffle(selected_qs)
    final_qs = selected_qs[:session['count']]

    quiz = {
        "questions": final_qs,
        "current_idx": 0,
        "last_sent_idx": -1,
        "timer": session['time'],
        "scores": {},
        "topic_name": session['topic_name'],
        "admin_id": session['admin_id'],
        "status": "waiting_ready",
        "ready_users": {},
        "consec_empty": 0,
        "current_poll_votes": 0,
        "run_token": 1
    }

    with group_quiz_lock:
        active_group_quizzes[chat_id] = quiz

    text, markup = build_ready_lobby_ui(quiz)
    msg = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
    quiz['lobby_msg_id'] = msg.message_id

@bot.callback_query_handler(func=lambda call: call.data.startswith("gql_"))
def handle_group_live_callbacks(call):
    chat_id = call.message.chat.id
    uid = call.from_user.id
    fname = (call.from_user.first_name or "Player").replace('@', '').strip() or "Player"
    action = call.data

    if action == "gql_ready":
        start_now = False
        new_token = 0
        lobby_text = None
        lobby_markup = None
        ready_names_str = ""
        safe_topic = ""
        total_q = 0
        q_timer = 15

        with group_quiz_lock:
            quiz = active_group_quizzes.get(chat_id)
            if not quiz or quiz['status'] != 'waiting_ready':
                return bot.answer_callback_query(call.id, "⚠️ This lobby is no longer active.", show_alert=True)

            if uid in quiz['ready_users']:
                return bot.answer_callback_query(call.id, "✅ You are already marked Ready!")

            quiz['ready_users'][uid] = fname
            ready_count = len(quiz['ready_users'])

            if ready_count >= MIN_READY_PLAYERS:
                quiz['status'] = 'running'
                quiz['run_token'] += 1
                new_token = quiz['run_token']
                start_now = True
                ready_names_str = ", ".join([f"<b>{html.escape(n)}</b>" for n in quiz['ready_users'].values()])
                safe_topic = html.escape(quiz['topic_name'])
                total_q = len(quiz['questions'])
                q_timer = quiz['timer']
            else:
                lobby_text, lobby_markup = build_ready_lobby_ui(quiz)

        if start_now:
            bot.answer_callback_query(call.id, "🚀 Minimum players reached! Starting quiz...")
            start_msg = (
                f"🚀  <b>𝗚𝗥𝗢𝗨𝗣 𝗤𝗨𝗜𝗭 𝗦𝗧𝗔𝗥𝗧𝗜𝗡𝗚!</b>  🚀\n\n"
                f"<blockquote>📘 <b>Topic:</b> {safe_topic}\n"
                f"📝 <b>Questions:</b> {total_q}   •   ⏱ <b>Timer:</b> {q_timer}s / Q</blockquote>\n\n"
                f"👥 <b>Players Ready:</b> {ready_names_str}\n\n"
                f"⚡ <i>First question dropping in 3 seconds... (+2 XP per correct answer!)</i>"
            )
            try:
                bot.edit_message_text(start_msg, chat_id, call.message.message_id, parse_mode="HTML")
            except:
                bot.send_message(chat_id, start_msg, parse_mode="HTML")
            threading.Timer(3.0, send_next_group_question, args=[chat_id, new_token]).start()
        else:
            bot.answer_callback_query(call.id, f"✅ You're Ready! Waiting for {MIN_READY_PLAYERS - len(quiz['ready_users'])} more player...")
            try:
                bot.edit_message_text(lobby_text, chat_id, call.message.message_id, reply_markup=lobby_markup, parse_mode="HTML")
            except:
                pass

    elif action == "gql_resume":
        resumed = False
        new_token = 0
        next_q_num = 1
        with group_quiz_lock:
            quiz = active_group_quizzes.get(chat_id)
            if not quiz or quiz['status'] != 'paused':
                return bot.answer_callback_query(call.id, "⚠️ Quiz is not paused.", show_alert=True)
            quiz['status'] = 'running'
            quiz['consec_empty'] = 0
            quiz['run_token'] += 1
            new_token = quiz['run_token']
            next_q_num = quiz['current_idx'] + 1
            resumed = True

        if resumed:
            bot.answer_callback_query(call.id, "▶️ Resuming quiz!")
            resume_msg = (
                f"▶️  <b>𝗤𝗨𝗜𝗭 𝗥𝗘𝗦𝗨𝗠𝗘𝗗!</b>  ▶️\n\n"
                f"👤 <b>Resumed by:</b> {html.escape(fname)}\n"
                f"⚡ <i>Question {next_q_num} dropping in 3 seconds...</i>"
            )
            try:
                bot.edit_message_text(resume_msg, chat_id, call.message.message_id, parse_mode="HTML")
            except:
                bot.send_message(chat_id, resume_msg, parse_mode="HTML")
            threading.Timer(3.0, send_next_group_question, args=[chat_id, new_token]).start()

    elif action in ("gql_cancel", "gql_end"):
        is_group_admin = is_admin(uid)
        if not is_group_admin:
            try:
                member = bot.get_chat_member(chat_id, uid)
                is_group_admin = member.status in ['administrator', 'creator']
            except:
                pass
        if not is_group_admin:
            return bot.answer_callback_query(call.id, "⚠️ Only Group Admins can stop or cancel the quiz!", show_alert=True)

        if action == "gql_cancel":
            with group_quiz_lock:
                quiz = active_group_quizzes.get(chat_id)
                if quiz and quiz['status'] == 'waiting_ready':
                    active_group_quizzes.pop(chat_id, None)
            bot.answer_callback_query(call.id, "❌ Quiz Cancelled")
            try:
                bot.edit_message_text("❌ <b>Quiz lobby was cancelled by an admin.</b>", chat_id, call.message.message_id, parse_mode="HTML")
            except:
                pass
        elif action == "gql_end":
            bot.answer_callback_query(call.id, "🛑 Ending quiz...")
            try:
                bot.edit_message_text("🛑 <b>Quiz ended by admin. Calculating final results...</b>", chat_id, call.message.message_id, parse_mode="HTML")
            except:
                pass
            finish_group_quiz(chat_id)

def send_next_group_question(chat_id, token):
    with group_quiz_lock:
        quiz = active_group_quizzes.get(chat_id)
        if not quiz or quiz['status'] != 'running' or quiz['run_token'] != token:
            return
        idx = quiz['current_idx']
        total_q = len(quiz['questions'])
        if idx >= total_q:
            should_finish = True
        else:
            should_finish = False
            q = quiz['questions'][idx]
            q_timer = quiz['timer']
            quiz['current_poll_votes'] = 0
            quiz['last_sent_idx'] = idx
            quiz['current_idx'] += 1

    if should_finish:
        return finish_group_quiz(chat_id)

    has_math = question_has_math(q)
    sent_math_photo = False

    if has_math:
        try:
            card_buf = generate_math_question_card(idx + 1, total_q, q['q'], q['opts'])
            bot.send_photo(chat_id, photo=card_buf)
            sent_math_photo = True
        except Exception as e:
            print(f"Math photo render fallback in {chat_id}: {e}")
            sent_math_photo = False

    if sent_math_photo:
        q_text = f"📝 Question {idx + 1}/{total_q} — Choose the correct option from the image above:"
        safe_opts = ["Option A", "Option B", "Option C", "Option D"][:len(q['opts'])]
    else:
        raw_q = latex_to_unicode(q['q']) if has_math else str(q['q'])
        q_text = f"📝 Question {idx + 1}/{total_q}\n\n{raw_q}"
        if len(q_text) > 300: q_text = q_text[:295] + "..."

        safe_opts = []
        for opt in q['opts']:
            opt_str = (latex_to_unicode(opt) if has_math else str(opt)).strip()
            if not opt_str: opt_str = "-"
            if len(opt_str) > 100: opt_str = opt_str[:97] + "..."
            safe_opts.append(opt_str)

    try:
        sent_at = time.time()
        msg = bot.send_poll(
            chat_id=chat_id,
            question=q_text,
            options=safe_opts,
            type='quiz',
            correct_option_id=q['ans'],
            is_anonymous=False,
            open_period=q_timer
        )
        active_polls[msg.poll.id] = {
            "chat_id": chat_id,
            "correct_id": q['ans'],
            "q_idx": idx,
            "sent_at": sent_at,
            "timer": q_timer
        }
        threading.Timer(q_timer + 2.0, on_group_question_timeout, args=[chat_id, token]).start()
    except Exception as e:
        print(f"POLL SEND ERROR in Group {chat_id}: {e}")
        bot.send_message(chat_id, "❌ Error sending a specific question (Probably too long). Ending quiz prematurely to save progress.")
        finish_group_quiz(chat_id)

def on_group_question_timeout(chat_id, token):
    action_to_take = "next"
    safe_topic = ""
    progress_idx = 0
    total_q = 0

    with group_quiz_lock:
        quiz = active_group_quizzes.get(chat_id)
        if not quiz or quiz['status'] != 'running' or quiz['run_token'] != token:
            return

        if quiz['current_poll_votes'] == 0:
            quiz['consec_empty'] += 1
        else:
            quiz['consec_empty'] = 0

        if quiz['current_idx'] >= len(quiz['questions']):
            action_to_take = "finish"
        elif quiz['consec_empty'] >= AUTO_PAUSE_EMPTY_LIMIT:
            quiz['status'] = 'paused'
            quiz['run_token'] += 1
            safe_topic = html.escape(quiz['topic_name'])
            progress_idx = quiz['current_idx']
            total_q = len(quiz['questions'])
            action_to_take = "pause"

    if action_to_take == "finish":
        finish_group_quiz(chat_id)
    elif action_to_take == "pause":
        pause_text = (
            f"⏸️  <b>𝗤𝗨𝗜𝗭 𝗣𝗔𝗨𝗦𝗘𝗗</b>  ⏸️\n\n"
            f"<blockquote>📘 <b>Topic:</b> {safe_topic}\n"
            f"📊 <b>Progress:</b> {progress_idx}/{total_q} Questions</blockquote>\n\n"
            f"😴 <i>No responses were received for {AUTO_PAUSE_EMPTY_LIMIT} consecutive questions.</i>\n"
            f"⚡ <i>Tap <b>Resume Quiz</b> below to continue from Question {progress_idx + 1}!</i>"
        )
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("▶️ Resume Quiz", callback_data="gql_resume", style="success"))
        markup.add(InlineKeyboardButton("🛑 End & Show Results", callback_data="gql_end", style="danger"))
        try:
            bot.send_message(chat_id, pause_text, reply_markup=markup, parse_mode="HTML")
        except Exception as e:
            print(f"Pause message error: {e}")
    else:
        send_next_group_question(chat_id, token)

@bot.poll_answer_handler()
def handle_group_poll_answer(poll_answer):
    poll_id = poll_answer.poll_id
    if poll_id in active_polls:
        data = active_polls[poll_id]
        chat_id = data['chat_id']
        uid = poll_answer.user.id
        fname = (poll_answer.user.first_name or "Player").replace('@', '').strip() or "Player"
        if poll_answer.option_ids:
            now = time.time()
            q_timer = float(data.get('timer', 30))
            elapsed = max(0.2, min(now - data.get('sent_at', now), q_timer))
            with group_quiz_lock:
                quiz = active_group_quizzes.get(chat_id)
                if quiz:
                    if data.get('q_idx') == quiz.get('last_sent_idx'):
                        quiz['current_poll_votes'] += 1
                    quiz['consec_empty'] = 0

                    if uid not in quiz['scores']:
                        quiz['scores'][uid] = {
                            "name": fname,
                            "correct": 0,
                            "wrong": 0,
                            "attempted": 0,
                            "total_time": 0.0
                        }
                    rec = quiz['scores'][uid]
                    rec['name'] = fname
                    rec['attempted'] += 1
                    rec['total_time'] += elapsed
                    if poll_answer.option_ids[0] == data['correct_id']:
                        rec['correct'] += 1
                    else:
                        rec['wrong'] += 1

@bot.message_handler(commands=['stopquiz'])
def stop_group_quiz(m):
    if m.chat.type in ['group', 'supergroup']:
        try:
            member = bot.get_chat_member(m.chat.id, m.from_user.id)
            if member.status in ['administrator', 'creator'] or is_admin(m.from_user.id):
                with group_quiz_lock:
                    quiz = active_group_quizzes.get(m.chat.id)
                    status = quiz['status'] if quiz else None
                    if status == 'waiting_ready':
                        active_group_quizzes.pop(m.chat.id, None)
                if status == 'waiting_ready':
                    bot.reply_to(m, "🛑 Quiz lobby cancelled by admin.")
                elif status in ('running', 'paused'):
                    bot.reply_to(m, "🛑 Admin stopped the quiz! Calculating final scores...")
                    finish_group_quiz(m.chat.id)
                else:
                    bot.reply_to(m, "⚠️ No active quiz in this group right now.")
        except: pass

def finish_group_quiz(chat_id):
    with group_quiz_lock:
        if chat_id not in active_group_quizzes: return
        quiz = active_group_quizzes.pop(chat_id)
        quiz['run_token'] += 1

    # Rank by: highest correct answers -> lowest total attempted time -> fewest wrong
    sorted_players = sorted(
        quiz['scores'].items(),
        key=lambda item: (-item[1]['correct'], item[1]['total_time'], item[1]['wrong'])
    )

    # Sync +2 XP per correct answer & stats to main DB (works even for users who never /started bot)
    now = time.time()
    db_dirty = False
    for uid, udata in sorted_players:
        uid_str = str(uid)
        earned_xp = udata['correct'] * 2
        u_rec = ensure_user_record(uid_str, udata['name'])
        u_rec['name'] = udata['name']
        update_user_daily_streak(u_rec, uid_str, udata['name'], award_bonus=False)

        if earned_xp > 0:
            u_rec['xp'] = u_rec.get('xp', 0) + earned_xp
            db_data['logs'].append({
                "uid": uid_str,
                "name": udata['name'],
                "score": earned_xp,
                "ts": now
            })

        st = u_rec['stats']
        st['quizzes_played'] = st.get('quizzes_played', 0) + 1
        st['total_correct'] = st.get('total_correct', 0) + udata['correct']
        st['total_wrong'] = st.get('total_wrong', 0) + udata['wrong']
        st['total_questions'] = st.get('total_questions', 0) + udata['attempted']
        db_dirty = True

    if db_dirty:
        save_db(db_data)

    total_q = len(quiz['questions'])
    safe_topic = html.escape(str(quiz['topic_name']))

    header = (
        f"🏁  <b>𝗤𝗨𝗜𝗭 𝗖𝗢𝗠𝗣𝗟𝗘𝗧𝗘𝗗</b>  🏁\n\n"
        f"<blockquote>📘 <b>Topic:</b> {safe_topic}\n"
        f"📝 <b>Questions:</b> {total_q}   •   ⏱ <b>Timer:</b> {quiz['timer']}s</blockquote>\n\n"
        f"🏆  <b>𝗙𝗜𝗡𝗔𝗟 𝗟𝗘𝗔𝗗𝗘𝗥𝗕𝗢𝗔𝗥𝗗</b>\n\n"
    )

    if not sorted_players:
        body = "<blockquote><i>Nobody attempted any questions this round!</i> 🥺</blockquote>"
    else:
        medals = ["🥇", "🥈", "🥉"]
        num_emojis = ["4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
        lines = []
        for i, (uid, u) in enumerate(sorted_players[:10]):
            clean_name = html.escape(str(u['name']).replace('@', '').strip() or "Player")
            if i == 0:
                lines.append(f"{medals[0]} <b>{clean_name}</b> — <code>{u['correct']}/{total_q}</code> 🔥")
            elif i < 3:
                lines.append(f"{medals[i]} <b>{clean_name}</b> — <code>{u['correct']}/{total_q}</code> ⚡")
            else:
                badge = num_emojis[i - 3] if (i - 3) < len(num_emojis) else f"#{i+1}"
                lines.append(f"{badge} <b>{clean_name}</b> — <code>{u['correct']}/{total_q}</code>")
        body = "<blockquote>" + "\n".join(lines) + "</blockquote>"

    msg = header + body

    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🚀 Practice & Rank Up", url=f"https://t.me/{CLEAN_BOT_USERNAME}?start=quiz", style="success"))

    keys_to_delete = [pid for pid, data in active_polls.items() if data['chat_id'] == chat_id]
    for k in keys_to_delete: active_polls.pop(k, None)

    if sorted_players:
        try:
            chart_buf = generate_group_quiz_result_image(quiz['topic_name'], total_q, quiz['timer'], sorted_players)
            if len(msg) <= 1020:
                bot.send_photo(chat_id, photo=chart_buf, caption=msg, reply_markup=markup, parse_mode="HTML")
            else:
                bot.send_photo(chat_id, photo=chart_buf)
                bot.send_message(chat_id, msg, reply_markup=markup, parse_mode="HTML")
            return
        except Exception as e:
            print(f"Group quiz chart send error: {e}")

    try: bot.send_message(chat_id, msg, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        print(f"Leaderboard send error: {e}")
        bot.send_message(chat_id, "🏁 Quiz finished! (Leaderboard display error).")

# ==========================================
# 🤖 BOT HANDLERS (Private Chat)
# ==========================================
def send_battle_invite_card(chat_id, code):
    markup = InlineKeyboardMarkup()
    battle_url = f"{WEB_APP_URL}?lang=en&battle={code}"
    markup.add(InlineKeyboardButton(f"⚔️ JOIN BATTLE #{code} ⚔️", web_app=WebAppInfo(url=battle_url), style="success"))
    msg = (
        f"⚔️ <b>1v1 FROST BATTLE CHALLENGE!</b> ❄️\n\n"
        f"<blockquote>🔑 <b>Room Code:</b> <code>{code}</code>\n"
        f"⚡ <b>Mode:</b> Speed Bonus (+3 Fast / +2 Normal)\n"
        f"🏆 <b>Winner Reward:</b> +25 Bonus XP</blockquote>\n\n"
        f"<i>Tap the button below to jump straight into the arena!</i>"
    )
    bot.send_message(chat_id, msg, reply_markup=markup, parse_mode="HTML")

def send_welcome_menu(chat_id, first_name, user_id, lang):
    markup = InlineKeyboardMarkup()
    app_url = f"{WEB_APP_URL}?lang={lang}"
    btn_text = "🧬 अभ्यास शुरू करें 🧬" if lang == 'hi' else "❄️ START WINTER EDITION ❄️"
    markup.add(InlineKeyboardButton(btn_text, web_app=WebAppInfo(url=app_url), style="success"))
    markup.add(InlineKeyboardButton("➕ Add Bot to Your Group", url=f"https://t.me/{CLEAN_BOT_USERNAME}?startgroup=true", style="success"))
    markup.row(InlineKeyboardButton("📢 STUDY MATERIAL", url=CHANNEL_LINK1, style="primary"), InlineKeyboardButton("👨‍⚕️ Help Center", url="https://t.me/errorkidk", style="primary"))
    lang_btn_text = "⚙️ भाषा बदलें (Change Lang)" if lang == 'hi' else "⚙️ Change Language"
    markup.add(InlineKeyboardButton(lang_btn_text, callback_data="show_lang_menu", style="danger"))

    try:
        photos = bot.get_user_profile_photos(user_id)
        media = photos.photos[0][-1].file_id if photos.total_count > 0 else "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"
    except Exception: media = "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"

    admin_banner = "\n⚠️ <b>[ADMIN NOTICE: Maintenance Mode is ON]</b>" if (is_admin(user_id) and is_maintenance()) else ""
    safe_name = html.escape(str(first_name))
    caption = (
        f"❄️ <b>BSEB QUIZ PRO 🧾</b> ❄️\n\n"
        f"<blockquote>👤 <b>User:</b> {safe_name}\n"
        f"🆔 <b>ID:</b> <code>{user_id}</code>\n"
        f"👑 <b>Status:</b> Premium Access\n"
        f"🌐 <b>Medium:</b> {'Hindi' if lang == 'hi' else 'English'}</blockquote>\n"
        f"<blockquote>💬 <b>BOT LIVE.</b>\nClick below to launch the mini app.</blockquote>"
        f"{admin_banner}"
    )
    try: bot.send_photo(chat_id, photo=media, caption=caption, reply_markup=markup, parse_mode="HTML")
    except: bot.send_message(chat_id, caption, reply_markup=markup, parse_mode="HTML")

@bot.message_handler(commands=['start'])
def start(m):
    if m.chat.type != 'private': return
    uid = str(m.from_user.id)

    if is_maintenance() and not is_admin(uid):
        bot.send_message(
            m.chat.id,
            f"❄️ <b>UNDER MAINTENANCE</b> ❄️\n\n<blockquote>{html.escape(get_maintenance_msg())}</blockquote>\n\n⏳ <i>Please check back in a little while!</i>",
            parse_mode="HTML"
        )
        return

    parts = m.text.split(maxsplit=1)
    battle_code = None
    if len(parts) == 2 and parts[1].strip().startswith("battle_"):
        raw_code = parts[1].strip().replace("battle_", "").strip()
        if raw_code.isdigit() and len(raw_code) == 4:
            battle_code = raw_code

    if not check_membership(int(uid)):
        if battle_code:
            pending_battles[uid] = battle_code
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("📢 Join Channel (यहाँ जुड़ें)", url=CHANNEL_LINK, style="primary"))
        markup.add(InlineKeyboardButton("🔄 Check Status", callback_data="check_sub", style="success"))
        msg_text = "🎓 <b>Welcome! / आपका स्वागत है!</b>\n\n🇬🇧 Please join our official channel to continue.\n🇮🇳 कृपया नीचे दिए गए बटन से चैनल ज्वाइन करें।"
        bot.send_message(m.chat.id, msg_text, reply_markup=markup, parse_mode="HTML")
        return

    if battle_code:
        send_battle_invite_card(m.chat.id, battle_code)
        return

    user = db_data['users'].get(uid, {})
    if 'medium' not in user:
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🇮🇳 Hindi Medium", callback_data="lang_hi", style="success"))
        markup.add(InlineKeyboardButton("🇬🇧 English Medium", callback_data="lang_en", style="primary"))
        bot.send_message(m.chat.id, "🌐 <b>Choose your Language:</b>", reply_markup=markup, parse_mode="HTML")
        return
    send_welcome_menu(m.chat.id, m.from_user.first_name, uid, user['medium'])

@bot.callback_query_handler(func=lambda call: call.data.startswith("lang_"))
def set_language(call):
    if is_maintenance() and not is_admin(call.from_user.id):
        return bot.answer_callback_query(call.id, "❄️ Bot is under maintenance!", show_alert=True)
    bot.answer_callback_query(call.id, "Language Updated!")
    uid = str(call.from_user.id)
    lang = call.data.split("_")[1]
    u = ensure_user_record(uid, call.from_user.first_name)
    u['medium'] = lang
    save_db(db_data)
    bot.delete_message(call.message.chat.id, call.message.message_id)
    send_welcome_menu(call.message.chat.id, call.from_user.first_name, uid, lang)

@bot.callback_query_handler(func=lambda call: call.data == "show_lang_menu")
def show_lang_menu_callback(call):
    if is_maintenance() and not is_admin(call.from_user.id):
        return bot.answer_callback_query(call.id, "❄️ Bot is under maintenance!", show_alert=True)
    bot.answer_callback_query(call.id)
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🇮🇳 Hindi Medium", callback_data="lang_hi", style="success"))
    markup.add(InlineKeyboardButton("🇬🇧 English Medium", callback_data="lang_en", style="primary"))
    bot.send_message(call.message.chat.id, "⚙️ <b>Update Language:</b>", reply_markup=markup, parse_mode="HTML")

@bot.message_handler(commands=['language', 'settings'])
def change_lang(m):
    if m.chat.type != 'private': return
    if is_maintenance() and not is_admin(m.from_user.id):
        return bot.send_message(m.chat.id, f"❄️ <b>UNDER MAINTENANCE</b> ❄️\n\n{html.escape(get_maintenance_msg())}", parse_mode="HTML")
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🇮🇳 Hindi Medium", callback_data="lang_hi", style="success"))
    markup.add(InlineKeyboardButton("🇬🇧 English Medium", callback_data="lang_en", style="primary"))
    bot.send_message(m.chat.id, "⚙️ <b>Update Language:</b>", reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data == "check_sub")
def callback_check(call):
    uid = str(call.from_user.id)
    if is_maintenance() and not is_admin(uid):
        return bot.answer_callback_query(call.id, "❄️ Bot is under maintenance!", show_alert=True)
    if check_membership(int(uid)):
        bot.answer_callback_query(call.id, "✅ Verified!")
        bot.delete_message(call.message.chat.id, call.message.message_id)
        pending_code = pending_battles.pop(uid, None)
        if pending_code:
            send_battle_invite_card(call.message.chat.id, pending_code)
        else:
            send_welcome_menu(call.message.chat.id, call.from_user.first_name, uid, "hi")
    else: bot.answer_callback_query(call.id, "❌ Not Joined Yet!", show_alert=True)

@bot.message_handler(commands=['broadcast', 'backup'])
def admin_commands(message):
    if not is_admin(message.from_user.id): return

    if message.text.startswith('/broadcast'):
        msg_text = message.text.split(maxsplit=1)
        if len(msg_text) < 2: return bot.reply_to(message, "⚠️ Usage: `/broadcast Your Message`")
        users = list(db_data['users'].values())
        success, blocked = 0, 0
        status_msg = bot.reply_to(message, f"🚀 Broadcasting to {len(users)} users...")
        for user in users:
            try: bot.send_message(user['_id'], f"📢 <b>ANNOUNCEMENT</b>\n\n{msg_text[1]}", parse_mode="HTML"); success += 1; time.sleep(0.1)
            except: blocked += 1
        bot.edit_message_text(f"✅ <b>Broadcast Complete!</b>\n\nSent: {success}\nFailed: {blocked}", message.chat.id, status_msg.message_id, parse_mode="HTML")

    elif message.text.startswith('/backup'):
        bot.send_message(message.chat.id, "⏳ Creating Backup...")
        try:
            file_name = f"BiharBoard_Backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            with open(file_name, "w", encoding="utf-8") as f: json.dump(db_data, f, indent=4)
            with open(file_name, "rb") as f: bot.send_document(message.chat.id, f, caption="✅ Backup DB")
            os.remove(file_name)
        except Exception as e: bot.reply_to(message, f"❌ Failed: {str(e)}")

@bot.message_handler(content_types=['document'])
def handle_docs(message):
    if not is_admin(message.from_user.id): return
    try:
        file_info = bot.get_file(message.document.file_id)
        downloaded = bot.download_file(file_info.file_path)
        content = downloaded.decode('utf-8')

        if message.caption == '/restore' and message.document.file_name.endswith('.json'):
            global db_data
            db_data = ensure_db_defaults(json.loads(content))
            bump_data_version()
            save_db(db_data)
            return bot.reply_to(message, "✅ <b>Restore Successful!</b>", parse_mode="HTML")

        meta, parsed_q = parse_txt_file(content)
        if not meta: return bot.reply_to(message, parsed_q)
        db_data['questions'] = [q for q in db_data.get('questions', []) if not (q.get('path') == meta['path'] and q.get('medium', 'hi') == meta['medium'])]
        db_data['questions'].append({"path": meta['path'], "mode": meta['mode'], "medium": meta['medium'], "data": parsed_q})
        bump_data_version()
        save_db(db_data)
        bot.reply_to(message, f"☁️ Saved in [{meta['medium'].upper()}]: {' ➔ '.join(meta['path'])}\n({len(parsed_q)} Qs)")
    except Exception as e: bot.reply_to(message, f"Error: {e}")

# ==========================================
# 🌐 API ROUTES (MAIN + FOLDER META + 1v1 BATTLE)
# ==========================================
@app.after_request
def compress_response(response):
    try:
        if (
            response.status_code != 200
            or response.direct_passthrough
            or 'Content-Encoding' in response.headers
        ):
            return response
        accept_enc = request.headers.get('Accept-Encoding', '')
        if 'gzip' not in accept_enc.lower():
            return response
        ctype = response.content_type or ''
        if not any(t in ctype for t in ('application/json', 'text/html', 'text/plain', 'text/css', 'javascript')):
            return response
        raw_data = response.get_data()
        if len(raw_data) < 500:
            return response
        compressed = gzip.compress(raw_data, compresslevel=6)
        response.set_data(compressed)
        response.headers['Content-Encoding'] = 'gzip'
        response.headers['Vary'] = 'Accept-Encoding'
        response.headers['Content-Length'] = str(len(compressed))
    except Exception:
        pass
    try:
        cl = response.headers.get('Content-Length')
        if cl and str(cl).isdigit():
            record_outbound_bytes(int(cl))
        elif not response.direct_passthrough:
            record_outbound_bytes(len(response.get_data()))
    except Exception:
        pass
    return response

@app.route('/health')
def health_check():
    return "ok", 200

@app.route('/')
def index():
    return render_template('quiz_hi.html') if request.args.get('lang', 'en') == 'hi' else render_template('quiz_en.html')

@app.route('/api/status')
def api_status():
    uid = request.args.get('uid', '')
    return jsonify({
        "maintenance": is_maintenance(),
        "message": get_maintenance_msg(),
        "is_admin": is_admin(uid),
        "data_version": get_data_version()
    })

@app.route('/api/get_data')
def get_data():
    uid = request.args.get('uid', '')
    if is_maintenance() and not is_admin(uid):
        return jsonify({"maintenance": True, "message": get_maintenance_msg()})

    req_lang = request.args.get('lang', 'hi')
    tree = {}
    for doc in db_data.get('questions', []):
        if doc.get('medium', 'hi') != req_lang: continue
        path = doc.get('path', [])
        if not path: continue
        current_level = tree
        for p in path[:-1]:
            if p not in current_level: current_level[p] = {}
            current_level = current_level[p]
        current_level[path[-1]] = {"data": doc['data'], "mode": doc.get('mode', 'normal')}
    return jsonify(tree)

@app.route('/api/folder_meta')
def get_folder_meta():
    lang = request.args.get('lang', 'en')
    prefix = f"{lang}::"
    meta = db_data.get('folder_meta', {})
    orders = {k[len(prefix):]: v for k, v in meta.get('orders', {}).items() if k.startswith(prefix)}
    tags = {k[len(prefix):]: v for k, v in meta.get('tags', {}).items() if k.startswith(prefix)}
    return jsonify({"orders": orders, "tags": tags})

@app.route('/api/admin/folder_meta', methods=['POST'])
def update_folder_meta():
    data = request.json or {}
    if not is_admin(data.get('uid')):
        return jsonify({"error": "Unauthorized"}), 403

    lang = str(data.get('lang', 'en'))
    action = str(data.get('action', ''))
    meta = db_data.setdefault('folder_meta', {"orders": {}, "tags": {}})
    meta.setdefault("orders", {})
    meta.setdefault("tags", {})

    if action == 'reorder':
        path_key = str(data.get('path_key', ''))
        order_list = data.get('order', [])
        if not isinstance(order_list, list):
            return jsonify({"error": "Invalid order list"}), 400
        meta['orders'][f"{lang}::{path_key}"] = [str(x) for x in order_list]
        save_db(db_data)
        return jsonify({"status": "ok"})

    elif action == 'set_tag':
        item_key = str(data.get('item_key', ''))
        tag_text = str(data.get('text', '')).strip()[:18]
        tag_color = str(data.get('color', 'gold')).strip().lower()
        full_key = f"{lang}::{item_key}"
        if not tag_text:
            meta['tags'].pop(full_key, None)
        else:
            if tag_color not in ('gold', 'cyan', 'red', 'purple', 'green'):
                tag_color = 'gold'
            meta['tags'][full_key] = {"text": tag_text.upper(), "color": tag_color}
        save_db(db_data)
        return jsonify({"status": "ok"})

    return jsonify({"error": "Unknown action"}), 400

@app.route('/api/admin/delete', methods=['POST'])
def delete_item():
    data = request.json
    if not is_admin(data.get('uid')): return jsonify({"error": "Unauthorized"})
    target_path = data.get('path', []) + [data.get('target')]
    try:
        db_data['questions'] = [q for q in db_data.get('questions', []) if not (q.get('path', [])[:len(target_path)] == target_path)]
        bump_data_version()
        save_db(db_data)
        return jsonify({"status": "deleted"})
    except Exception as e: return jsonify({"error": str(e)})

@app.route('/api/report', methods=['POST'])
def report_question():
    data = request.json or {}
    uid = str(data.get('uid', 'Unknown'))
    if is_maintenance() and not is_admin(uid):
        return jsonify({"error": "Under Maintenance"}), 503

    name = html.escape(str(data.get('name', 'Student')))
    q_text = html.escape(str(data.get('question', 'N/A')))
    opts = data.get('opts', [])
    ans_idx = data.get('ans', -1)
    reason = html.escape(str(data.get('reason', 'Not specified')))
    path_str = html.escape(" ➔ ".join(data.get('path', [])) or "Unknown / Mistakes")

    opts_formatted = ""
    for i, opt in enumerate(opts):
        mark = "✅ " if i == ans_idx else "• "
        opts_formatted += f"{mark}{html.escape(str(opt))}\n"

    report_msg = (
        f"🚩 <b>QUESTION REPORTED!</b>\n\n"
        f"👤 <b>By:</b> {name} (<code>{uid}</code>)\n"
        f"📂 <b>Path:</b> <code>{path_str}</code>\n"
        f"⚠️ <b>Reason:</b> <b>{reason}</b>\n\n"
        f"❓ <b>Question:</b>\n<blockquote>{q_text}</blockquote>\n"
        f"📋 <b>Options:</b>\n{opts_formatted}"
    )

    try:
        bot.send_message(ADMIN_ID, report_msg, parse_mode="HTML")
        return jsonify({"status": "ok"})
    except Exception as e:
        print(f"Report Send Error: {e}")
        return jsonify({"error": "Failed to send report"}), 500

# --- ⚔️ 1v1 BATTLE API ENDPOINTS ---
@app.route('/api/battle/topics')
def battle_topics():
    lang = request.args.get('lang', 'en')
    return jsonify({"topics": get_battle_topics_list(lang)})

@app.route('/api/battle/create', methods=['POST'])
def battle_create():
    data = request.json or {}
    uid = str(data.get('uid', ''))
    if is_maintenance() and not is_admin(uid):
        return jsonify({"error": "Under Maintenance"})

    name = str(data.get('name', 'Player 1'))[:24]
    photo_url = str(data.get('photo_url') or '')[:300]
    topic = str(data.get('topic', 'ALL'))
    chapter_paths = data.get('chapter_paths') or []
    folder_prefix = str(data.get('folder_prefix') or '').strip()
    topic_label = str(data.get('topic_label') or '').strip()[:42]
    lang = str(data.get('lang', 'en'))
    raw_count = data.get('count', 10)
    timer_sec = int(data.get('timer', 20))
    timer_sec = max(10, min(timer_sec, 60))

    pool = collect_battle_questions(
        topic=topic,
        lang=lang,
        chapter_paths=chapter_paths if isinstance(chapter_paths, list) else None,
        folder_prefix=folder_prefix or None
    )
    if not pool and not chapter_paths and not folder_prefix:
        pool = collect_battle_questions('ALL', lang)
    if not pool:
        return jsonify({"error": "No questions found in selected topic/chapters!"})

    random.shuffle(pool)
    if str(raw_count).strip().upper() == 'ALL' or int(raw_count or 0) <= 0:
        selected_qs = pool
    else:
        count = max(1, min(int(raw_count), len(pool)))
        selected_qs = pool[:count]
    display_topic = topic_label or ("All Mix" if topic == "ALL" else topic)

    with battle_lock:
        cleanup_old_battles()
        code = None
        for _ in range(50):
            c = str(random.randint(1000, 9999))
            if c not in battle_rooms:
                code = c
                break
        if not code:
            return jsonify({"error": "Server busy, try again!"})

        now = time.time()
        battle_rooms[code] = {
            "code": code,
            "status": "waiting",
            "topic": display_topic,
            "timer": timer_sec,
            "questions": selected_qs,
            "current_idx": 0,
            "countdown_start": 0,
            "q_start_time": 0,
            "advance_at": 0,
            "created_at": now,
            "updated_at": now,
            "xp_awarded": False,
            "winner_uid": None,
            "is_draw": False,
            "reactions": [],
            "reaction_seq": 0,
            "players": {
                uid: {
                    "uid": uid, "name": name, "photo_url": photo_url, "score": 0,
                    "correct": 0, "fast_hits": 0, "streak": 0, "xp_reward": 0, "answers": {}
                }
            }
        }

    return jsonify({
        "status": "ok",
        "code": code,
        "share_link": f"https://t.me/{CLEAN_BOT_USERNAME}?start=battle_{code}",
        "total_q": len(selected_qs),
        "topic": battle_rooms[code]["topic"]
    })

@app.route('/api/battle/join', methods=['POST'])
def battle_join():
    data = request.json or {}
    uid = str(data.get('uid', ''))
    if is_maintenance() and not is_admin(uid):
        return jsonify({"error": "Under Maintenance"})

    name = str(data.get('name', 'Player 2'))[:24]
    photo_url = str(data.get('photo_url') or '')[:300]
    code = str(data.get('code', '')).strip()

    with battle_lock:
        cleanup_old_battles()
        room = battle_rooms.get(code)
        if not room:
            return jsonify({"error": "Room not found or expired!"})

        if uid in room['players']:
            room['players'][uid]['name'] = name
            if photo_url:
                room['players'][uid]['photo_url'] = photo_url
            return jsonify({"status": "ok", "code": code})

        if room['status'] != 'waiting' or len(room['players']) >= 2:
            return jsonify({"error": "Room is already full or started!"})

        now = time.time()
        room['players'][uid] = {
            "uid": uid, "name": name, "photo_url": photo_url, "score": 0,
            "correct": 0, "fast_hits": 0, "streak": 0, "xp_reward": 0, "answers": {}
        }
        room['status'] = 'countdown'
        room['countdown_start'] = now
        room['updated_at'] = now

    return jsonify({"status": "ok", "code": code})

@app.route('/api/battle/state/<code>')
def battle_state(code):
    uid = str(request.args.get('uid', ''))
    need_save = False

    with battle_lock:
        room = battle_rooms.get(str(code).strip())
        if not room:
            return jsonify({"error": "Room expired or cancelled."})

        need_save = advance_battle_state(room)
        now = time.time()
        idx = room['current_idx']
        total_q = len(room['questions'])

        me = room['players'].get(uid)
        opp = next((p for p_uid, p in room['players'].items() if p_uid != uid), None)

        my_ans_obj = me['answers'].get(idx) if me else None
        opp_ans_obj = opp['answers'].get(idx) if opp else None

        q_payload = None
        time_left = 0
        reveal = False
        if room['status'] == 'playing' and idx < total_q:
            q_obj = room['questions'][idx]
            elapsed = now - room['q_start_time']
            time_left = max(0, int(round(room['timer'] - elapsed)))
            reveal = (my_ans_obj is not None) or (room['advance_at'] > 0)
            q_payload = {
                "q": q_obj['q'],
                "opts": q_obj['opts'],
                "ans": q_obj['ans'] if reveal else None
            }

        countdown_left = 0
        if room['status'] == 'countdown':
            countdown_left = max(1, int(round(3.0 - (now - room['countdown_start']))))

        both_done = room['advance_at'] > 0
        recent_reactions = [r for r in room.get('reactions', []) if (now - r.get('ts', 0)) <= 6.0]

        resp = {
            "status": room['status'],
            "code": room['code'],
            "topic": room['topic'],
            "timer": room['timer'],
            "total_q": total_q,
            "current_idx": min(idx, total_q - 1) if total_q else 0,
            "countdown_left": countdown_left,
            "time_left": time_left,
            "reveal": reveal,
            "both_done": both_done,
            "question": q_payload,
            "reactions": recent_reactions,
            "me": {
                "uid": me['uid'], "name": me['name'], "photo_url": me.get('photo_url', ''),
                "score": me['score'], "correct": me['correct'], "fast_hits": me['fast_hits'],
                "streak": me.get('streak', 0), "xp_reward": me['xp_reward'],
                "answered": my_ans_obj is not None,
                "choice": my_ans_obj['choice'] if my_ans_obj else None,
                "points": my_ans_obj['points'] if my_ans_obj else 0,
                "is_fast": my_ans_obj['is_fast'] if my_ans_obj else False
            } if me else None,
            "opponent": {
                "uid": opp['uid'], "name": opp['name'], "photo_url": opp.get('photo_url', ''),
                "score": opp['score'], "correct": opp['correct'], "fast_hits": opp['fast_hits'],
                "streak": opp.get('streak', 0),
                "answered": opp_ans_obj is not None,
                "choice": opp_ans_obj['choice'] if (both_done and opp_ans_obj) else None,
                "points": opp_ans_obj['points'] if (both_done and opp_ans_obj) else 0
            } if opp else None,
            "winner_uid": room.get('winner_uid'),
            "is_draw": room.get('is_draw', False)
        }

    if need_save:
        save_db(db_data)

    return jsonify(resp)

@app.route('/api/battle/answer', methods=['POST'])
def battle_answer():
    data = request.json or {}
    uid = str(data.get('uid', ''))
    code = str(data.get('code', '')).strip()
    q_idx = int(data.get('q_idx', -1))
    choice = int(data.get('choice', -1))
    need_save = False

    with battle_lock:
        room = battle_rooms.get(code)
        if not room or room['status'] != 'playing':
            return jsonify({"error": "Match not active"})
        if uid not in room['players']:
            return jsonify({"error": "Not in room"})
        if q_idx != room['current_idx'] or q_idx >= len(room['questions']):
            return jsonify({"error": "Question already moved"})

        player = room['players'][uid]
        if q_idx in player['answers']:
            prev = player['answers'][q_idx]
            return jsonify({
                "status": "already",
                "points": prev['points'],
                "is_fast": prev['is_fast'],
                "correct_ans": room['questions'][q_idx]['ans'],
                "my_score": player['score']
            })

        now = time.time()
        elapsed = now - room['q_start_time']
        correct_ans = room['questions'][q_idx]['ans']

        if choice == correct_ans:
            is_fast = elapsed <= (room['timer'] * 0.5)
            points = 3 if is_fast else 2
            player['correct'] += 1
            player['streak'] = player.get('streak', 0) + 1
            if is_fast:
                player['fast_hits'] += 1
        else:
            is_fast = False
            points = 0
            player['streak'] = 0

        player['score'] += points
        player['answers'][q_idx] = {"choice": choice, "points": points, "is_fast": is_fast}
        room['updated_at'] = now
        need_save = advance_battle_state(room)

        result = {
            "status": "ok",
            "points": points,
            "is_fast": is_fast,
            "correct_ans": correct_ans,
            "my_score": player['score']
        }

    if need_save:
        save_db(db_data)

    return jsonify(result)

@app.route('/api/battle/leave', methods=['POST'])
def battle_leave():
    data = request.json or {}
    uid = str(data.get('uid', ''))
    code = str(data.get('code', '')).strip()
    with battle_lock:
        room = battle_rooms.get(code)
        if room and room['status'] == 'waiting' and uid in room['players']:
            battle_rooms.pop(code, None)
    return jsonify({"status": "ok"})

@app.route('/api/battle/react', methods=['POST'])
def battle_react():
    data = request.json or {}
    uid = str(data.get('uid', ''))
    code = str(data.get('code', '')).strip()
    emoji = str(data.get('emoji', '')).strip()
    if emoji not in ('🔥', '😂', '😱', '👏', '🩴'):
        return jsonify({"error": "Invalid emoji"}), 400
    with battle_lock:
        room = battle_rooms.get(code)
        if not room or uid not in room.get('players', {}):
            return jsonify({"error": "Room not active"}), 404
        room['reaction_seq'] = room.get('reaction_seq', 0) + 1
        r_obj = {"id": room['reaction_seq'], "uid": uid, "emoji": emoji, "ts": time.time()}
        room.setdefault('reactions', []).append(r_obj)
        if len(room['reactions']) > 15:
            room['reactions'] = room['reactions'][-15:]
    return jsonify({"status": "ok", "id": r_obj['id']})

# --- USER SYNC & LEADERBOARD (WITH STREAKS) ---
@app.route('/api/user/sync', methods=['POST'])
def sync_user():
    data = request.json or {}
    uid, name = str(data.get('id')), data.get('name', 'Student')

    if is_maintenance() and not is_admin(uid):
        return jsonify({"maintenance": True, "message": get_maintenance_msg()})

    score_add = int(data.get('add_score', 0))
    mistakes = data.get('mistakes', [])
    solved = data.get('solved', [])
    quiz_stats = data.get('quiz_stats') or {}

    user = ensure_user_record(uid, name)
    streak_updated, streak_bonus = update_user_daily_streak(user, uid, name, award_bonus=True)

    user['xp'] = max(0, user.get('xp', 0) + score_add)
    user['name'] = name

    if score_add > 0:
        db_data['logs'].append({"uid": uid, "name": name, "score": score_add, "ts": time.time()})

    if quiz_stats.get('completed'):
        st = user['stats']
        st['quizzes_played'] = st.get('quizzes_played', 0) + 1
        st['total_correct'] = st.get('total_correct', 0) + int(quiz_stats.get('correct', 0))
        st['total_wrong'] = st.get('total_wrong', 0) + int(quiz_stats.get('wrong', 0))
        st['total_questions'] = st.get('total_questions', 0) + int(quiz_stats.get('total', 0))

    curr_mistakes = user.get('mistakes', [])
    exist = {m['q'] for m in curr_mistakes}
    new_mistakes_for_pdf = [m for m in mistakes if m['q'] not in exist and not curr_mistakes.append(m)]

    if solved: curr_mistakes = [m for m in curr_mistakes if m['q'] not in solved]
    user['mistakes'] = curr_mistakes
    save_db(db_data)

    if new_mistakes_for_pdf:
        try:
            temp_dir = tempfile.gettempdir()
            font_path = os.path.join(temp_dir, "NotoSansDevanagari-Regular.ttf")
            if not os.path.exists(font_path):
                req = urllib.request.Request('https://github.com/google/fonts/raw/main/ofl/notosansdevanagari/NotoSansDevanagari-Regular.ttf', headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req) as response, open(font_path, 'wb') as out_file: out_file.write(response.read())
            pdf = FPDF()
            pdf.add_page()
            pdf.add_font("Hindi", "", fname=font_path)
            pdf.set_font("Hindi", size=16)
            pdf.cell(200, 10, "Quiz Mistakes Report", ln=True, align='C')
            pdf.ln(10)
            for idx, m in enumerate(new_mistakes_for_pdf):
                pdf.set_font("Hindi", size=11)
                pdf.multi_cell(0, 10, f"Q{idx+1}: {m['q']}")
                pdf.set_font("Hindi", size=10)
                for i, opt in enumerate(m['opts']):
                    pdf.multi_cell(0, 8, f"{'[ CORRECT ] ' if i == m['ans'] else ' - '}{opt}")
                pdf.ln(5)
            file_name = os.path.join(temp_dir, f"Mistakes_{uid}_{int(time.time())}.pdf")
            pdf.output(file_name)
            with open(file_name, 'rb') as f: bot.send_document(uid, f, caption="🚨 **Your Quiz Analytics**")
            os.remove(file_name)
        except: pass

    stats = calculate_grade_stats(user['xp'])
    st = user['stats']
    total_att = st.get('total_correct', 0) + st.get('total_wrong', 0)
    overall_acc = round((st.get('total_correct', 0) / total_att) * 100) if total_att > 0 else 0

    return jsonify({
        "maintenance": is_maintenance(),
        "maintenance_msg": get_maintenance_msg(),
        "is_admin": is_admin(uid),
        "grade": f"Grade {stats['grade']}",
        "current_xp": stats['current_xp'],
        "req_xp": stats['req_xp'],
        "percent": stats['percent'],
        "mistake_count": len(curr_mistakes),
        "mistakes_list": curr_mistakes,
        "streak": user.get('streak', 1),
        "best_streak": user.get('best_streak', 1),
        "streak_updated": streak_updated,
        "streak_bonus": streak_bonus,
        "stats": {
            "quizzes_played": st.get('quizzes_played', 0),
            "total_correct": st.get('total_correct', 0),
            "total_wrong": st.get('total_wrong', 0),
            "total_questions": st.get('total_questions', 0),
            "accuracy": overall_acc
        }
    })

@app.route('/api/leaderboard/<filter>')
def leaderboard(filter):
    uid_req = request.args.get('uid', '')
    if is_maintenance() and not is_admin(uid_req):
        return jsonify({"maintenance": True, "message": get_maintenance_msg(), "top": [], "user": None})

    users_dict = db_data.get('users', {})

    if filter == 'all':
        users_list = sorted(list(users_dict.values()), key=lambda x: x.get('xp', 0), reverse=True)
        top_100 = [
            {
                "rank": i + 1,
                "name": u['name'],
                "score": u.get('xp', 0),
                "uid": str(u['_id']),
                "streak": int(u.get('streak', 0) or 0)
            }
            for i, u in enumerate(users_list[:100])
        ]
    else:
        time_limit = time.time() - (86400 if filter == 'daily' else 604800)
        valid_logs = [log for log in db_data.get('logs', []) if log['ts'] > time_limit]
        user_scores = {}
        for log in valid_logs:
            uid = str(log['uid'])
            if uid not in user_scores: user_scores[uid] = {"name": log['name'], "score": 0}
            user_scores[uid]['score'] += log['score']
        sorted_users = sorted(user_scores.items(), key=lambda x: x[1]['score'], reverse=True)
        top_100 = [
            {
                "rank": i + 1,
                "name": u[1]['name'],
                "score": u[1]['score'],
                "uid": u[0],
                "streak": int(users_dict.get(u[0], {}).get('streak', 0) or 0)
            }
            for i, u in enumerate(sorted_users[:100])
        ]
    return jsonify({"top": top_100, "user": next((u for u in top_100 if u['uid'] == uid_req), None)})

if __name__ == "__main__":
    setup_bot_commands()
    port = int(os.environ.get("PORT", 10000))
    t = threading.Thread(target=lambda: socketio.run(app, host="0.0.0.0", port=port, allow_unsafe_werkzeug=True))
    t.start()
    bot.infinity_polling()
