import os
import json
from pathlib import Path
from datetime import time
from random import shuffle
import pandas as pd

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder, CommandHandler, ContextTypes
)

# ========= CONFIG via ENV (with safe fallbacks for local dev) =========
BOT_TOKEN = os.getenv("BOT_TOKEN", "REPLACE_ME_LOCALLY")
BOT_API_BASE_URL = os.getenv("BOT_API_BASE_URL", None)  # e.g. "https://api.telegram.org/bot" or leave empty

# Chat ID as string in env; cast to int safely
TARGET_CHAT_ID = int(os.getenv("TARGET_CHAT_ID", "1150807213"))

# XLSX path: Render (relative) vs local (absolute). You can override via env.
XLSX_PATH = Path(os.getenv("XLSX_PATH", r"E:\courses\German\bot\german_B1_to_B2_vocab.xlsx"))

SLANG_SHEET = "Slang_Colloquial"
THEME_SHEETS_TO_USE = None  # None = all non-slang sheets
DEFAULT_BATCH_SIZE = int(os.getenv("BATCH_SIZE", "10"))

TIMEZONE_STR = os.getenv("TIMEZONE", "Africa/Cairo")
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(TIMEZONE_STR)
    DEFAULT_SEND_TIME = time(hour=int(os.getenv("SEND_HOUR", "9")),
                             minute=int(os.getenv("SEND_MINUTE", "0")),
                             tzinfo=TZ)
except Exception:
    TZ = None
    DEFAULT_SEND_TIME = time(hour=int(os.getenv("SEND_HOUR", "9")),
                             minute=int(os.getenv("SEND_MINUTE", "0")))

# Persist state next to script if possible
try:
    SCRIPT_DIR = Path(__file__).resolve().parent
except NameError:
    SCRIPT_DIR = Path(".").resolve()
STATE_FILE = Path(os.getenv("STATE_FILE", str(SCRIPT_DIR / "progress_state.json")))
# ========================================================


# ================== DATA LOADING ==================
def load_vocab(xlsx_path: Path):
    xl = pd.ExcelFile(xlsx_path)
    sheets = [s for s in xl.sheet_names if s != SLANG_SHEET]
    if THEME_SHEETS_TO_USE:
        sheets = [s for s in sheets if s in THEME_SHEETS_TO_USE]
    rows = []
    for sheet in sheets:
        df = pd.read_excel(xlsx_path, sheet_name=sheet)
        for _, r in df.iterrows():
            rows.append({
                "theme": sheet,
                "german": str(r["German"]),
                "english": str(r["English"]),
                "example": str(r["Example (DE)"]),
                "prompt": str(r.get("Small-talk prompt (DE)", "")) if "Small-talk prompt (DE)" in df.columns else "",
            })
    return rows

def load_slang(xlsx_path: Path):
    df = pd.read_excel(xlsx_path, sheet_name=SLANG_SHEET)
    slang = []
    for _, r in df.iterrows():
        slang.append({
            "expression": str(r["Expression (DE)"]),
            "english": str(r["English"]),
            "example": str(r["Example (DE)"]),
        })
    return slang

# ================== STATE ==================
def read_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}

def write_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

def get_chat_state(state: dict, chat_id: int):
    s = state.setdefault(str(chat_id), {
        "index": 0,
        "batch_size": DEFAULT_BATCH_SIZE,
        "hour": DEFAULT_SEND_TIME.hour,
        "minute": DEFAULT_SEND_TIME.minute,
        "paused": False,
        "shuffle": False
    })
    return s

# ================== MSG HELPERS ==================
def format_card(row: dict) -> str:
    german = row["german"]
    english = row["english"]
    example = row["example"]
    prompt = row["prompt"]
    theme = row["theme"]
    msg = (
        f"• <b>{german}</b> — <i>{english}</i>\n"
        f"   📝 {example}\n"
    )
    if prompt and prompt.strip() and prompt != "nan":
        msg += f"   💬 {prompt}\n"
    msg += f"   <code>{theme}</code>"
    return msg

async def send_batch(context: ContextTypes.DEFAULT_TYPE, chat_id: int, batch: list[dict]):
    if not batch:
        await context.bot.send_message(chat_id=chat_id, text="Keine neuen Wörter verfügbar. 🎉")
        return
    text = "<b>Heutige Vokabeln</b>\n\n" + "\n\n".join(format_card(r) for r in batch)
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)

# ================== JOB ==================
async def daily_job(context: ContextTypes.DEFAULT_TYPE):
    state = read_state()
    chat_state = get_chat_state(state, TARGET_CHAT_ID)
    if chat_state.get("paused"):
        return

    vocab = load_vocab(XLSX_PATH)
    if chat_state.get("shuffle") and chat_state.get("index", 0) == 0:
        shuffle(vocab)

    idx = chat_state["index"]
    size = chat_state["batch_size"]
    batch = vocab[idx: idx + size]
    await send_batch(context, TARGET_CHAT_ID, batch)

    chat_state["index"] = idx + len(batch)
    write_state(state)

def reschedule_daily_job(app, hour: int, minute: int):
    for job in app.job_queue.get_jobs_by_name("daily_vocab"):
        job.schedule_removal()
    t = time(hour=hour, minute=minute, tzinfo=TZ) if TZ else time(hour=hour, minute=minute)
    app.job_queue.run_daily(daily_job, time=t, name="daily_vocab")

# ================== COMMANDS ==================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat is None:
        return
    state = read_state()
    chat_state = get_chat_state(state, update.effective_chat.id)
    write_state(state)
    txt = (
        "👋 Hi! Ich sende dir täglich B1→B2-Vokabeln aus deinem XLSX.\n\n"
        f"• Chat-ID: <code>{update.effective_chat.id}</code>\n"
        f"• Batch-Größe: <b>{chat_state['batch_size']}</b>\n"
        f"• Uhrzeit: <b>{chat_state['hour']:02d}:{chat_state['minute']:02d}</b> ({TIMEZONE_STR})\n"
        f"• Pausiert: <b>{'ja' if chat_state['paused'] else 'nein'}</b>\n\n"
        "Befehle:\n"
        "/next – sofort die nächste Portion senden\n"
        "/setbatch 5 – Batch-Größe einstellen\n"
        "/settime 08:30 – Sendezeit setzen (HH:MM)\n"
        "/pause – pausieren\n"
        "/resume – fortsetzen\n"
        "/slang – 1 zufälligen Slang-Eintrag schicken\n"
        "/status – Status anzeigen"
    )
    await update.message.reply_text(txt, parse_mode=ParseMode.HTML, disable_web_page_preview=True)

async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = read_state()
    chat_state = get_chat_state(state, update.effective_chat.id)
    vocab_len = len(load_vocab(XLSX_PATH))
    await update.message.reply_text(
        f"📊 Index: {chat_state['index']} / {vocab_len}\n"
        f"Batch: {chat_state['batch_size']}\n"
        f"Zeit: {chat_state['hour']:02d}:{chat_state['minute']:02d} ({TIMEZONE_STR})\n"
        f"Pausiert: {'ja' if chat_state['paused'] else 'nein'}\n"
        f"Shuffle: {'ja' if chat_state.get('shuffle') else 'nein'}",
        parse_mode=ParseMode.HTML
    )

async def next_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = read_state()
    chat_state = get_chat_state(state, update.effective_chat.id)
    vocab = load_vocab(XLSX_PATH)
    idx = chat_state["index"]
    size = chat_state["batch_size"]
    batch = vocab[idx: idx + size]
    await send_batch(context, update.effective_chat.id, batch)
    chat_state["index"] = idx + len(batch)
    write_state(state)

async def setbatch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Bitte gib eine Zahl an. Beispiel: /setbatch 8")
        return
    try:
        n = int(context.args[0])
        if n <= 0 or n > 100:
            raise ValueError()
    except ValueError:
        await update.message.reply_text("Ungültige Zahl. Erlaubt: 1–100.")
        return
    state = read_state()
    chat_state = get_chat_state(state, update.effective_chat.id)
    chat_state["batch_size"] = n
    write_state(state)
    await update.message.reply_text(f"✅ Batch-Größe gesetzt auf {n}.")

async def settime_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Bitte Zeit angeben (HH:MM). Beispiel: /settime 09:00")
        return
    try:
        hh, mm = context.args[0].split(":")
        hh, mm = int(hh), int(mm)
        assert 0 <= hh < 24 and 0 <= mm < 60
    except Exception:
        await update.message.reply_text("Ungültiges Format. Verwende HH:MM, z.B. 08:30")
        return
    state = read_state()
    chat_state = get_chat_state(state, update.effective_chat.id)
    chat_state["hour"] = hh
    chat_state["minute"] = mm
    write_state(state)
    reschedule_daily_job(context.application, hh, mm)
    await update.message.reply_text(
        f"⏰ Zeit gesetzt auf {hh:02d}:{mm:02d} ({TIMEZONE_STR}). Nächster Versand zur neuen Zeit."
    )

async def pause_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = read_state()
    chat_state = get_chat_state(state, update.effective_chat.id)
    chat_state["paused"] = True
    write_state(state)
    await update.message.reply_text("⏸️ Pausiert.")

async def resume_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = read_state()
    chat_state = get_chat_state(state, update.effective_chat.id)
    chat_state["paused"] = False
    write_state(state)
    await update.message.reply_text("▶️ Fortgesetzt.")

async def slang_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    slang = load_slang(XLSX_PATH)
    from random import choice
    r = choice(slang)
    msg = (
        f"🗯️ <b>{r['expression']}</b> — <i>{r['english']}</i>\n"
        f"   📝 {r['example']}"
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)

# ================== MAIN (blocking) ==================
def main():
    builder = ApplicationBuilder().token(BOT_TOKEN)
    if BOT_API_BASE_URL:
        builder = builder.base_url(BOT_API_BASE_URL)
    app = builder.build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("next", next_cmd))
    app.add_handler(CommandHandler("setbatch", setbatch_cmd))
    app.add_handler(CommandHandler("settime", settime_cmd))
    app.add_handler(CommandHandler("pause", pause_cmd))
    app.add_handler(CommandHandler("resume", resume_cmd))
    app.add_handler(CommandHandler("slang", slang_cmd))

    # schedule job
    reschedule_daily_job(app, DEFAULT_SEND_TIME.hour, DEFAULT_SEND_TIME.minute)

    app.run_polling()

if __name__ == "__main__":
    main()
