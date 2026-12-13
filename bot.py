import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from flask import Flask, render_template, request, jsonify
from flask_socketio import SocketIO, emit, join_room, leave_room
import random, string
from flask_cors import CORS
import threading, os, time
import json
import html
from datetime import datetime, timedelta
from fpdf import FPDF
import urllib.request 
import tempfile
from apscheduler.schedulers.background import BackgroundScheduler 
import pytz 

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
# 🛠️ MAINTENANCE & TIMEZONE HELPERS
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

def collect_battle_questions(topic='ALL', lang='en'):
    pool = []
    for doc in db_data.get('questions', []):
        if doc.get('medium', 'hi') != lang:
            continue
        path = doc.get('path', [])
        if lang == 'en' and not is_english_path(path):
            continue
        qs = doc.get('data', [])
        if not qs:
            continue
        if topic == 'ALL':
            pool.extend(qs)
        else:
            if any(p.strip().lower() == topic.strip().lower() for p in path):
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
            room['advance_at'] = now + 1.6
            room['updated_at'] = now

        should_advance = False
        if room['advance_at'] > 0 and now >= room['advance_at']:
            should_advance = True
        elif elapsed >= (room['timer'] + 1.5):
            should_advance = True

        if should_advance:
            for p in p_list:
                if idx not in p['answers']:
                    p['answers'][idx] = {"choice": -1, "points": 0, "is_fast": False}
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
# ⏰ BACKGROUND SCHEDULER (DAILY TOPPERS)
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

scheduler = BackgroundScheduler(timezone=tz)
scheduler.add_job(announce_daily_leaderboard, 'cron', hour=0, minute=0)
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
# 🛠️ ADMIN MAINTENANCE HANDLERS
# ==========================================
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
# 👥 ADVANCED GROUP QUIZ ENGINE (ENGLISH ONLY)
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
        # Strictly exclude Hindi medium root folder (e.g. कक्षा 12) while keeping Class 12 Hindi subject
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

    root_keys = sorted([k for k in tree.keys() if not k.startswith('_')])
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
        
    keys = sorted([k for k in node.keys() if not k.startswith('_')])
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
        keys = sorted([k for k in node.keys() if not k.startswith('_')])
        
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
                f"⚡ <i>First question dropping in 3 seconds... Best of luck!</i>"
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
        # Admin check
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

    q_text = f"📝 Question {idx + 1}/{total_q}\n\n{q['q']}"
    if len(q_text) > 300: q_text = q_text[:295] + "..."

    safe_opts = []
    for opt in q['opts']:
        opt_str = str(opt).strip()
        if not opt_str: opt_str = "-"
        if len(opt_str) > 100: opt_str = opt_str[:97] + "..."
        safe_opts.append(opt_str)

    try:
        msg = bot.send_poll(
            chat_id=chat_id,
            question=q_text,
            options=safe_opts,
            type='quiz',
            correct_option_id=q['ans'],
            is_anonymous=False,
            open_period=q_timer
        )
        active_polls[msg.poll.id] = {"chat_id": chat_id, "correct_id": q['ans'], "q_idx": idx}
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
        if poll_answer.option_ids:
            with group_quiz_lock:
                quiz = active_group_quizzes.get(chat_id)
                if quiz:
                    if data.get('q_idx') == quiz.get('last_sent_idx'):
                        quiz['current_poll_votes'] += 1
                    quiz['consec_empty'] = 0
                    if poll_answer.option_ids[0] == data['correct_id']:
                        if uid not in quiz['scores']:
                            quiz['scores'][uid] = {"name": poll_answer.user.first_name, "score": 0}
                        quiz['scores'][uid]['score'] += 1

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

    sorted_users = sorted(quiz['scores'].values(), key=lambda x: x['score'], reverse=True)
    total_q = len(quiz['questions'])
    safe_topic = html.escape(str(quiz['topic_name']))

    header = (
        f"🏁  <b>𝗤𝗨𝗜𝗭 𝗖𝗢𝗠𝗣𝗟𝗘𝗧𝗘𝗗</b>  🏁\n\n"
        f"<blockquote>📘 <b>Topic:</b> {safe_topic}\n"
        f"📝 <b>Questions:</b> {total_q}   •   ⏱ <b>Time:</b> {quiz['timer']}s</blockquote>\n\n"
        f"🏆  <b>𝗙𝗜𝗡𝗔𝗟 𝗟𝗘𝗔𝗗𝗘𝗥𝗕𝗢𝗔𝗥𝗗</b>\n\n"
    )

    if not sorted_users:
        body = "<blockquote><i>Nobody scored any points this round!</i> 🥺</blockquote>"
    else:
        medals = ["🥇", "🥈", "🥉"]
        num_emojis = ["4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
        lines = []
        for i, u in enumerate(sorted_users[:10]):
            clean_name = html.escape(str(u['name']).replace('@', '').strip() or "Player")
            pts = u['score']
            pt_lbl = "pt" if pts == 1 else "pts"
            if i == 0:
                lines.append(f"{medals[0]}  <b>{clean_name}</b>  —  <code>{pts} {pt_lbl}</code>  🔥")
            elif i < 3:
                lines.append(f"{medals[i]}  <b>{clean_name}</b>  —  <code>{pts} {pt_lbl}</code>  ⚡")
            else:
                badge = num_emojis[i - 3] if (i - 3) < len(num_emojis) else f"#{i+1}"
                lines.append(f"{badge}  <b>{clean_name}</b>  —  <code>{pts} {pt_lbl}</code>")
        body = "<blockquote>" + "\n\n".join(lines) + "</blockquote>"

    footer = (
        f"\n\n🚀 <b>Boost your rank with daily practice & live challenges!</b>\n"
        f"❄️ <i>1v1 Frost Battle & Mini App:</i> @{CLEAN_BOT_USERNAME}"
    )

    msg = header + body + footer

    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🚀 Practice & Rank Up", url=f"https://t.me/{CLEAN_BOT_USERNAME}?start=quiz", style="success"))

    keys_to_delete = [pid for pid, data in active_polls.items() if data['chat_id'] == chat_id]
    for k in keys_to_delete: active_polls.pop(k, None)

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
            save_db(db_data)
            return bot.reply_to(message, "✅ <b>Restore Successful!</b>", parse_mode="HTML")
        
        meta, parsed_q = parse_txt_file(content)
        if not meta: return bot.reply_to(message, parsed_q) 
        db_data['questions'] = [q for q in db_data.get('questions', []) if not (q.get('path') == meta['path'] and q.get('medium', 'hi') == meta['medium'])]
        db_data['questions'].append({"path": meta['path'], "mode": meta['mode'], "medium": meta['medium'], "data": parsed_q})
        save_db(db_data)
        bot.reply_to(message, f"☁️ Saved in [{meta['medium'].upper()}]: {' ➔ '.join(meta['path'])}\n({len(parsed_q)} Qs)")
    except Exception as e: bot.reply_to(message, f"Error: {e}")

# ==========================================
# 🌐 API ROUTES (MAIN + 1v1 BATTLE)
# ==========================================
@app.route('/')
def index(): 
    return render_template('quiz_hi.html') if request.args.get('lang', 'en') == 'hi' else render_template('quiz_en.html')

@app.route('/api/status')
def api_status():
    uid = request.args.get('uid', '')
    return jsonify({
        "maintenance": is_maintenance(),
        "message": get_maintenance_msg(),
        "is_admin": is_admin(uid)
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

@app.route('/api/admin/delete', methods=['POST'])
def delete_item():
    data = request.json
    if not is_admin(data.get('uid')): return jsonify({"error": "Unauthorized"})
    target_path = data.get('path', []) + [data.get('target')]
    try:
        db_data['questions'] = [q for q in db_data.get('questions', []) if not (q.get('path', [])[:len(target_path)] == target_path)]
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
    topic = str(data.get('topic', 'ALL'))
    lang = str(data.get('lang', 'en'))
    count = int(data.get('count', 10))
    timer_sec = int(data.get('timer', 20))

    count = max(3, min(count, 25))
    timer_sec = max(10, min(timer_sec, 60))

    pool = collect_battle_questions(topic, lang)
    if not pool:
        pool = collect_battle_questions('ALL', lang)
    if not pool:
        return jsonify({"error": "No questions available for battle!"})

    random.shuffle(pool)
    selected_qs = pool[:min(count, len(pool))]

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
            "topic": "All Mix" if topic == "ALL" else topic,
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
            "players": {
                uid: {
                    "uid": uid, "name": name, "score": 0,
                    "correct": 0, "fast_hits": 0, "xp_reward": 0, "answers": {}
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
    code = str(data.get('code', '')).strip()

    with battle_lock:
        cleanup_old_battles()
        room = battle_rooms.get(code)
        if not room:
            return jsonify({"error": "Room not found or expired!"})

        if uid in room['players']:
            room['players'][uid]['name'] = name
            return jsonify({"status": "ok", "code": code})

        if room['status'] != 'waiting' or len(room['players']) >= 2:
            return jsonify({"error": "Room is already full or started!"})

        now = time.time()
        room['players'][uid] = {
            "uid": uid, "name": name, "score": 0,
            "correct": 0, "fast_hits": 0, "xp_reward": 0, "answers": {}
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
            "question": q_payload,
            "me": {
                "uid": me['uid'], "name": me['name'], "score": me['score'],
                "correct": me['correct'], "fast_hits": me['fast_hits'],
                "xp_reward": me['xp_reward'], "answered": my_ans_obj is not None,
                "choice": my_ans_obj['choice'] if my_ans_obj else None,
                "points": my_ans_obj['points'] if my_ans_obj else 0,
                "is_fast": my_ans_obj['is_fast'] if my_ans_obj else False
            } if me else None,
            "opponent": {
                "uid": opp['uid'], "name": opp['name'], "score": opp['score'],
                "correct": opp['correct'], "fast_hits": opp['fast_hits'],
                "answered": opp_ans_obj is not None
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
            if is_fast:
                player['fast_hits'] += 1
        else:
            is_fast = False
            points = 0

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

# --- USER SYNC & LEADERBOARD ---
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
        streak_bonus = 50 if (user['streak'] % 7 == 0) else 10
        user['xp'] = user.get('xp', 0) + streak_bonus
        db_data['logs'].append({"uid": uid, "name": name, "score": streak_bonus, "ts": time.time()})
        streak_updated = True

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

    if filter == 'all':
        users_list = sorted(list(db_data['users'].values()), key=lambda x: x.get('xp', 0), reverse=True)
        top_100 = [{"rank": i+1, "name": u['name'], "score": u.get('xp', 0), "uid": u['_id']} for i, u in enumerate(users_list[:100])]
    else:
        time_limit = time.time() - (86400 if filter == 'daily' else 604800)
        valid_logs = [log for log in db_data['logs'] if log['ts'] > time_limit]
        user_scores = {}
        for log in valid_logs:
            if log['uid'] not in user_scores: user_scores[log['uid']] = {"name": log['name'], "score": 0}
            user_scores[log['uid']]['score'] += log['score']
        sorted_users = sorted(user_scores.items(), key=lambda x: x[1]['score'], reverse=True)
        top_100 = [{"rank": i+1, "name": u[1]['name'], "score": u[1]['score'], "uid": u[0]} for i, u in enumerate(sorted_users[:100])]
    return jsonify({"top": top_100, "user": next((u for u in top_100 if u['uid'] == uid_req), None)})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    t = threading.Thread(target=lambda: socketio.run(app, host="0.0.0.0", port=port, allow_unsafe_werkzeug=True))
    t.start()
    bot.infinity_polling()
