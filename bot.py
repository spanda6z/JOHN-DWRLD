
import asyncio
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup,
    InlineKeyboardButton, BotCommand
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
DB_PATH = os.getenv("DB_PATH", "mirror_x.sqlite3")
BOT_USERNAME = os.getenv("BOT_USERNAME", "")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mirror_x")

bot = Bot(
    BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
dp = Dispatcher()


class UserInput(StatesGroup):
    waiting_public_address = State()
    waiting_master_address = State()
    waiting_support_message = State()


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db():
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            created_at TEXT NOT NULL,
            wallet_address TEXT,
            copy_mode TEXT DEFAULT 'off',
            referral_code TEXT UNIQUE,
            referred_by INTEGER
        );

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            event TEXT NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS followed_traders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            address TEXT NOT NULL,
            UNIQUE(user_id, address)
        );

        CREATE TABLE IF NOT EXISTS settings (
            user_id INTEGER PRIMARY KEY,
            max_trade_sol REAL DEFAULT 0.05,
            daily_limit_sol REAL DEFAULT 0.2,
            slippage_bps INTEGER DEFAULT 100
        );
        """)


def referral_code(user_id):
    return f"MX{user_id:x}".upper()


def log_event(user_id, event, details=""):
    with db() as conn:
        conn.execute(
            """INSERT INTO events
            (user_id,event,details,created_at)
            VALUES(?,?,?,?)""",
            (user_id, event, details[:500], now())
        )


def upsert_user(user, referred_by=None):
    with db() as conn:
        conn.execute("""
            INSERT INTO users
            (user_id,username,first_name,created_at,
             referral_code,referred_by)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
            username=excluded.username,
            first_name=excluded.first_name
        """, (
            user.id,
            user.username,
            user.first_name,
            now(),
            referral_code(user.id),
            referred_by
        ))


def get_user(user_id):
    with db() as conn:
        return conn.execute(
            "SELECT * FROM users WHERE user_id=?",
            (user_id,)
        ).fetchone()


def is_admin(user_id):
    return user_id in ADMIN_IDS


async def notify_admins(text):
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                "🔔 <b>MIRROR X ADMIN ALERT</b>\n\n" + text
            )
        except Exception:
            log.exception("Admin notification failed")


def kb(rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=data
                )
                for label, data in row
            ]
            for row in rows
        ]
    )


def welcome_kb():
    return kb([
        [("CONTINUE →", "continue")]
    ])


def wallet_kb():
    return kb([
        [
            ("🆕 Create Wallet", "wallet_create"),
            ("📥 Import Wallet", "wallet_import")
        ],
        [("← Back", "welcome_back")]
    ])


def main_kb():
    return kb([
        [
            ("⚡ Copy Trading", "copy"),
            ("💳 My Wallet", "wallet")
        ],
        [
            ("🔄 Buy / Sell", "trade"),
            ("📊 Market", "market")
        ],
        [
            ("📜 Trade History", "history"),
            ("📈 Portfolio", "portfolio")
        ],
        [
            ("👥 Referrals", "referrals"),
            ("🔔 Notifications", "notifications")
        ],
        [
            ("⚙️ Settings", "settings"),
            ("🎧 Support", "support")
        ]
    ])


def copy_kb():
    return kb([
        [
            ("⚡ Auto Mode", "mode_auto"),
            ("✋ Manual Mode", "mode_manual")
        ],
        [
            ("👥 Followed Traders", "traders"),
            ("➕ Add Trader", "add_trader")
        ],
        [
            ("⚙️ Copy Settings", "copy_settings"),
            ("⏸ Pause Copying", "mode_pause")
        ],
        [("← Main Menu", "home")]
    ])


def wallet_menu_kb():
    return kb([
        [
            ("📋 Copy Address", "wallet_address"),
            ("🔄 Refresh", "wallet_refresh")
        ],
        [
            ("🔗 Connect / Change", "wallet_connect"),
            ("🛡 Security", "wallet_security")
        ],
        [("← Main Menu", "home")]
    ])


def back_home():
    return kb([
        [("← Main Menu", "home")]
    ])


async def show_home(target, user_id):
    row = get_user(user_id)
    address = row["wallet_address"] if row else None
    mode = row["copy_mode"] if row else "off"

    display = (
        address[:5] + "…" + address[-5:]
        if address else "Not connected"
    )

    text = (
        "🚀 <b>MIRROR X DASHBOARD</b>\n\n"
        "🌐 Network: <b>Solana</b>\n"
        f"💳 Wallet: <code>{display}</code>\n"
        f"⚡ Copy mode: <b>{mode.upper()}</b>\n\n"
        "Choose an option below."
    )

    if isinstance(target, CallbackQuery):
        await target.message.edit_text(
            text,
            reply_markup=main_kb()
        )
    else:
        await target.answer(
            text,
            reply_markup=main_kb()
        )


def valid_solana_address(value):
    alphabet = r"[1-9A-HJ-NP-Za-km-z]"
    return bool(
        re.fullmatch(alphabet + r"{32,44}", value.strip())
    )


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()

    parts = (message.text or "").split(maxsplit=1)
    referred_by = None

    if len(parts) == 2 and parts[1].startswith("MX"):
        code = parts[1].strip().upper()

        with db() as conn:
            ref = conn.execute(
                "SELECT user_id FROM users WHERE referral_code=?",
                (code,)
            ).fetchone()

        if ref and ref["user_id"] != message.from_user.id:
            referred_by = ref["user_id"]

    upsert_user(message.from_user, referred_by)

    log_event(
        message.from_user.id,
        "START",
        "User ran /start"
    )

    await notify_admins(
        "🆕 <b>START</b>\n"
        f"User ID: <code>{message.from_user.id}</code>\n"
        f"Username: @{message.from_user.username or 'not set'}\n"
        f"Name: {message.from_user.first_name or 'not set'}"
    )

    await message.answer(
        "🚀 <b>WELCOME TO MIRROR X</b>\n\n"
        "Your gateway to Solana trading and copy-trading.\n\n"
        "Monitor trading activity and explore market information.\n\n"
        "Manage your connected wallet and follow trading signals.\n\n"
        "Choose how you want to get started.",
        reply_markup=welcome_kb()
    )


@dp.message(Command("admin"))
async def admin_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Access denied.")
        return

    await message.answer(
        "👑 <b>MIRROR X ADMIN</b>",
        reply_markup=kb([
            [
                ("👥 All Users", "admin_users"),
                ("📡 Activity", "admin_activity")
            ],
            [
                ("⚡ Trade Monitor", "admin_trades"),
                ("🔗 Referrals", "admin_refs")
            ],
            [
                ("🛑 Emergency Pause", "admin_pause"),
                ("📊 Statistics", "admin_stats")
            ]
        ])
    )


@dp.callback_query(F.data == "continue")
async def continue_flow(call: CallbackQuery):
    log_event(call.from_user.id, "CONTINUE")

    await notify_admins(
        f"➡️ User <code>{call.from_user.id}</code> clicked Continue."
    )

    await call.message.edit_text(
        "💳 <b>WALLET SETUP</b>\n\n"
        "Create a wallet in a trusted wallet app or connect "
        "an existing public address.\n\n"
        "⚠️ Never send a seed phrase or private key to this bot.",
        reply_markup=wallet_kb()
    )
    await call.answer()


@dp.callback_query(F.data == "welcome_back")
async def welcome_back(call: CallbackQuery):
    await call.message.edit_text(
        "🚀 <b>WELCOME TO MIRROR X</b>",
        reply_markup=welcome_kb()
    )
    await call.answer()


@dp.callback_query(
    F.data.in_({
        "wallet_create",
        "wallet_import",
        "wallet_connect"
    })
)
async def wallet_connect_start(
    call: CallbackQuery,
    state: FSMContext
):
    event = {
        "wallet_create": "CREATE_WALLET_REQUESTED",
        "wallet_import": "IMPORT_WALLET_REQUESTED",
        "wallet_connect": "WALLET_CONNECT_REQUESTED"
    }[call.data]

    log_event(call.from_user.id, event)

    await notify_admins(
        f"💳 <b>{event}</b>\n"
        f"User ID: <code>{call.from_user.id}</code>\n"
        "No recovery phrase or private key was requested."
    )

    await state.set_state(
        UserInput.waiting_public_address
    )

    await call.message.edit_text(
        "🔗 <b>CONNECT SOLANA WALLET</b>\n\n"
        "Open Phantom or another trusted Solana wallet, "
        "copy your public address, and send it here.\n\n"
        "Do not send your recovery phrase or private key.",
        reply_markup=back_home()
    )
    await call.answer()


@dp.message(UserInput.waiting_public_address)
async def save_public_address(
    message: Message,
    state: FSMContext
):
    address = (message.text or "").strip()

    if not valid_solana_address(address):
        await message.answer(
            "That doesn't look like a valid Solana public address. "
            "Please send only the public address."
        )
        return

    with db() as conn:
        conn.execute(
            "UPDATE users SET wallet_address=? WHERE user_id=?",
            (address, message.from_user.id)
        )

    await state.clear()

    log_event(
        message.from_user.id,
        "WALLET_CONNECTED",
        address
    )

    await notify_admins(
        "✅ <b>WALLET CONNECTED</b>\n"
        f"User ID: <code>{message.from_user.id}</code>\n"
        f"Public address: <code>{address}</code>"
    )

    await message.answer(
        "✅ <b>Public wallet address saved.</b>\n\n"
        "This does not give the bot permission to move funds.",
        reply_markup=main_kb()
    )


@dp.callback_query(F.data == "home")
async def home(call: CallbackQuery):
    await show_home(call, call.from_user.id)
    await call.answer()


@dp.callback_query(F.data == "copy")
async def copy_menu(call: CallbackQuery):
    log_event(call.from_user.id, "OPEN_COPY_TRADING")

    await notify_admins(
        f"⚡ User <code>{call.from_user.id}</code> opened Copy Trading."
    )

    await call.message.edit_text(
        "⚡ <b>COPY TRADING</b>\n\n"
        "Choose Auto or Manual. This starter uses paper-trading mode.",
        reply_markup=copy_kb()
    )
    await call.answer()


@dp.callback_query(
    F.data.in_({
        "mode_auto",
        "mode_manual",
        "mode_pause"
    })
)
async def set_mode(call: CallbackQuery):
    mode = {
        "mode_auto": "auto",
        "mode_manual": "manual",
        "mode_pause": "off"
    }[call.data]

    with db() as conn:
        conn.execute(
            "UPDATE users SET copy_mode=? WHERE user_id=?",
            (mode, call.from_user.id)
        )

    log_event(
        call.from_user.id,
        "COPY_MODE_CHANGED",
        mode
    )

    await notify_admins(
        "⚙️ <b>COPY MODE CHANGED</b>\n"
        f"User ID: <code>{call.from_user.id}</code>\n"
        f"Mode: <b>{mode.upper()}</b>"
    )

    messages = {
        "auto": "⚡ Auto mode selected. Paper signals will be processed automatically.",
        "manual": "✋ Manual mode selected. Signals will wait for approval.",
        "off": "⏸ Copying paused."
    }

    await call.message.edit_text(
        messages[mode],
        reply_markup=copy_kb()
    )
    await call.answer()


@dp.callback_query(F.data == "wallet")
async def wallet_menu(call: CallbackQuery):
    row = get_user(call.from_user.id)
    address = row["wallet_address"] if row else None

    display = (
        f"<code>{address}</code>"
        if address else "<i>No public address connected</i>"
    )

    await call.message.edit_text(
        "💳 <b>MY WALLET</b>\n\n"
        f"Public address:\n{display}\n\n"
        "For real transfers, use your wallet app directly.",
        reply_markup=wallet_menu_kb()
    )
    await call.answer()


@dp.callback_query(F.data == "wallet_address")
async def wallet_address(call: CallbackQuery):
    row = get_user(call.from_user.id)
    address = row["wallet_address"] if row else None

    await call.answer(
        address or "No wallet address connected.",
        show_alert=True
    )


@dp.callback_query(
    F.data.in_({"wallet_refresh", "wallet_security"})
)
async def wallet_misc(call: CallbackQuery):
    await call.message.edit_text(
        "🛡 <b>WALLET SECURITY</b>\n\n"
        "Never share your seed phrase or private key. "
        "Use your wallet app to sign transactions.",
        reply_markup=wallet_menu_kb()
    )
    await call.answer()


@dp.callback_query(F.data == "trade")
async def trade_menu(call: CallbackQuery):
    log_event(call.from_user.id, "OPEN_BUY_SELL")

    await notify_admins(
        f"🔄 User <code>{call.from_user.id}</code> opened Buy/Sell."
    )

    await call.message.edit_text(
        "🔄 <b>BUY / SELL</b>\n\n"
        "Live order execution is not enabled. "
        "Use paper-trading simulations.",
        reply_markup=kb([
            [
                ("🟢 Simulate Buy", "paper_buy"),
                ("🔴 Simulate Sell", "paper_sell")
            ],
            [("← Main Menu", "home")]
        ])
    )
    await call.answer()


@dp.callback_query(
    F.data.in_({"paper_buy", "paper_sell"})
)
async def paper_trade(call: CallbackQuery):
    side = (
        "BUY"
        if call.data == "paper_buy"
        else "SELL"
    )

    log_event(
        call.from_user.id,
        "PAPER_TRADE",
        side
    )

    await notify_admins(
        f"🧪 Paper {side} requested by user "
        f"<code>{call.from_user.id}</code>."
    )

    await call.message.edit_text(
        f"🧪 <b>PAPER {side}</b>\n\n"
        "Simulation recorded. No blockchain transaction was sent.",
        reply_markup=back_home()
    )
    await call.answer()


@dp.callback_query(F.data == "market")
async def market(call: CallbackQuery):
    log_event(call.from_user.id, "OPEN_MARKET")

    await call.message.edit_text(
        "📊 <b>MARKET</b>\n\n"
        "Market data provider is not configured yet.",
        reply_markup=back_home()
    )
    await call.answer()


@dp.callback_query(F.data == "history")
async def history(call: CallbackQuery):
    with db() as conn:
        rows = conn.execute(
            """SELECT event,created_at FROM events
            WHERE user_id=? ORDER BY id DESC LIMIT 8""",
            (call.from_user.id,)
        ).fetchall()

    lines = [
        f"• <b>{r['event']}</b> — {r['created_at'][:19]}"
        for r in rows
    ]

    await call.message.edit_text(
        "📜 <b>RECENT ACTIVITY</b>\n\n"
        + ("\n".join(lines) if lines else "No activity yet."),
        reply_markup=back_home()
    )
    await call.answer()


@dp.callback_query(F.data == "portfolio")
async def portfolio(call: CallbackQuery):
    await call.message.edit_text(
        "📈 <b>PORTFOLIO</b>\n\n"
        "Connect a trusted read-only Solana balance and "
        "token-price provider to display portfolio valuation.",
        reply_markup=back_home()
    )
    await call.answer()


@dp.callback_query(F.data == "referrals")
async def referrals(call: CallbackQuery):
    row = get_user(call.from_user.id)
    code = (
        row["referral_code"]
        if row else referral_code(call.from_user.id)
    )

    me = await bot.get_me()
    username = BOT_USERNAME or me.username

    link = (
        f"https://t.me/{username}?start={code}"
        if username else f"Referral code: {code}"
    )

    with db() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM users WHERE referred_by=?",
            (call.from_user.id,)
        ).fetchone()[0]

    log_event(call.from_user.id, "OPEN_REFERRALS")

    await call.message.edit_text(
        "👥 <b>REFERRAL CENTER</b>\n\n"
        f"Your referral code: <code>{code}</code>\n"
        f"Your referral link:\n<code>{link}</code>\n\n"
        f"Registered referrals: <b>{count}</b>",
        reply_markup=kb([
            [
                ("📋 Show My Link", "referral_link"),
                ("📊 Refresh Stats", "referrals")
            ],
            [("← Main Menu", "home")]
        ])
    )
    await call.answer()


@dp.callback_query(F.data == "referral_link")
async def referral_link(call: CallbackQuery):
    row = get_user(call.from_user.id)
    code = row["referral_code"] if row else referral_code(call.from_user.id)

    me = await bot.get_me()
    username = BOT_USERNAME or me.username
    link = f"https://t.me/{username}?start={code}" if username else code

    await call.answer(link, show_alert=True)


@dp.callback_query(F.data == "notifications")
async def notifications(call: CallbackQuery):
    await call.message.edit_text(
        "🔔 <b>NOTIFICATION CENTER</b>\n\n"
        "Account activity and copy-mode changes are logged.",
        reply_markup=back_home()
    )
    await call.answer()


@dp.callback_query(F.data == "settings")
async def settings(call: CallbackQuery):
    await call.message.edit_text(
        "⚙️ <b>SETTINGS</b>\n\n"
        "Network: Solana\n"
        "Trading: Paper mode\n"
        "Wallet: Public-address connection only",
        reply_markup=kb([
            [
                ("🔐 Security", "wallet_security"),
                ("💳 Wallet", "wallet")
            ],
            [
                ("⚡ Copy Preferences", "copy"),
                ("🔔 Notifications", "notifications")
            ],
            [("← Main Menu", "home")]
        ])
    )
    await call.answer()


@dp.callback_query(F.data == "support")
async def support(call: CallbackQuery, state: FSMContext):
    await state.set_state(
        UserInput.waiting_support_message
    )

    await call.message.edit_text(
        "🎧 <b>SUPPORT</b>\n\n"
        "Send your support message in your next message. "
        "Do not include passwords, private keys or recovery phrases.",
        reply_markup=back_home()
    )
    await call.answer()


@dp.message(UserInput.waiting_support_message)
async def support_message(
    message: Message,
    state: FSMContext
):
    await state.clear()

    log_event(
        message.from_user.id,
        "SUPPORT_REQUEST",
        message.text or "[non-text]"
    )

    await notify_admins(
        "🎧 <b>SUPPORT REQUEST</b>\n"
        f"User ID: <code>{message.from_user.id}</code>\n"
        f"Message: {(message.text or '[non-text]')[:1500]}"
    )

    await message.answer(
        "✅ Your support request has been sent.",
        reply_markup=main_kb()
    )


@dp.callback_query(F.data == "traders")
async def traders(call: CallbackQuery):
    with db() as conn:
        rows = conn.execute(
            """SELECT address FROM followed_traders
            WHERE user_id=? ORDER BY id DESC LIMIT 10""",
            (call.from_user.id,)
        ).fetchall()

    body = "\n".join(
        f"• <code>{r['address']}</code>"
        for r in rows
    ) or "No traders added yet."

    await call.message.edit_text(
        "👥 <b>FOLLOWED TRADERS</b>\n\n" + body,
        reply_markup=kb([
            [("➕ Add Trader", "add_trader")],
            [("← Back", "copy")]
        ])
    )
    await call.answer()


@dp.callback_query(F.data == "add_trader")
async def add_trader(
    call: CallbackQuery,
    state: FSMContext
):
    await state.set_state(
        UserInput.waiting_master_address
    )

    await call.message.edit_text(
        "➕ <b>ADD TRADER</b>\n\n"
        "Send the trader's public Solana address only.",
        reply_markup=kb([
            [("← Back", "copy")]
        ])
    )
    await call.answer()


@dp.message(UserInput.waiting_master_address)
async def save_trader(
    message: Message,
    state: FSMContext
):
    address = (message.text or "").strip()

    if not valid_solana_address(address):
        await message.answer(
            "Invalid-looking Solana public address. "
            "Send a public address only."
        )
        return

    with db() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO followed_traders
            (user_id,address) VALUES(?,?)""",
            (message.from_user.id, address)
        )

    await state.clear()

    log_event(
        message.from_user.id,
        "TRADER_ADDED",
        address
    )

    await notify_admins(
        f"➕ User <code>{message.from_user.id}</code> "
        f"added trader <code>{address}</code>"
    )

    await message.answer(
        "✅ Trader added to your watchlist. "
        "No live copying is performed.",
        reply_markup=copy_kb()
    )


@dp.callback_query(F.data == "copy_settings")
async def copy_settings(call: CallbackQuery):
    await call.message.edit_text(
        "⚙️ <b>COPY SETTINGS — PAPER MODE</b>\n\n"
        "Maximum simulated trade: 0.05 SOL\n"
        "Daily simulated limit: 0.20 SOL\n"
        "Slippage setting: 1%\n\n"
        "These are demo settings.",
        reply_markup=back_home()
    )
    await call.answer()


@dp.callback_query(F.data.startswith("admin_"))
async def admin_actions(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Access denied.", show_alert=True)
        return

    action = call.data

    with db() as conn:
        if action == "admin_users":
            count = conn.execute(
                "SELECT COUNT(*) FROM users"
            ).fetchone()[0]
            text = f"👥 Total users: <b>{count}</b>"

        elif action == "admin_activity":
            rows = conn.execute(
                """SELECT user_id,event,created_at
                FROM events ORDER BY id DESC LIMIT 15"""
            ).fetchall()

            text = "📡 <b>RECENT ACTIVITY</b>\n\n" + "\n".join(
                f"• <code>{r['user_id']}</code> — "
                f"{r['event']} — {r['created_at'][:16]}"
                for r in rows
            )

        elif action == "admin_trades":
            count = conn.execute(
                "SELECT COUNT(*) FROM events WHERE event='PAPER_TRADE'"
            ).fetchone()[0]
            text = (
                f"⚡ Paper-trade actions: <b>{count}</b>\n"
                "Live execution is disabled."
            )

        elif action == "admin_refs":
            count = conn.execute(
                "SELECT COUNT(*) FROM users WHERE referred_by IS NOT NULL"
            ).fetchone()[0]
            text = f"🔗 Referred registrations: <b>{count}</b>"

        elif action == "admin_pause":
            text = (
                "🛑 Global paper-copy pause acknowledged. "
                "Live execution is not enabled."
            )
            log_event(
                call.from_user.id,
                "ADMIN_EMERGENCY_PAUSE"
            )

        elif action == "admin_stats":
            users = conn.execute(
                "SELECT COUNT(*) FROM users"
            ).fetchone()[0]
            events = conn.execute(
                "SELECT COUNT(*) FROM events"
            ).fetchone()[0]

            text = (
                "📊 <b>BOT STATISTICS</b>\n"
                f"Users: {users}\n"
                f"Events: {events}"
            )

        else:
            text = "Unknown admin action."

    await call.message.edit_text(
        text,
        reply_markup=kb([
            [("← Admin Menu", "admin_back")],
            [("🏠 User Menu", "home")]
        ])
    )
    await call.answer()


@dp.callback_query(F.data == "admin_back")
async def admin_back(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Access denied.", show_alert=True)
        return

    await call.message.edit_text(
        "👑 <b>MIRROR X ADMIN</b>",
        reply_markup=kb([
            [
                ("👥 All Users", "admin_users"),
                ("📡 Activity", "admin_activity")
            ],
            [
                ("⚡ Trade Monitor", "admin_trades"),
                ("🔗 Referrals", "admin_refs")
            ],
            [
                ("🛑 Emergency Pause", "admin_pause"),
                ("📊 Statistics", "admin_stats")
            ]
        ])
    )
    await call.answer()


async def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "Set BOT_TOKEN environment variable."
        )

    init_db()

    await bot.set_my_commands([
        BotCommand(
            command="start",
            description="Start MIRROR X"
        ),
        BotCommand(
            command="admin",
            description="Open admin dashboard"
        )
    ])

    log.info("Starting MIRROR X bot...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
