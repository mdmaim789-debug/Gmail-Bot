import logging
import sqlite3
import random
import string
import time
import asyncio
import imaplib
import os
from datetime import datetime, timedelta  # MODIFIED: added timedelta
import hashlib  # NEW: added for Many Earn
from aiogram import Bot, Dispatcher, types
from aiogram.contrib.fsm_storage.memory import MemoryStorage
from aiogram.dispatcher import FSMContext
from aiogram.dispatcher.filters.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from aiogram.utils import executor

# ==========================================
# CONFIGURATION
# ==========================================
API_TOKEN = '8311912566:AAFiu7PQ3pUvtLyeZHcFBBA46kpiS78dxn8' 
ADMIN_IDS = [6375918223, 6337650436]
PAYOUT_CHANNEL_ID = -1003676517448
LOG_CHANNEL_ID = -1003676517448

# Rates
DEFAULT_EARN_REFERRAL = 5.0
DEFAULT_EARN_GMAIL = 10.0
DEFAULT_MIN_WITHDRAW = 100.0
DEFAULT_VIP_MIN_WITHDRAW = 50.0
MANY_EARN_DAILY_CAP = 50.0  # NEW: Max daily earnings per user from Many Earn

# Logging Setup for Termux
logging.basicConfig(level=logging.INFO)

# ==========================================
# DATABASE SETUP
# ==========================================
DB_FILE = "gmailfarmer_pro.db"

def get_db_connection():
    return sqlite3.connect(DB_FILE, timeout=10)

def init_db():
    conn = get_db_connection()
    c = conn.cursor()
    
    # Users Table
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        status TEXT DEFAULT 'new',
        account_index INTEGER DEFAULT 0,
        balance REAL DEFAULT 0,
        referral_count INTEGER DEFAULT 0,
        referrer_id INTEGER DEFAULT 0,
        referral_paid INTEGER DEFAULT 0, 
        current_email TEXT,
        current_password TEXT,
        screenshot_file_id TEXT,
        join_date TEXT,
        banned INTEGER DEFAULT 0,
        is_vip INTEGER DEFAULT 0,
        rejected_verification_count INTEGER DEFAULT 0,
        auto_block_reason TEXT,
        last_bonus_time TEXT
    )''')

    # Support Tickets Table
    c.execute('''CREATE TABLE IF NOT EXISTS support_tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        admin_id INTEGER,
        message TEXT,
        reply TEXT,
        created_at TEXT,
        status TEXT DEFAULT 'open'
    )''')

    # Settings Table
    c.execute('''CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )''')

    # Withdrawals Table
    c.execute('''CREATE TABLE IF NOT EXISTS withdrawals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        amount REAL,
        payment_method TEXT,
        mobile_number TEXT,
        status TEXT,
        request_time TEXT
    )''')
    
    # NEW: MANY EARN TABLES
    c.execute('''CREATE TABLE IF NOT EXISTS earn_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT,
        title TEXT,
        description TEXT,
        url TEXT,
        reward REAL DEFAULT 0,
        required_time INTEGER DEFAULT 0,
        daily_limit INTEGER DEFAULT 1,
        status TEXT DEFAULT 'active',
        created_at TEXT
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS user_earn_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        task_id INTEGER,
        reward REAL,
        timestamp TEXT,
        status TEXT DEFAULT 'completed'
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS ads_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        task_id INTEGER,
        start_time TEXT,
        completed INTEGER DEFAULT 0,
        reward REAL
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS many_earn_user_blocks (
        user_id INTEGER PRIMARY KEY,
        blocked INTEGER DEFAULT 0,
        reason TEXT
    )''')
    
    # Default Settings
    defaults = {
        'earn_referral': str(DEFAULT_EARN_REFERRAL),
        'earn_gmail': str(DEFAULT_EARN_GMAIL),
        'min_withdraw': str(DEFAULT_MIN_WITHDRAW),
        'vip_min_withdraw': str(DEFAULT_VIP_MIN_WITHDRAW),
        'withdrawals_enabled': '1',
        'notice': 'Welcome to Gmail Farmer! Start Earning today.'
    }
    
    for k, v in defaults.items():
        c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
    
    # NEW: Sample tasks for testing
    sample_tasks = [
        ('tg_join', '📢 Join VIP Channel', 'Join our VIP Telegram channel to earn 5 TK!', 'https://t.me/yourchannel', 5.0, 0, 1),
        ('ads', '📺 Watch Ad (30s)', 'Watch full advertisement for 10 TK reward', 'https://your-ad-link.com', 10.0, 30, 5),
        ('visit', '🌐 Visit Website', 'Visit our partner website for 3 TK', 'https://partner-site.com', 3.0, 10, 10)
    ]
    
    for task_data in sample_tasks:
        c.execute("INSERT OR IGNORE INTO earn_tasks (type, title, description, url, reward, required_time, daily_limit, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                 (*task_data, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        
    conn.commit()
    conn.close()

# Initialize DB
init_db()

# ==========================================
# BOT INIT
# ==========================================
bot = Bot(token=API_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(bot, storage=storage)

# ==========================================
# STATES
# ==========================================
class RegisterState(StatesGroup):
    waiting_for_screenshot = State()
    
class WithdrawState(StatesGroup):
    waiting_for_method = State()
    waiting_for_number = State()
    waiting_for_amount = State()

class AdminSettings(StatesGroup):
    waiting_for_value = State()

class AdminBroadcast(StatesGroup):
    waiting_for_message = State()

class AdminBanSystem(StatesGroup):
    waiting_for_id = State()

class AdminNotice(StatesGroup):
    waiting_for_text = State()

class SupportState(StatesGroup):
    waiting_for_message = State()

# NEW: MANY EARN STATES
class ManyEarnState(StatesGroup):
    waiting_for_task_title = State()
    waiting_for_task_desc = State()
    waiting_for_task_url = State()
    waiting_for_task_reward = State()
    waiting_for_task_time = State()
    waiting_for_task_limit = State()
    ad_watch_timer = State()

class UserTaskState(StatesGroup):
    ad_timer_active = State()

# ==========================================
# HELPER FUNCTIONS
# ==========================================

def get_setting(key):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT value FROM settings WHERE key=?", (key,))
    res = c.fetchone()
    conn.close()
    return res[0] if res else None

def update_setting(key, value):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()

def get_user(user_id):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE user_id=?", (user_id,))
    user = c.fetchone()
    conn.close()
    return user

# NEW: MANY EARN HELPER FUNCTIONS
def get_many_earn_tasks(task_type=None):
    conn = get_db_connection()
    c = conn.cursor()
    if task_type:
        c.execute("SELECT * FROM earn_tasks WHERE type=? AND status='active' ORDER BY id", (task_type,))
    else:
        c.execute("SELECT * FROM earn_tasks WHERE status='active' ORDER BY id")
    tasks = c.fetchall()
    conn.close()
    return tasks

def get_user_daily_earn(user_id):
    today = datetime.now().strftime("%Y-%m-%d")
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT SUM(reward) FROM user_earn_logs WHERE user_id=? AND timestamp LIKE ? AND status='completed'", 
              (user_id, f"{today}%"))
    result = c.fetchone()[0] or 0
    conn.close()
    return result

def is_user_blocked_from_many_earn(user_id):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT blocked FROM many_earn_user_blocks WHERE user_id=?", (user_id,))
    result = c.fetchone()
    conn.close()
    return result and result[0] == 1

def log_user_earn(user_id, task_id, reward):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("INSERT INTO user_earn_logs (user_id, task_id, reward, timestamp, status) VALUES (?, ?, ?, ?, 'completed')",
              (user_id, task_id, reward, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    c.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (reward, user_id))
    conn.commit()
    conn.close()

def create_ads_session(user_id, task_id):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("INSERT INTO ads_sessions (user_id, task_id, start_time) VALUES (?, ?, ?)",
              (user_id, task_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    session_id = c.lastrowid
    conn.commit()
    conn.close()
    return session_id

def check_ads_session_complete(session_id):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT user_id, task_id, start_time FROM ads_sessions WHERE id=? AND completed=0", (session_id,))
    session = c.fetchone()
    conn.close()
    return session

def generate_demo_creds():
    digits = ''.join(random.choices(string.digits, k=4))
    char = random.choice(string.ascii_lowercase)
    email = f"maim{digits}{char}@gmail.com"
    pool = string.ascii_letters + string.digits
    rand_part = ''.join(random.choices(pool, k=8))
    password = f"Maim@{rand_part}"
    return email, password

def check_ban(user_id):
    u = get_user(user_id)
    if u and u[12] == 1: 
        return True
    return False

async def verify_gmail_login(email, password):
    try:
        server = imaplib.IMAP4_SSL("imap.gmail.com", timeout=10)
        await asyncio.sleep(1)
        server.login(email, password)
        server.logout()
        return True, "Login Successful"
    except imaplib.IMAP4.error as e:
        err_msg = str(e)
        if "AUTHENTICATIONFAILED" in err_msg or "credential" in err_msg.lower():
            return False, "❌ Wrong Password or Email not created yet."
        elif "Application-specific password" in err_msg:
            return True, "Verified (2FA Alert)" 
        else:
            return False, f"⚠️ Google Security Block (Try again later): {err_msg}"
    except Exception as e:
        return False, f"⚠️ Connection Error: {str(e)}"

# ==========================================
# USER HANDLERS
# ==========================================

@dp.message_handler(commands=['start'], state="*")
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    conn = get_db_connection()
    c = conn.cursor()
    
    # Check Ban
    c.execute("SELECT banned FROM users WHERE user_id=?", (user_id,))
    res = c.fetchone()
    if res and res[0] == 1:
        conn.close()
        await message.answer("❌ You are banned.")
        return

    # Register or Update
    c.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,))
    if not c.fetchone():
        referrer = 0
        args = message.get_args()
        if args and args.isdigit():
            try:
                referrer = int(args)
                if referrer == user_id:
                    referrer = 0
                c.execute("SELECT user_id FROM users WHERE user_id=?", (referrer,))
                if not c.fetchone():
                    referrer = 0
            except:
                referrer = 0
        
        email, password = generate_demo_creds()
        c.execute('''INSERT INTO users 
            (user_id, username, join_date, referrer_id, current_email, current_password) 
            VALUES (?, ?, ?, ?, ?, ?)''', 
            (user_id, message.from_user.username, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), 
             referrer, email, password))
        conn.commit()
        
        if referrer != 0:
            ref_rate = float(get_setting('earn_referral'))
            c.execute("UPDATE users SET balance=balance+?, referral_count=referral_count+1 WHERE user_id=?", 
                     (ref_rate, referrer))
            conn.commit()
            try:
                await bot.send_message(referrer, f"🎉 **New Referral!**\n+{ref_rate} TK earned!\nTotal Referred: Check 'My Referral'")
            except:
                pass
    conn.close()
    
    # MODIFIED: Updated keyboard with Many Earn button
    kb = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add("1️⃣ Start Work", "2️⃣ My Account")
    kb.add("🎁 Daily Bonus", "🏆 Leaderboard")
    kb.add("💸 Withdraw", "📢 Notice")
    kb.add("4️⃣ My Referral", "💼 Many Earn")  # NEW BUTTON
    kb.add("📞 Support", "ℹ️ Help")
    kb.add("🔙 Refresh")
    
    await message.answer(
        f"👋 **Welcome to Pro Gmail Farmer!**\n\nEarn money by creating verified Gmail accounts.\n\n👇 Select an option:", 
        parse_mode="Markdown", 
        reply_markup=kb
    )

# NEW: MANY EARN MENU
@dp.message_handler(lambda message: message.text == "💼 Many Earn", state="*")
async def many_earn_menu(message: types.Message):
    user_id = message.from_user.id
    if check_ban(user_id):
        return
    if is_user_blocked_from_many_earn(user_id):
        await message.answer("❌ You are blocked from Many Earn module.")
        return
    
    daily_earned = get_user_daily_earn(user_id)
    daily_cap = MANY_EARN_DAILY_CAP
    
    if daily_earned >= daily_cap:
        await message.answer(f"💼 **Daily Limit Reached**\n💰 Earned today: {daily_earned:.2f} TK\n⏳ Reset tomorrow!")
        return
    
    tasks = get_many_earn_tasks()
    if not tasks:
        await message.answer("📭 No tasks available right now.\n🔄 Try later!")
        return
    
    kb = InlineKeyboardMarkup(row_width=1)
    for task in tasks:
        task_id, task_type, title, desc, url, reward, req_time, daily_limit, status = task[:9]
        time_text = f" ({req_time}s)" if req_time > 0 else ""
        kb.add(InlineKeyboardButton(f"{title} 💰{reward}TK{time_text}", 
                                   callback_data=f"task_{task_id}_{task_type}"))
    kb.add(InlineKeyboardButton("🔙 Back to Menu", callback_data="back_main_menu"))
    
    msg = (f"💼 **Many Earn Tasks**\n\n"
           f"💰 **Today's Earnings:** {daily_earned:.2f}/{daily_cap} TK\n"
           f"📊 **Available Tasks:** {len(tasks)}\n\n"
           f"👇 **Choose a task:**")
    
    await message.answer(msg, parse_mode="Markdown", reply_markup=kb)

# NEW: TASK DETAILS & START
@dp.callback_query_handler(lambda c: c.data.startswith("task_"), state="*")
async def task_details(call: types.CallbackQuery):
    user_id = call.from_user.id
    if check_ban(user_id) or is_user_blocked_from_many_earn(user_id):
        await call.answer("Access denied.")
        return
    
    task_id = int(call.data.split("_")[1])
    task_type = call.data.split("_")[2]
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT * FROM earn_tasks WHERE id=? AND status='active'", (task_id,))
    task = c.fetchone()
    conn.close()
    
    if not task:
        await call.answer("Task not found!")
        return
    
    task_id, ttype, title, description, url, reward, req_time, daily_limit, status = task[:9]
    
    # Check daily attempts
    today = datetime.now().strftime("%Y-%m-%d")
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM user_earn_logs WHERE user_id=? AND task_id=? AND timestamp LIKE ? AND status='completed'",
              (user_id, task_id, f"{today}%"))
    attempts = c.fetchone()[0]
    remaining = max(0, daily_limit - attempts)
    conn.close()
    
    if remaining == 0:
        await call.answer("📅 Daily limit reached for this task!")
        return
    
    kb = InlineKeyboardMarkup(row_width=1)
    
    if ttype == 'tg_join':
        kb.add(InlineKeyboardButton("📢 Join Channel", url=url))
        kb.add(InlineKeyboardButton("✅ I Joined - Claim", callback_data=f"claim_task_{task_id}"))
    elif ttype == 'ads':
        kb.add(InlineKeyboardButton("📺 Watch Ad Now", callback_data=f"start_ad_{task_id}"))
    elif ttype == 'visit':
        kb.add(InlineKeyboardButton("🌐 Visit Website", url=url))
        kb.add(InlineKeyboardButton("✅ Visited - Claim", callback_data=f"claim_task_{task_id}"))
    elif ttype == 'yt_sub':
        kb.add(InlineKeyboardButton("▶️ Subscribe YouTube", url=url))
        kb.add(InlineKeyboardButton("✅ Subscribed - Claim", callback_data=f"claim_task_{task_id}"))
    
    kb.add(InlineKeyboardButton("🔙 Back to Tasks", callback_data="many_earn_back"))
    
    time_text = f"⏱️ **Time:** {req_time}s\n" if req_time > 0 else ""
    attempts_text = f"🔁 **Remaining:** {remaining}/{daily_limit}\n" if daily_limit > 0 else ""
    
    msg = (f"📋 **{title}**\n\n"
           f"{description}\n\n"
           f"💰 **Reward:** {reward} TK\n"
           f"{time_text}"
           f"{attempts_text}"
           f"📌 **Instructions:** Complete task → Click Claim")
    
    await call.message.edit_text(msg, parse_mode="Markdown", reply_markup=kb)
    await call.answer()

# NEW: ADS TIMER LOGIC
@dp.callback_query_handler(lambda c: c.data.startswith("start_ad_"), state="*")
async def start_ad_timer(call: types.CallbackQuery, state: FSMContext):
    task_id = int(call.data.split("_")[2])
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT required_time, reward FROM earn_tasks WHERE id=?", (task_id,))
    task = c.fetchone()
    conn.close()
    
    if not task:
        await call.answer("Task not found!")
        return
    
    req_time, reward = task
    
    # Create session
    session_id = create_ads_session(call.from_user.id, task_id)
    
    await UserTaskState.ad_timer_active.set()
    await state.update_data(session_id=session_id, task_id=task_id, reward=reward, req_time=req_time)
    
    kb = InlineKeyboardMarkup().add(
        InlineKeyboardButton("📱 Open Ad", url="https://t.me/yourbot/youradpage"),  # Replace with your ad
        InlineKeyboardButton("⏰ Claim Reward", callback_data=f"claim_ad_{session_id}")
    )
    
    await call.message.edit_text(
        f"📺 **Watching Ad...**\n\n⏳ **Timer:** {req_time}s\n"
        f"💰 **Reward:** {reward} TK\n\n"
        f"⚠️ **Keep this screen open until timer finishes!**",
        reply_markup=kb, parse_mode="Markdown"
    )
    await call.answer("⏰ Timer started! Don't close.")

# NEW: CLAIM REWARD LOGIC
@dp.callback_query_handler(lambda c: c.data.startswith(("claim_task_", "claim_ad_")), state="*")
async def claim_task_reward(call: types.CallbackQuery, state: FSMContext):
    user_id = call.from_user.id
    daily_earned = get_user_daily_earn(user_id)
    
    if daily_earned >= MANY_EARN_DAILY_CAP:
        await call.answer("💼 Daily earning limit reached!")
        return
    
    data_parts = call.data.split("_")
    if data_parts[1] == "ad":
        session_id = int(data_parts[2])
        session = check_ads_session_complete(session_id)
        if not session:
            await call.answer("❌ Invalid or expired session!")
            return
        
        user_id, task_id, start_time = session
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT required_time, reward FROM earn_tasks WHERE id=?", (task_id,))
        task = c.fetchone()
        
        if task:
            req_time, reward = task
            start_dt = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
            elapsed = (datetime.now() - start_dt).total_seconds()
            
            if elapsed < req_time:
                await call.answer(f"⏰ Not enough time! Need {req_time}s, got {elapsed:.1f}s", show_alert=True)
                conn.close()
                return
            
            # Complete session
            c.execute("UPDATE ads_sessions SET completed=1, reward=? WHERE id=?", (reward, session_id))
            log_user_earn(user_id, task_id, reward)
            conn.commit()
            conn.close()
            
            await call.message.edit_text(f"✅ **AD COMPLETED!**\n💰 **+{reward} TK**\n🎉 Check your balance!", parse_mode="Markdown")
            
        await call.answer("✅ Reward claimed!")
    else:
        # Regular task claim (TG join, visit, etc.)
        task_id = int(data_parts[2])
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT reward, daily_limit, type FROM earn_tasks WHERE id=?", (task_id,))
        task = c.fetchone()
        if not task:
            conn.close()
            await call.answer("Task not found!")
            return
        
        reward, daily_limit, task_type = task
        
        # Check daily limit
        today = datetime.now().strftime("%Y-%m-%d")
        c.execute("SELECT COUNT(*) FROM user_earn_logs WHERE user_id=? AND task_id=? AND timestamp LIKE ? AND status='completed'",
                  (user_id, task_id, f"{today}%"))
        attempts = c.fetchone()[0]
        
        if attempts >= daily_limit:
            conn.close()
            await call.answer("📅 Daily limit reached!")
            return
        
        log_user_earn(user_id, task_id, reward)
        conn.close()
        await call.message.edit_text(f"✅ **TASK COMPLETED!**\n💰 **+{reward} TK**\n🎉 Check your balance!", parse_mode="Markdown")
        await call.answer("✅ Reward claimed!")

# NEW: BACK BUTTONS
@dp.callback_query_handler(lambda c: c.data in ["many_earn_back", "back_main_menu"], state="*")
async def back_buttons(call: types.CallbackQuery):
    if call.data == "back_main_menu":
        await cmd_start(call.message)
    else:
        await many_earn_menu(call.message)
    await call.message.delete()
    await call.answer()

# --- REFERRAL MENU ---
@dp.message_handler(lambda message: message.text == "4️⃣ My Referral", state="*")
async def referral_menu(message: types.Message):
    if check_ban(message.from_user.id): return
    user = get_user(message.from_user.id)
    if not user: return
    
    ref_count = user[5]
    ref_earnings = ref_count * float(get_setting('earn_referral'))
    
    bot_username = (await bot.get_me()).username
    ref_link = f"https://t.me/{bot_username}?start={message.from_user.id}"
    
    msg = (f"🔗 **My Referral**\n\n"
           f"📎 **Link:** `{ref_link}`\n\n"
           f"👥 **Total Referred:** {ref_count}\n"
           f"💰 **Total Earnings:** {ref_earnings:.2f} TK\n\n"
           f"💡 **Share your link and earn {get_setting('earn_referral')} TK per referral!**")
    
    await message.answer(msg, parse_mode="Markdown")

# --- SUPPORT TICKET SYSTEM ---
@dp.message_handler(lambda message: message.text == "📞 Support", state="*")
async def support_start(message: types.Message, state: FSMContext):
    if check_ban(message.from_user.id): return
    await SupportState.waiting_for_message.set()
    await message.answer("💬 **Support Ticket**\n\nPlease describe your issue:", reply_markup=types.ReplyKeyboardRemove())

@dp.message_handler(state=SupportState.waiting_for_message)
async def support_message(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    user = get_user(user_id)
    if not user:
        await message.answer("❌ User not found.")
        await state.finish()
        return
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("INSERT INTO support_tickets (user_id, message, created_at) VALUES (?, ?, ?)",
             (user_id, message.text, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    ticket_id = c.lastrowid
    conn.close()
    
    for admin_id in ADMIN_IDS:
        try:
            caption = f"🎫 **New Ticket #{ticket_id}**\n\n👤 **User:** `{user_id}`\n🆔 **Username:** @{user[1] or 'No username'}\n💬 **Message:**\n\n{message.text}"
            kb = InlineKeyboardMarkup().add(
                InlineKeyboardButton("💬 Reply", callback_data=f"reply_ticket_{ticket_id}_{user_id}")
            )
            await bot.send_message(admin_id, caption, parse_mode="Markdown", reply_markup=kb)
        except:
            pass
    
    # MODIFIED: Updated keyboard with Many Earn
    kb = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add("1️⃣ Start Work", "2️⃣ My Account")
    kb.add("🎁 Daily Bonus", "🏆 Leaderboard")
    kb.add("💸 Withdraw", "📢 Notice")
    kb.add("4️⃣ My Referral", "💼 Many Earn")
    kb.add("📞 Support", "ℹ️ Help")
    kb.add("🔙 Refresh")

    await message.answer("✅ **Ticket Submitted!**\n⏳ Admins will reply soon.", reply_markup=kb)
    await state.finish()

# --- HELP MENU ---
@dp.message_handler(lambda message: message.text == "ℹ️ Help", state="*")
async def help_menu(message: types.Message):
    if check_ban(message.from_user.id): return
    
    help_text = """
📖 **How to Earn Money:**

1️⃣ **Click "Start Work"**
   • Get Email + Password
   • Create Gmail account EXACTLY as shown
   
2️⃣ **Create Account:**
   • Name: `Maim`
   • Email: Copy from bot
   • Password: Copy from bot
   
3️⃣ **Verify:**
   • Click "🔄 Check Login"
   • Bot auto-checks login
   
4️⃣ **Get Paid:**
   • ✅ 10 TK per verified account
   • 🎁 Daily bonus
   • 👥 Referral bonus
   • 💼 Many Earn tasks
   
💰 **Minimum Withdraw:** 100 TK
"""
    await message.answer(help_text, parse_mode="Markdown")

# MODIFIED: REFRESH with Many Earn
@dp.message_handler(lambda message: message.text == "🔙 Refresh", state="*")
async def refresh_menu(message: types.Message):
    kb = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add("1️⃣ Start Work", "2️⃣ My Account")
    kb.add("🎁 Daily Bonus", "🏆 Leaderboard")
    kb.add("💸 Withdraw", "📢 Notice")
    kb.add("4️⃣ My Referral", "💼 Many Earn")
    kb.add("📞 Support", "ℹ️ Help")
    kb.add("🔙 Refresh")
    
    await message.answer("🔄 Menu refreshed!", reply_markup=kb)

# --- DAILY BONUS ---
@dp.message_handler(lambda message: message.text == "🎁 Daily Bonus", state="*")
async def daily_bonus(message: types.Message):
    user_id = message.from_user.id
    if check_ban(user_id): return
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT balance, last_bonus_time FROM users WHERE user_id=?", (user_id,))
    row = c.fetchone()
    if not row: 
        conn.close()
        return

    balance, last_time_str = row
    current_time = datetime.now()
    bonus_amt = 1.0
    
    can_claim = False
    if last_time_str is None:
        can_claim = True
    else:
        try:
            last_time = datetime.strptime(last_time_str, "%Y-%m-%d %H:%M:%S")
            diff = (current_time - last_time).total_seconds()
            if diff >= 86400: 
                can_claim = True
            else:
                rem = 86400 - diff
                hrs, mins = int(rem // 3600), int((rem % 3600) // 60)
                await message.answer(f"⏳ **Cooldown!**\nCome back in: {hrs}h {mins}m")
                conn.close()
                return
        except:
            can_claim = True

    if can_claim:
        c.execute("UPDATE users SET balance=balance+?, last_bonus_time=? WHERE user_id=?", 
                 (bonus_amt, current_time.strftime("%Y-%m-%d %H:%M:%S"), user_id))
        conn.commit()
        await message.answer(f"🎉 **Bonus Claimed!**\n+{bonus_amt} TK\n💰 New Balance: {balance + bonus_amt:.2f} TK")
    conn.close()

# --- LEADERBOARD ---
@dp.message_handler(lambda message: message.text == "🏆 Leaderboard", state="*")
async def leaderboard(message: types.Message):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT username, balance, referral_count FROM users WHERE banned=0 ORDER BY balance DESC LIMIT 10")
    rows = c.fetchall()
    conn.close()
    
    msg = "🏆 **Top 10 Farmers** 🏆\n\n"
    for idx, (name, bal, refs) in enumerate(rows, 1):
        medal = "🥇" if idx==1 else ("🥈" if idx==2 else ("🥉" if idx==3 else f"{idx}."))
        display_name = (name or "Unknown")[:12]
        msg += f"{medal} {display_name} - {bal:.1f}TK ({refs} refs)\n"
    await message.answer(msg, parse_mode="Markdown")

# --- ACCOUNT INFO ---
@dp.message_handler(lambda message: message.text == "2️⃣ My Account", state="*")
async def menu_account(message: types.Message):
    if check_ban(message.from_user.id): return
    user = get_user(message.from_user.id)
    if not user: return
    
    verified_count = user[3]
    rank = "🐣 Noob"
    if verified_count >= 10: rank = "🚜 Pro Farmer"
    if verified_count >= 50: rank = "👑 Legend"
    
    ref_earnings = user[5] * float(get_setting('earn_referral'))
    
    msg = (f"👤 **My Profile**\n\n"
           f"🆔 ID: `{user[0]}`\n"
           f"🎖️ **Rank:** {rank}\n"
           f"💰 **Balance:** {user[4]:.2f} TK\n"
           f"📧 **Accounts:** {verified_count}\n"
           f"👥 **Referrals:** {user[5]} (+{ref_earnings:.2f} TK)\n"
           f"📅 **Joined:** {str(user[11])[:10]}")
    await message.answer(msg, parse_mode="Markdown")

# --- NOTICE ---
@dp.message_handler(lambda message: message.text == "📢 Notice", state="*")
async def show_notice(message: types.Message):
    notice = get_setting('notice') or "No announcements."
    await message.answer(f"📢 **Latest News:**\n\n{notice}", parse_mode="Markdown")

# --- WORK FLOW ---
@dp.message_handler(lambda message: message.text == "1️⃣ Start Work", state="*")
async def work_start(message: types.Message):
    user_id = message.from_user.id
    if check_ban(user_id): return
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT status, current_email, current_password FROM users WHERE user_id=?", (user_id,))
    row = c.fetchone()
    
    if not row:
        await cmd_start(message)
        conn.close()
        return

    status, email, password = row
    user = get_user(user_id)
    
    if status == 'verified':
        email, password = generate_demo_creds()
        c.execute("UPDATE users SET current_email=?, current_password=?, status='new' WHERE user_id=?", 
                 (email, password, user_id))
        conn.commit()

    msg = (f"🛠 **Create Gmail Task #{user[3]+1}**\n\n"
           f"👤 **Name:** `Maim`\n"
           f"✉️ **Email:** `{email}`\n"
           f"🔑 **Password:** `{password}`\n\n"
           f"⚠️ **EXACT Instructions:**\n"
           f"• Create account with EXACT details above\n"
           f"• Use recovery email/phone if asked\n"
           f"• Click **Check Login** after creation")
           
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(InlineKeyboardButton("🔄 Check Login (Auto)", callback_data="auto_check_login"))
    kb.add(InlineKeyboardButton("📸 Screenshot (Manual)", callback_data="submit_ss"))
    
    await message.answer(msg, parse_mode="Markdown", reply_markup=kb)
    conn.close()

# --- AUTO CHECK ---
@dp.callback_query_handler(lambda c: c.data == "auto_check_login", state="*")
async def process_auto_check(call: types.CallbackQuery):
    user_id = call.from_user.id
    await call.answer("🔄 Verifying login...", show_alert=False)
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT current_email, current_password, status FROM users WHERE user_id=?", (user_id,))
    row = c.fetchone()
    
    if not row: 
        conn.close()
        return
    email, password, status = row
    
    if status == 'verified':
        await call.message.answer("✅ Already verified! Click Start Work for next.")
        conn.close()
        return

    is_valid, msg = await verify_gmail_login(email, password)
    
    if is_valid:
        rate = float(get_setting('earn_gmail'))
        ref_rate = float(get_setting('earn_referral'))
        
        c.execute("UPDATE users SET status='verified', balance=balance+?, account_index=account_index+1 WHERE user_id=?", (rate, user_id))
        
        c.execute("SELECT referrer_id, referral_paid FROM users WHERE user_id=?", (user_id,))
        ref_data = c.fetchone()
        if ref_data and ref_data[0] != 0 and ref_data[1] == 0:
            c.execute("UPDATE users SET balance=balance+?, referral_count=referral_count+1 WHERE user_id=?", (ref_rate, ref_data[0]))
            c.execute("UPDATE users SET referral_paid=1 WHERE user_id=?", (user_id,))
        
        conn.commit()
        await call.message.delete()
        await call.message.answer(f"✅ **SUCCESS!** 🎉\n\n✅ Login Verified\n💰 **+{rate} TK**\n\n👆 Click **Start Work** for next task!", parse_mode="Markdown")
        
        if LOG_CHANNEL_ID:
            try: 
                await bot.send_message(LOG_CHANNEL_ID, f"🤖 **Auto-Verified**\n👤 User: `{user_id}`\n📧 {email}")
            except: pass
            
    else:
        await call.message.answer(f"❌ **Failed**\n\n{msg}\n\n💡 Create account first, then try again.")
        
    conn.close()

# --- MANUAL SCREENSHOT ---
@dp.callback_query_handler(lambda c: c.data == "submit_ss", state="*")
async def process_submit_ss(call: types.CallbackQuery):
    await RegisterState.waiting_for_screenshot.set()
    await call.message.answer("📸 Upload screenshot of Gmail inbox/welcome page:")

@dp.message_handler(content_types=['photo'], state=RegisterState.waiting_for_screenshot)
async def process_photo_upload(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    if not message.photo:
        await message.answer("❌ Please upload a photo.")
        return

    photo_id = message.photo[-1].file_id
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT current_email, current_password FROM users WHERE user_id=?", (user_id,))
    row = c.fetchone()
    email, password = row if row else ("Unknown", "Unknown")
    
    c.execute("UPDATE users SET screenshot_file_id=?, status='pending' WHERE user_id=?", (photo_id, user_id))
    conn.commit()
    conn.close()

    if LOG_CHANNEL_ID:
        caption = f"📄 **Manual Review**\n👤 User: `{user_id}`\n📧 `{email}`\n🔑 `{password}`"
        try: 
            await bot.send_photo(LOG_CHANNEL_ID, photo_id, caption=caption, parse_mode="Markdown")
        except: pass

    await state.finish()
    await message.answer("⏳ ✅ Submitted for Admin Review!\n⏳ Wait for approval...")

# --- WITHDRAWAL SYSTEM ---
@dp.message_handler(lambda message: message.text == "💸 Withdraw", state="*")
async def withdraw_start(message: types.Message):
    user_id = message.from_user.id
    if check_ban(user_id): return
    if get_setting('withdrawals_enabled') != '1':
        await message.answer("⚠️ Withdrawals temporarily disabled.")
        return
        
    user = get_user(user_id)
    if not user: return

    min_w = float(get_setting('vip_min_withdraw') if user[13] else get_setting('min_withdraw'))
    
    if user[4] < min_w:
        await message.answer(f"❌ **Low Balance**\n💰 Need: {min_w} TK\n💳 Current: {user[4]:.2f} TK")
        return
        
    kb = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True, row_width=2)
    kb.add("Bkash", "Nagad")
    kb.add("Rocket", "❌ Cancel")
    await WithdrawState.waiting_for_method.set()
    await message.answer("💳 **Select Payment Method:**", reply_markup=kb)

@dp.message_handler(state=WithdrawState.waiting_for_method)
async def withdraw_method(message: types.Message, state: FSMContext):
    if message.text == "❌ Cancel":
        await state.finish()
        kb = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
        kb.add("1️⃣ Start Work", "2️⃣ My Account")
        kb.add("💸 Withdraw", "4️⃣ My Referral")
        kb.add("💼 Many Earn", "📞 Support")  # MODIFIED: Added Many Earn
        await message.answer("Cancelled.", reply_markup=kb)
        return
    await state.update_data(method=message.text)
    await WithdrawState.waiting_for_number.set()
    await message.answer("📱 **Enter Mobile Number:**\n`01XXXXXXXXX`", parse_mode="Markdown", reply_markup=types.ReplyKeyboardRemove())

@dp.message_handler(state=WithdrawState.waiting_for_number)
async def withdraw_number(message: types.Message, state: FSMContext):
    await state.update_data(number=message.text)
    await WithdrawState.waiting_for_amount.set()
    await message.answer("💰 **Enter Amount:**\n💡 Min: 100 TK")

@dp.message_handler(state=WithdrawState.waiting_for_amount)
async def withdraw_amount(message: types.Message, state: FSMContext):
    try:
        amount = float(message.text)
        user = get_user(message.from_user.id)
        if amount > user[4]:
            await message.answer("❌ **Insufficient Balance**")
            return
        
        data = await state.get_data()
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("INSERT INTO withdrawals (user_id, amount, payment_method, mobile_number, status, request_time) VALUES (?, ?, ?, ?, 'pending', ?)",
                  (message.from_user.id, amount, data['method'], data['number'], datetime.now().strftime("%Y-%m-%d %H:%M")))
        conn.commit()
        conn.close()
        
        await state.finish()
        
        kb = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
        kb.add("1️⃣ Start Work", "2️⃣ My Account")
        kb.add("💸 Withdraw", "4️⃣ My Referral")
        kb.add("💼 Many Earn", "📞 Support")  # MODIFIED: Added Many Earn
        
        await message.answer("✅ **Request Submitted!**\n⏳ Processing within 24h.", reply_markup=kb)
        
        # Notify admins
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(admin_id, f"💸 **New Withdrawal**\n👤 `{message.from_user.id}`\n💰 `{amount}` {data['method']}\n📱 `{data['number']}`")
            except: pass
            
    except:
        await message.answer("❌ **Invalid Amount**")

# ==========================================
# ADMIN PANEL - FIXED & EXTENDED
# ==========================================
@dp.message_handler(commands=['admin'], state="*")
async def admin_panel(message: types.Message):
    if message.from_user.id not in ADMIN_IDS: return
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(InlineKeyboardButton("📥 Manual Reviews", callback_data="admin_verifications"),
           InlineKeyboardButton("💸 Payouts", callback_data="admin_withdrawals"))
    kb.add(InlineKeyboardButton("📂 Export Emails", callback_data="admin_export"),
           InlineKeyboardButton("🎫 Support Tickets", callback_data="admin_tickets"))
    kb.add(InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast_start"),
           InlineKeyboardButton("🚫 Ban System", callback_data="admin_ban_menu"))
    kb.add(InlineKeyboardButton("📈 Stats", callback_data="admin_stats"),
           InlineKeyboardButton("💰 Rates", callback_data="admin_earnings"))
    kb.add(InlineKeyboardButton("💼 Many Earn", callback_data="admin_many_earn"),  # NEW
           InlineKeyboardButton("✏️ Notice", callback_data="admin_set_notice"))
    await message.answer("👮‍♂️ **Admin Control Panel**", reply_markup=kb, parse_mode="Markdown")

# NEW: MANY EARN ADMIN PANEL
@dp.callback_query_handler(lambda c: c.data == "admin_many_earn", state="*")
async def admin_many_earn(call: types.CallbackQuery):
    if call.from_user.id not in ADMIN_IDS: return
    
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(InlineKeyboardButton("➕ Add Task", callback_data="add_many_task"),
           InlineKeyboardButton("📋 View Tasks", callback_data="list_many_tasks"))
    kb.add(InlineKeyboardButton("📊 Stats", callback_data="many_stats"),
           InlineKeyboardButton("🚫 Block Users", callback_data="many_block_users"))
    kb.add(InlineKeyboardButton("🔙 Back", callback_data="admin_home"))
    
    await call.message.edit_text("💼 **Many Earn Admin Panel**", reply_markup=kb, parse_mode="Markdown")
    await call.answer()

# NEW: ADD TASK FLOW
@dp.callback_query_handler(lambda c: c.data == "add_many_task", state="*")
async def add_many_task_start(call: types.CallbackQuery):
    if call.from_user.id not in ADMIN_IDS: return
    await ManyEarnState.waiting_for_task_title.set()
    await call.message.edit_text("➕ **Add New Task**\n\n📝 **Enter Task Title:** (e.g., 'Join VIP Channel')")
    await call.answer()

@dp.message_handler(state=ManyEarnState.waiting_for_task_title)
async def task_title_handler(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.finish()
        return
    await state.update_data(title=message.text)
    await ManyEarnState.waiting_for_task_desc.set()
    await message.answer("📄 **Enter Task Description:**\n💡 Include instructions")

@dp.message_handler(state=ManyEarnState.waiting_for_task_desc)
async def task_desc_handler(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.finish()
        return
    await state.update_data(description=message.text)
    await ManyEarnState.waiting_for_task_url.set()
    await message.answer("🔗 **Enter Task URL:**\n💡 Telegram/Website/YouTube link")

@dp.message_handler(state=ManyEarnState.waiting_for_task_url)
async def task_url_handler(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.finish()
        return
    await state.update_data(url=message.text)
    await ManyEarnState.waiting_for_task_reward.set()
    await message.answer("💰 **Enter Reward Amount:**\n💡 e.g., 5.0 or 10")

@dp.message_handler(state=ManyEarnState.waiting_for_task_reward)
async def task_reward_handler(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.finish()
        return
    try:
        reward = float(message.text)
        await state.update_data(reward=reward)
        await ManyEarnState.waiting_for_task_time.set()
        await message.answer("⏱️ **Required Time (seconds):** (0 = no timer)\n💡 Ads: 30, Visit: 10")
    except:
        await message.answer("❌ Invalid amount! Enter number.")

@dp.message_handler(state=ManyEarnState.waiting_for_task_time)
async def task_time_handler(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.finish()
        return
    try:
        req_time = int(message.text)
        await state.update_data(required_time=req_time)
        await ManyEarnState.waiting_for_task_limit.set()
        await message.answer("🔢 **Daily Limit per User:** (0 = unlimited)")
    except:
        await message.answer("❌ Invalid number!")

@dp.message_handler(state=ManyEarnState.waiting_for_task_limit)
async def task_limit_handler(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.finish()
        return
    try:
        limit = int(message.text)
        data = await state.get_data()
        data['daily_limit'] = limit
        data['type'] = 'tg_join'  # Default type
        
        # Save task
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("""INSERT INTO earn_tasks (type, title, description, url, reward, required_time, daily_limit, status, created_at)
                     VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)""",
                  (data['type'], data['title'], data['description'], data['url'], 
                   data['reward'], data['required_time'], limit, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
        conn.close()
        
        await message.answer(f"✅ **Task Added Successfully!**\n\n{data['title']}\n💰 {data['reward']} TK")
        await state.finish()
        await admin_panel(message)
    except:
        await message.answer("❌ Error saving task!")

@dp.callback_query_handler(lambda c: c.data.startswith("admin_"), state="*")
async def admin_callbacks(call: types.CallbackQuery):
    if call.from_user.id not in ADMIN_IDS: return
    
    if call.data == "admin_home":
        await admin_panel(call.message)
        await call.message.delete()
        return

    elif call.data == "admin_export":
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT current_email, current_password FROM users WHERE status='verified'")
        rows = c.fetchall()
        conn.close()
        
        if not rows:
            await call.answer("No verified emails.", show_alert=True)
            return
            
        filename = f"emails_{int(time.time())}.txt"
        with open(filename, "w") as f:
            for email, pwd in rows:
                f.write(f"{email}:{pwd}\n")
        
        await call.message.answer_document(open(filename, "rb"), caption=f"📂 **{len(rows)} Verified Emails**")
        os.remove(filename)
        await call.answer()

    elif call.data == "admin_set_notice":
        await AdminNotice.waiting_for_text.set()
        await call.message.answer("✏️ Enter new notice:")
        await call.answer()

    elif call.data == "admin_verifications":
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT user_id, current_email, current_password, screenshot_file_id FROM users WHERE status='pending' LIMIT 1")
        row = c.fetchone()
        conn.close()
        
        if not row:
            await call.answer("✅ No pending verifications!", show_alert=True)
            return
            
        uid, email, pwd, file_id = row
        caption = f"📋 **Pending Verification**\n👤 `{uid}`\n📧 `{email}`\n🔑 `{pwd}`"
        kb = InlineKeyboardMarkup(row_width=2).add(
            InlineKeyboardButton("✅ APPROVE", callback_data=f"appr_user_{uid}"),
            InlineKeyboardButton("❌ REJECT", callback_data=f"rej_user_{uid}")
        ).add(InlineKeyboardButton("🔙 Back", callback_data="admin_home"))
        
        await call.message.delete()
        await bot.send_photo(call.from_user.id, file_id, caption=caption, reply_markup=kb, parse_mode="Markdown")
        await call.answer()

    elif call.data == "admin_withdrawals":
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT id, user_id, amount, payment_method, mobile_number FROM withdrawals WHERE status='pending' LIMIT 1")
        row = c.fetchone()
        conn.close()
        
        if not row:
            await call.answer("✅ No pending payouts!", show_alert=True)
            return
            
        wid, uid, amt, method, num = row
        txt = f"💸 **Payout Request #{wid}**\n👤 `{uid}`\n💰 `{amt}` TK\n📱 `{method}: {num}`"
        kb = InlineKeyboardMarkup(row_width=2).add(
            InlineKeyboardButton("✅ PAID", callback_data=f"pay_yes_{wid}"),
            InlineKeyboardButton("❌ REJECT", callback_data=f"pay_no_{wid}")
        ).add(InlineKeyboardButton("🔙 Back", callback_data="admin_home"))
        await call.message.edit_text(txt, reply_markup=kb, parse_mode="Markdown")
        await call.answer()
        
    elif call.data == "admin_tickets":
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT id, user_id, message FROM support_tickets WHERE status='open' ORDER BY id DESC LIMIT 1")
        row = c.fetchone()
        conn.close()
        
        if not row:
            await call.answer("✅ No open tickets!", show_alert=True)
            return
            
        tid, uid, msg = row
        txt = f"🎫 **Ticket #{tid}**\n👤 `{uid}`\n💬 `{msg[:100]}...`"
        kb = InlineKeyboardMarkup().add(
            InlineKeyboardButton("💬 REPLY", callback_data=f"reply_ticket_{tid}_{uid}")
        ).add(InlineKeyboardButton("🔙 Back", callback_data="admin_home"))
        await call.message.edit_text(txt, reply_markup=kb, parse_mode="Markdown")
        await call.answer()

    elif call.data == "admin_broadcast_start":
        await AdminBroadcast.waiting_for_message.set()
        await call.message.edit_text("📢 Send broadcast message:")
        await call.answer()

    elif call.data == "admin_stats":
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT COUNT(*), SUM(balance), SUM(referral_count) FROM users")
        res = c.fetchone()
        if res:
            total_users, total_balance, total_refs = res
        else:
            total_users, total_balance, total_refs = 0, 0, 0
            
        c.execute("SELECT COUNT(*) FROM users WHERE status='verified'")
        res_ver = c.fetchone()
        verified = res_ver[0] if res_ver else 0
        conn.close()
        
        stats = f"📈 **Stats**\n👥 Users: {total_users}\n💰 Total Balance: {total_balance or 0:.2f} TK\n✅ Verified: {verified}\n🔗 Referrals: {total_refs or 0}"
        kb = InlineKeyboardMarkup().add(InlineKeyboardButton("🔙 Back", callback_data="admin_home"))
        await call.message.edit_text(stats, reply_markup=kb, parse_mode="Markdown")
        await call.answer()

    # FIXED EARNINGS PANEL
    elif call.data == "admin_earnings":
        ref_rate = get_setting('earn_referral') or DEFAULT_EARN_REFERRAL
        gmail_rate = get_setting('earn_gmail') or DEFAULT_EARN_GMAIL
        min_wd = get_setting('min_withdraw') or DEFAULT_MIN_WITHDRAW
        vip_wd = get_setting('vip_min_withdraw') or DEFAULT_VIP_MIN_WITHDRAW
        
        txt = (f"💰 **Current Earnings Settings**\n\n"
               f"👥 **Referral:** {ref_rate} TK\n"
               f"📧 **Gmail:** {gmail_rate} TK\n"
               f"💳 **Min Withdraw:** {min_wd} TK\n"
               f"👑 **VIP Min Withdraw:** {vip_wd} TK")
        
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(InlineKeyboardButton("👥 Set Referral", callback_data="set_earn_ref"),
               InlineKeyboardButton("📧 Set Gmail", callback_data="set_earn_gmail"))
        kb.add(InlineKeyboardButton("💳 Min Withdraw", callback_data="set_min_withdraw"),
               InlineKeyboardButton("👑 VIP Min Withdraw", callback_data="set_vip_min_withdraw"))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="admin_home"))
        
        await call.message.edit_text(txt, reply_markup=kb, parse_mode="Markdown")
        await call.answer()

    elif call.data == "admin_ban_menu":
        await AdminBanSystem.waiting_for_id.set()
        await call.message.answer("Enter user ID to ban/unban:")
        await call.answer()

# NEW: ADMIN MANY EARN STATS
@dp.callback_query_handler(lambda c: c.data == "many_stats", state="*")
async def many_earn_stats(call: types.CallbackQuery):
    if call.from_user.id not in ADMIN_IDS: return
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM earn_tasks WHERE status='active'")
    active_tasks = c.fetchone()[0]
    
    c.execute("SELECT SUM(reward) FROM user_earn_logs WHERE DATE(timestamp) = DATE('now')")
    today_earnings = c.fetchone()[0] or 0
    
    c.execute("SELECT COUNT(DISTINCT user_id) FROM user_earn_logs WHERE DATE(timestamp) = DATE('now')")
    today_users = c.fetchone()[0]
    conn.close()
    
    stats = (f"📊 **Many Earn Stats**\n\n"
             f"📋 Active Tasks: {active_tasks}\n"
             f"💰 Today Earnings: {today_earnings:.2f} TK\n"
             f"👥 Today Users: {today_users}\n")
    
    kb = InlineKeyboardMarkup().add(InlineKeyboardButton("🔙 Back", callback_data="admin_many_earn"))
    await call.message.edit_text(stats, reply_markup=kb, parse_mode="Markdown")
    await call.answer()

# --- FIXED ADMIN SETTINGS HANDLERS ---
@dp.callback_query_handler(lambda c: c.data.startswith(("set_earn_", "set_min_withdraw", "set_vip_min_withdraw")), state="*")
async def rate_prompt(call: types.CallbackQuery, state: FSMContext):
    if call.from_user.id not in ADMIN_IDS: return
    
    key_map = {
        "set_earn_ref": "earn_referral",
        "set_earn_gmail": "earn_gmail",
        "set_min_withdraw": "min_withdraw",
        "set_vip_min_withdraw": "vip_min_withdraw"
    }
    
    setting_key = key_map.get(call.data)
    if not setting_key:
        await call.answer("Invalid setting!")
        return
        
    current_value = get_setting(setting_key) or "0"
    display_key = setting_key.replace('_', '\\_')
    text = f"✏️ **Current {display_key}:** `{current_value}`\n\n**Enter new value:**"
    
    await state.update_data(key=setting_key)
    await AdminSettings.waiting_for_value.set()
    
    try:
        await call.message.answer(text, parse_mode="Markdown")
    except:
        await call.message.answer(f"Current {setting_key}: {current_value}\n\nEnter new value:")
    
    await call.answer()

@dp.message_handler(state=AdminSettings.waiting_for_value)
async def rate_save(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("❌ Unauthorized!")
        await state.finish()
        return
        
    try:
        data = await state.get_data()
        setting_key = data['key']
        new_value = float(message.text)
        update_setting(setting_key, new_value)
        
        current_settings = {
            'earn_referral': float(get_setting('earn_referral') or DEFAULT_EARN_REFERRAL),
            'earn_gmail': float(get_setting('earn_gmail') or DEFAULT_EARN_GMAIL),
            'min_withdraw': float(get_setting('min_withdraw') or DEFAULT_MIN_WITHDRAW),
            'vip_min_withdraw': float(get_setting('vip_min_withdraw') or DEFAULT_VIP_MIN_WITHDRAW)
        }
        
        display_key = setting_key.replace('_', '\\_')
        success_msg = f"✅ **{display_key}** updated to **{new_value} TK**!\n\n💰 **Current Rates:**\n"
        success_msg += f"👥 Referral: {current_settings['earn_referral']} TK\n"
        success_msg += f"📧 Gmail: {current_settings['earn_gmail']} TK\n"
        success_msg += f"💳 Min Withdraw: {current_settings['min_withdraw']} TK\n"
        success_msg += f"👑 VIP Min: {current_settings['vip_min_withdraw']} TK"
        
        await message.answer(success_msg, parse_mode="Markdown")
    except ValueError:
        await message.answer("❌ **Invalid number!** Use only numbers (e.g., 10.5)")
    except Exception as e:
        await message.answer(f"❌ **Error:** {str(e)}")
    
    await state.finish()
    await admin_panel(message)

# --- ADMIN ACTIONS ---
@dp.message_handler(state=AdminNotice.waiting_for_text)
async def set_notice_save(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("❌ Unauthorized!")
        await state.finish()
        return
    update_setting('notice', message.text)
    await message.answer("✅ Notice updated!")
    await state.finish()
    await admin_panel(message)

@dp.callback_query_handler(lambda c: c.data.startswith(("appr_user_", "rej_user_")), state="*")
async def verify_action(call: types.CallbackQuery):
    if call.from_user.id not in ADMIN_IDS: return
    parts = call.data.split("_")
    action = parts[1]
    uid = int(parts[2])
    
    conn = get_db_connection()
    c = conn.cursor()
    
    rate = float(get_setting('earn_gmail'))
    if action == "appr":
        c.execute("UPDATE users SET status='verified', balance=balance+?, account_index=account_index+1 WHERE user_id=?", (rate, uid))
        c.execute("SELECT referrer_id, referral_paid FROM users WHERE user_id=?", (uid,))
        ref_data = c.fetchone()
        ref_rate = float(get_setting('earn_referral'))
        if ref_data and ref_data[0] != 0 and ref_data[1] == 0:
            c.execute("UPDATE users SET balance=balance+?, referral_count=referral_count+1 WHERE user_id=?", (ref_rate, ref_data[0]))
            c.execute("UPDATE users SET referral_paid=1 WHERE user_id=?", (uid,))
        
        try:
            await bot.send_message(uid, f"✅ **Approved!** +{rate} TK")
        except: pass
    else:
        c.execute("UPDATE users SET status='rejected' WHERE user_id=?", (uid,))
        try:
            await bot.send_message(uid, "❌ Submission rejected.")
        except: pass
    
    conn.commit()
    conn.close()
    await call.answer("Done!")
    await admin_panel(call.message)

@dp.callback_query_handler(lambda c: c.data.startswith(("pay_yes_", "pay_no_")), state="*")
async def pay_action(call: types.CallbackQuery):
    if call.from_user.id not in ADMIN_IDS: return
    parts = call.data.split("_")
    action = parts[1]
    wid = int(parts[2])
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT user_id, amount FROM withdrawals WHERE id=?", (wid,))
    row = c.fetchone()
    if not row: 
        conn.close()
        return
    uid, amt = row
    
    if action == "yes":
        c.execute("SELECT balance FROM users WHERE user_id=?", (uid,))
        bal_row = c.fetchone()
        bal = bal_row[0] if bal_row else 0
        if bal < amt:
            c.execute("UPDATE withdrawals SET status='rejected' WHERE id=?", (wid,))
            await call.answer("❌ Insufficient balance!", show_alert=True)
        else:
            c.execute("UPDATE users SET balance=balance-? WHERE user_id=?", (amt, uid))
            c.execute("UPDATE withdrawals SET status='paid' WHERE id=?", (wid,))
            try:
                await bot.send_message(uid, f"✅ **PAID!** {amt} TK sent to your account.")
            except: pass
    else:
        c.execute("UPDATE withdrawals SET status='rejected' WHERE id=?", (wid,))
        try:
            await bot.send_message(uid, "❌ Withdrawal rejected.")
        except: pass
    
    conn.commit()
    conn.close()
    await call.answer("Done!")
    await admin_panel(call.message)

@dp.message_handler(state=AdminBanSystem.waiting_for_id)
async def ban_user(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("❌ Unauthorized!")
        await state.finish()
        return
        
    try:
        uid = int(message.text)
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT banned FROM users WHERE user_id=?", (uid,))
        current_ban = c.fetchone()
        new_status = 0 if current_ban and current_ban[0] == 1 else 1
        c.execute("UPDATE users SET banned=? WHERE user_id=?", (new_status, uid))
        conn.commit()
        conn.close()
        status = "BANNED" if new_status == 1 else "UNBANNED"
        await message.answer(f"✅ User {uid} {status}")
    except:
        await message.answer("❌ Invalid ID")
    await state.finish()

@dp.callback_query_handler(lambda c: c.data.startswith("reply_ticket_"), state="*")
async def admin_reply_ticket(call: types.CallbackQuery):
    if call.from_user.id not in ADMIN_IDS: return
    parts = call.data.split("_")
    tid = int(parts[2])
    uid = int(parts[3])
    
    await call.answer(f"💬 Reply to user {uid} for ticket #{tid}", show_alert=False)

# --- BROADCAST ---
@dp.message_handler(state=AdminBroadcast.waiting_for_message)
async def broadcast_send(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("❌ Unauthorized!")
        await state.finish()
        return
        
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT user_id FROM users WHERE banned=0")
    users = c.fetchall()
    conn.close()
    
    cnt = 0
    await message.answer("⏳ Broadcasting...")
    for u in users:
        try:
            await bot.send_message(u[0], f"📢 **ANNOUNCEMENT**\n\n{message.text}", parse_mode="Markdown")
            cnt += 1
            await asyncio.sleep(0.05)
        except:
            pass
    await message.answer(f"✅ Sent to **{cnt}/{len(users)}** users!", parse_mode="Markdown")
    await state.finish()

if __name__ == '__main__':
    print("🤖 Pro Gmail Farmer Bot Started on Termux...")
    print("✅ Many Earn Module Loaded Successfully!")
    try:
        executor.start_polling(dp, skip_updates=True)
    except Exception as e:
        print(f"CRITICAL ERROR: {e}")
        
        
        ey code r sathe nicher code ta add kore daw and amar ey code er modde admin panel e kichu option thik moto kaj kortece na seta thik kore dio  and dont change my main code,
        
        # 🔥 ADS SYSTEM MODULE - REPLACE YOUR EXISTING MANY EARN SECTION
# Line ~650 onwards - COMPLETE REPLACEMENT

import requests
import random
import time
from datetime import datetime, timedelta

# 🔥 REAL ADS DATABASE (UPDATE THESE WITH YOUR LINKS)
ADS_DATABASE = {
    "video_ads": [
        {"name": "📱 Video Ad #1", "url": "https://richads.com/click.php?offer_id=12345&user=YOURID", "reward": 12.0, "time": 30, "daily_limit": 8},
        {"name": "🎥 YouTube Short", "url": "https://youtu.be/dQw4w9WgXcQ?si=yourtrack", "reward": 10.0, "time": 25, "daily_limit": 10},
        {"name": "🔥 Hot Video", "url": "https://propellerads.com/click?p=yourpixel", "reward": 15.0, "time": 35, "daily_limit": 6},
        {"name": "💎 Premium Ad", "url": "https://cpagrip.com/show.php?s=123456", "reward": 20.0, "time": 45, "daily_limit": 4},
    ],
    "ptc_ads": [
        {"name": "🖱️ PTC Ad A", "url": "https://ptcwall.com/?ref=yourid123", "reward": 8.0, "time": 15, "daily_limit": 12},
        {"name": "🌐 Quick Visit", "url": "https://bit.ly/yourshortlink1", "reward": 6.0, "time": 10, "daily_limit": 15},
        {"name": "🛒 Shopping Deal", "url": "https://adtima.vn/click?camp=abc123", "reward": 9.0, "time": 20, "daily_limit": 10},
    ],
    "games": [
        {"name": "🎮 Soccer Stars", "url": "https://t.me/soccerstarsbot?startgame", "reward": 25.0, "time": 60, "daily_limit": 3},
        {"name": "🎰 Hamster Kombat", "url": "https://t.me/hamster_kombat_bot/start", "reward": 30.0, "time": 45, "daily_limit": 2},
        {"name": "⚽ Penalty Shoot", "url": "https://t.me/penalty_shootout_bot/start", "reward": 18.0, "time": 40, "daily_limit": 4},
    ],
    "telegram_channels": [
        {"name": "📢 VIP Channel", "url": "https://t.me/+yourvipchannel", "reward": 15.0, "time": 0, "daily_limit": 1},
        {"name": "🎁 Giveaway", "url": "https://t.me/+giveawaygroup", "reward": 20.0, "time": 0, "daily_limit": 1},
    ]
}

# 🗄️ User Ads Data Storage
user_ads_data = {}

def get_user_ads_data(user_id):
    if user_id not in user_ads_data:
        user_ads_data[user_id] = {
            "today_ads": {},
            "total_ads": 0,
            "total_earned": 0.0,
            "reset_date": datetime.now().date()
        }
    return user_ads_data[user_id]

def reset_daily_ads(user_id):
    today = datetime.now().date()
    data = get_user_ads_data(user_id)
    if data["reset_date"] != today:
        data["today_ads"] = {}
        data["reset_date"] = today

def can_do_ad(user_id, ad_type):
    reset_daily_ads(user_id)
    data = get_user_ads_data(user_id)
    if ad_type not in data["today_ads"]:
        data["today_ads"][ad_type] = 0
    return data["today_ads"][ad_type] < ADS_DATABASE[ad_type][0]["daily_limit"]

def complete_ad(user_id, ad_type, reward):
    data = get_user_ads_data(user_id)
    data["today_ads"][ad_type] = data["today_ads"].get(ad_type, 0) + 1
    data["total_ads"] += 1
    data["total_earned"] += reward
    return True

# 🔥 MAIN ADS HANDLER
async def ads_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    
    reset_daily_ads(user_id)
    data = get_user_ads_data(user_id)
    
    keyboard = []
    
    # Video Ads
    if can_do_ad(user_id, "video_ads"):
        ad = random.choice(ADS_DATABASE["video_ads"])
        keyboard.append([InlineKeyboardButton(f"{ad['name']} (+{ad['reward']} TK)", 
                                            callback_data=f"watch_ad:{ad['url']}:{ad['reward']}:{ad['time']}:{len(ADS_DATABASE['video_ads'])}")])
    
    # PTC Ads  
    if can_do_ad(user_id, "ptc_ads"):
        ad = random.choice(ADS_DATABASE["ptc_ads"])
        keyboard.append([InlineKeyboardButton(f"{ad['name']} (+{ad['reward']} TK)", 
                                            callback_data=f"watch_ad:{ad['url']}:{ad['reward']}:{ad['time']}:{len(ADS_DATABASE['ptc_ads'])}")])
    
    # Games
    if can_do_ad(user_id, "games"):
        ad = random.choice(ADS_DATABASE["games"])
        keyboard.append([InlineKeyboardButton(f"{ad['name']} (+{ad['reward']} TK)", 
                                            callback_data=f"watch_ad:{ad['url']}:{ad['reward']}:{ad['time']}:{len(ADS_DATABASE['games'])}")])
    
    # Telegram Channels
    if can_do_ad(user_id, "telegram_channels"):
        ad = random.choice(ADS_DATABASE["telegram_channels"])
        keyboard.append([InlineKeyboardButton(f"{ad['name']} (+{ad['reward']} TK)", 
                                            callback_data=f"watch_ad:{ad['url']}:{ad['reward']}:{ad['time']}:{len(ADS_DATABASE['telegram_channels'])}")])
    
    # Stats Row
    stats_text = f"📊 Today: {sum(data['today_ads'].values())} ads\n💰 Total Earned: {data['total_earned']:.1f} TK"
    keyboard.append([InlineKeyboardButton("📊 Stats", callback_data="ads_stats")])
    
    # Back Button
    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="many_earn_menu")])
    
    await query.edit_message_text(
        "🚀 **Many Earn - Ads System**\n\n"
        f"💰 **Today Earned:** {sum([v*float(k.split(':')[2]) for k,v in data['today_ads'].items()])} TK\n"
        f"📈 **Total Ads:** {data['total_ads']} | **Lifetime:** {data['total_earned']:.1f} TK\n\n"
        "👇 **Choose Ad Type:**",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )

# ⏱️ AD WATCH TIMER
async def watch_ad_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    try:
        data = query.data.split(":")
        if data[0] != "watch_ad":
            return
            
        ad_url, reward, watch_time, ad_type_count = data[1], float(data[2]), int(data[3]), int(data[4])
        
        user_id = query.from_user.id
        
        # Timer Message
        msg = await query.edit_message_text(
            f"⏳ **Watching Ad...**\n\n"
            f"💰 **Reward:** {reward} TK\n"
            f"⏱️ **Time Left:** {watch_time}s\n\n"
            f"👆 **Keep this screen open!**",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔗 Open Ad", url=ad_url)],
                [InlineKeyboardButton("✅ I Watched!", callback_data=f"claim_ad:{ad_url}:{reward}:{watch_time}:{ad_type_count}")]
            ])
        )
        
        # Auto timer (optional)
        context.job_queue.run_once(claim_ad_auto, watch_time, 
                                 context=(user_id, reward, ad_url, ad_type_count, msg.message_id),
                                 name=f"ad_timer_{user_id}")
        
    except Exception as e:
        await query.edit_message_text("❌ Error loading ad!")

# 💰 CLAIM REWARD
async def claim_ad_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("✅ Claimed!")
    
    try:
        data = query.data.split(":")
        if data[0] != "claim_ad":
            return
            
        reward = float(data[2])
        ad_type_count = int(data[4])
        user_id = query.from_user.id
        
        # Verify & Credit
        if complete_ad(user_id, f"ad_type_{ad_type_count}", reward):
            await add_balance(user_id, reward)  # Your existing balance function
            await query.edit_message_text(
                f"🎉 **AD COMPLETED!**\n\n"
                f"💰 **+{reward} TK Added!**\n"
                f"🔥 Great job!\n\n"
                f"👇 Continue earning:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 More Ads", callback_data="ads_menu")]])
            )
        else:
            await query.edit_message_text("❌ Daily limit reached!")
            
    except:
        await query.edit_message_text("❌ Invalid claim!")

# Auto claim (for testing)
async def claim_ad_auto(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    user_id, reward, ad_url, ad_type_count, message_id = job.data
    try:
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=message_id,
            text=f"🎉 **Auto-Completed! +{reward} TK**\n\nKeep earning!"
        )
        complete_ad(user_id, f"ad_type_{ad_type_count}", reward)
        await add_balance(user_id, reward)
    except:
        pass

# 📊 STATS
async def ads_stats_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    data = get_user_ads_data(user_id)
    
    total_today = sum(data['today_ads'].values())
    today_earned = sum([v*10 for v in data['today_ads'].values()])  # Average 10TK/ad
    
    await query.edit_message_text(
        f"📊 **Your Ads Stats**\n\n"
        f"📅 **Today:** {total_today} ads | {today_earned} TK\n"
        f"📈 **Lifetime:** {data['total_ads']} ads | {data['total_earned']:.1f} TK\n"
        f"⭐ **Avg/Day:** {total_today} ads\n\n"
        f"🔥 Keep going!",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🚀 More Ads", callback_data="ads_menu")],
            [InlineKeyboardButton("🔙 Back", callback_data="many_earn_menu")]
        ])
    )

# 🔥 MAIN MENU INTEGRATION - Replace your many_earn_menu
async def many_earn_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    keyboard = [
        [InlineKeyboardButton("🚀 Ads System", callback_data="ads_menu")],
        [InlineKeyboardButton("📱 PTC Tasks", callback_data="ptc_menu")],
        [InlineKeyboardButton("📊 My Stats", callback_data="earn_stats")],
        [InlineKeyboardButton("🔙 Main Menu", callback_data="main_menu")]
    ]
    
    await query.edit_message_text(
        "💼 **Many Earn Panel**\n\n"
        "🚀 **Earn REAL Money Daily!**\n\n"
        "👇 Choose earning method:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

# 🔔 REGISTER HANDLERS (Add to your main.py)
application.add_handler(CallbackQueryHandler(ads_handler, pattern="^ads_menu$"))
application.add_handler(CallbackQueryHandler(watch_ad_handler, pattern="^watch_ad:"))
application.add_handler(CallbackQueryHandler(claim_ad_handler, pattern="^claim_ad:"))
application.add_handler(CallbackQueryHandler(ads_stats_handler, pattern="^ads_stats$"))
application.add_handler(CallbackQueryHandler(many_earn_menu, pattern="^many_earn_menu$"))
