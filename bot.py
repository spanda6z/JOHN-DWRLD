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
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    BotCommand
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}
DB_PATH = os.getenv("DB_PATH", "mirror_x.sqlite3")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mirror_x")

bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()


class WalletFlow(StatesGroup):
    waiting_public_address = State()


def connect_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db():
    with connect_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            created_at TEXT NOT NULL,
            wallet_address TEXT,
            wallet_action TEXT,
            copy_mode TEXT NOT NULL DEFAULT 'off',
            referral_code TEXT UNIQUE
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            event TEXT NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL
        );
        """)


def record_event(user_id: int, event: str, details: str = ""):
    with connect_db() as conn:
        conn.execute(
            "INSERT INTO events(user_id,event,details,created_at) VALUES(?,?,?,?)",
            (user_id, event, details[:500], timestamp())
        )


def save_user(user):
    code = f"MX{user.id:X}"
    with connect_db() as conn:
        conn.execute("""
            INSERT INTO users(user_id,username,first_name,created_at,referral_code)
            VALUES(?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                first_name=excluded.first_name
        """, (user.id, user.username, user.first_name, timestamp(), code))


def user_row(user_id: int):
    with connect_db() as conn:
        return conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()


async def alert_admins(text: str):
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, "ð <b>MIRROR X ADMIN ALERT</b>\n\n" + text)
        except Exception:
            log.exception("Could not notify admin %s", admin_id)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=data) for label, data in row]
        for row in rows
    ])


def welcome_keyboard():
    return keyboard([[("CONTINUE â¡ï¸", "continue")]])


def wallet_choice_keyboard():
    return keyboard([
        [("ð Create Wallet", "wallet_create"), ("ð¥ Import Wallet", "wallet_import")],
        [("â Back", "welcome")]
    ])


def main_keyboard():
    # Two buttons per row, as requested.
    return keyboard([
        [("â¡ Copy Trading", "copy"), ("ð³ My Wallet", "wallet")],
        [("ð Buy / Sell", "trade"), ("ð Market", "market")],
        [("ð Trade History", "history"), ("ð Portfolio", "portfolio")],
        [("ð¥ Referrals", "referrals"), ("ð Notifications", "notifications")],
        [("âï¸ Settings", "settings"), ("ð§ Support", "support")]
    ])


def back_keyboard(destination="home"):
    return keyboard([[("â Main Menu", destination)]])


def looks_like_solana_address(value: str) -> bool:
    # Basic format screening only; not an on-chain validation.
    return bool(re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", value.strip()))


async def show_home(target, user_id: int):
    row = user_row(user_id)
    address = row["wallet_address"] if row else None
    mode = row["copy_mode"] if row else "off"
    short_address = f"{address[:5]}â¦{address[-5:]}" if address else "Not connected"
    text = (
        "ð <b>MIRROR X DASHBOARD</b>\n\n"
        "Network: <b>Solana</b>\n"
        f"Wallet: <code>{short_address}</code>\n"
        f"Copy mode: <b>{mode.upper()}</b>\n\n"
        "Choose an option below."
    )
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=main_keyboard())
    else:
        await target.answer(text, reply_markup=main_keyboard())


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    save_user(message.from_user)
    record_event(message.from_user.id, "START")
    await alert_admins(
        f"ð <b>/start</b>\nUser ID: <code>{message.from_user.id}</code>\n"
        f"Username: @{message.from_user.username or 'not set'}"
    )
    await message.answer(
        "ð <b>WELCOME TO MIRROR X</b>\n\n"
        "Solana trading tools and wallet tracking.\n"
        "Choose wallets to follow and monitor activity.\n"
        "Buy or sell independently whenever you choose.\n"
        "Trading involves risk; copied wallets can lose value.",
        reply_markup=welcome_keyboard()
    )


@dp.message(Command("admin"))
async def admin(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("â Access denied.")
        return
    with connect_db() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    await message.answer(
        f"ð <b>MIRROR X ADMIN</b>\n\nUsers: <b>{users}</b>\nEvents: <b>{events}</b>"
    )


@dp.callback_query(F.data == "continue")
async def continue_flow(call: CallbackQuery):
    record_event(call.from_user.id, "CONTINUE")
    await alert_admins(f"â¡ï¸ User <code>{call.from_user.id}</code> pressed Continue.")
    await call.message.edit_text(
        "ð³ <b>SET UP YOUR WALLET</b>\n\n"
        "Choose an option below. Your recovery phrase and private key must stay "
        "inside your trusted wallet app â never send them to this bot.",
        reply_markup=wallet_choice_keyboard()
    )
    await call.answer()


@dp.callback_query(F.data == "welcome")
async def back_to_welcome(call: CallbackQuery):
    await call.message.edit_text(
        "ð <b>WELCOME TO MIRROR X</b>\n\nPress Continue when you're ready.",
        reply_markup=welcome_keyboard()
    )
    await call.answer()


@dp.callback_query(F.data.in_({"wallet_create", "wallet_import"}))
async def wallet_setup(call: CallbackQuery, state: FSMContext):
    action = "CREATE" if call.data == "wallet_create" else "IMPORT"
    record_event(call.from_user.id, f"WALLET_{action}_SELECTED")
    await alert_admins(
        f"ð³ User <code>{call.from_user.id}</code> selected "
        f"<b>{action} WALLET</b>."
    )
    await state.set_state(WalletFlow.waiting_public_address)

    if action == "CREATE":
        instructions = (
            "1. Open Phantom, Solflare, or another trusted Solana wallet app.\n"
            "2. Choose its option to create a new wallet.\n"
            "3. Back up the recovery phrase securely inside the wallet's "
            "official recovery process.\n"
            "4. Copy the wallet's <b>public address</b> and send it here."
        )
    else:
        instructions = (
            "1. Open Phantom, Solflare, or another trusted Solana wallet app.\n"
            "2. Use that app's official Import Wallet process.\n"
            "3. Enter your recovery phrase only inside that wallet app.\n"
            "4. Copy the wallet's <b>public address</b> and send it here."
        )

    await call.message.edit_text(
        f"ð <b>{action} WALLET SECURELY</b>\n\n"
        f"{instructions}\n\n"
        "â ï¸ <b>Security:</b> MIRROR X will never ask for, receive, or display "
        "your seed phrase or private key. The 60-second reminder is a safety "
        "check only; it does not make a Telegram secret message safe.",
        reply_markup=keyboard([[("Cancel", "home")]])
    )
    await call.answer()

    # A 60-second checklist reminder, not a private-key countdown.
    reminder = await call.message.answer(
        "â³ <b>60-second security reminder</b>\n"
        "Keep your recovery phrase in your wallet app/private offline backup. "
        "Do not paste it into Telegram."
    )
    asyncio.create_task(security_reminder(reminder.chat.id, reminder.message_id))


async def security_reminder(chat_id: int, message_id: int):
    # Avoid a per-second flood of edits. This is only a reminder, not secret expiry.
    for seconds_left in (45, 30, 15, 0):
        await asyncio.sleep(15)
        try:
            if seconds_left:
                await bot.edit_message_text(
                    f"â³ <b>Security reminder: {seconds_left} seconds</b>\n"
                    "Never send a recovery phrase or private key in Telegram.",
                    chat_id=chat_id,
                    message_id=message_id
                )
            else:
                await bot.edit_message_text(
                    "ð¡ <b>Security reminder complete.</b>\n"
                    "Your recovery phrase/private key should remain only in your wallet app.",
                    chat_id=chat_id,
                    message_id=message_id
                )
        except Exception:
            log.info("Security reminder message could not be edited.")


@dp.message(WalletFlow.waiting_public_address)
async def receive_public_address(message: Message, state: FSMContext):
    address = (message.text or "").strip()
    if not looks_like_solana_address(address):
        await message.answer(
            "That address format doesn't look right. Send only your Solana "
            "public address (usually 32â44 Base58 characters)."
        )
        return

    with connect_db() as conn:
        conn.execute(
            "UPDATE users SET wallet_address=? WHERE user_id=?",
            (address, message.from_user.id)
        )
    await state.clear()
    record_event(message.from_user.id, "WALLET_PUBLIC_ADDRESS_SAVED", address)
    await alert_admins(
        f"â <b>PUBLIC WALLET ADDRESS SAVED</b>\n"
        f"User: <code>{message.from_user.id}</code>\n"
        f"Address: <code>{address}</code>"
    )
    await message.answer(
        "â <b>Wallet address saved</b>\n\n"
        f"Address:\n<code>{address}</code>\n\n"
        "Your private key and recovery phrase remain in your wallet app. "
        "MIRROR X has not received signing access.",
        reply_markup=keyboard([
            [("Open Dashboard", "home")],
            [("Wallet Options", "wallet")]
        ])
    )


@dp.callback_query(F.data == "home")
async def home(call: CallbackQuery):
    await show_home(call, call.from_user.id)
    await call.answer()


@dp.callback_query(F.data == "wallet")
async def wallet(call: CallbackQuery):
    row = user_row(call.from_user.id)
    address = row["wallet_address"] if row and row["wallet_address"] else None
    text = (
        f"ð³ <b>MY WALLET</b>\n\nPublic address:\n<code>{address}</code>"
        if address else
        "ð³ <b>MY WALLET</b>\n\nNo public address connected yet."
    )
    await call.message.edit_text(
        text,
        reply_markup=keyboard([
            [("ð Connect / Change Address", "wallet_create")],
            [("â Main Menu", "home")]
        ])
    )
    await call.answer()


@dp.callback_query(F.data == "copy")
async def copy(call: CallbackQuery):
    record_event(call.from_user.id, "OPEN_COPY_TRADING")
    await alert_admins(f"â¡ User <code>{call.from_user.id}</code> opened Copy Trading.")
    await call.message.edit_text(
        "â¡ <b>COPY TRADING</b>\n\nChoose your preferred mode. "
        "This starter records preferences only; it does not submit live trades.",
        reply_markup=keyboard([
            [("â¡ Auto Mode", "mode_auto"), ("â Manual Mode", "mode_manual")],
            [("â¸ Turn Off", "mode_off")],
            [("â Main Menu", "home")]
        ])
    )
    await call.answer()


@dp.callback_query(F.data.in_({"mode_auto", "mode_manual", "mode_off"}))
async def set_mode(call: CallbackQuery):
    mode = {"mode_auto": "auto", "mode_manual": "manual", "mode_off": "off"}[call.data]
    with connect_db() as conn:
        conn.execute("UPDATE users SET copy_mode=? WHERE user_id=?", (mode, call.from_user.id))
    record_event(call.from_user.id, "COPY_MODE_CHANGED", mode)
    await alert_admins(f"âï¸ User <code>{call.from_user.id}</code> set copy mode to <b>{mode.upper()}</b>.")
    await call.answer(f"Mode set to {mode.upper()}.", show_alert=True)


@dp.callback_query(F.data.in_({"trade", "market", "history", "portfolio",
                               "referrals", "notifications", "settings", "support"}))
async def placeholder_sections(call: CallbackQuery):
    section = call.data.replace("_", " ").title()
    record_event(call.from_user.id, f"OPEN_{call.data.upper()}")
    await call.message.edit_text(
        f"<b>{section}</b>\n\nThis section is a starter placeholder and is not connected to live trading or market services.",
        reply_markup=back_keyboard()
    )
    await call.answer()


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Set BOT_TOKEN environment variable before starting.")
    init_db()
    await bot.set_my_commands([
        BotCommand(command="start", description="Start MIRROR X"),
        BotCommand(command="admin", description="Admin dashboard")
    ])
    log.info("MIRROR X starting")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
