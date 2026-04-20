import asyncio
import logging
import re
import os
from datetime import datetime, timedelta
from pytz import timezone

from aiohttp import web
import google.generativeai as genai
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# --- КОНФИГУРАЦИЯ ---
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
GEMINI_KEY = os.getenv("GEMINI_KEY")

if not TELEGRAM_TOKEN:
    raise ValueError("TELEGRAM_TOKEN is not set")

if not GEMINI_KEY:
    raise ValueError("GEMINI_KEY is not set")

# Таймзона Алматы
kz_tz = timezone("Asia/Almaty")

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
scheduler = AsyncIOScheduler(timezone=kz_tz)

# --- GEMINI ---
genai.configure(api_key=GEMINI_KEY)
model = genai.GenerativeModel("gemini-1.5-flash")


# --- WEB SERVER (Render keep-alive) ---
async def handle(request):
    return web.Response(text="Kernel v5.2 Online!")

async def run_web_server():
    app = web.Application()
    app.router.add_get("/", handle)

    runner = web.AppRunner(app)
    await runner.setup()

    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)

    await site.start()
    logging.info(f"Web server started on port {port}")


# --- STATES ---
class KernelStates(StatesGroup):
    waiting_for_sleep = State()
    waiting_for_tasks = State()


# --- NOTIFICATIONS ---
async def send_reminder(chat_id: int, task_name: str):
    try:
        await bot.send_message(
            chat_id,
            f"⏰ Kernel Reminder\nПора начинать: {task_name}"
        )
    except Exception as e:
        logging.error(f"Reminder error: {e}")


# --- START ---
@dp.message(CommandStart())
async def start(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🦾 Kernel v5.2 Online\n\n"
        "• HH:MM Задача → напоминание\n"
        "• /plan → умное расписание\n"
        "• /clear → удалить задачи"
    )


# --- CLEAR ---
@dp.message(Command("clear"))
async def clear(message: types.Message):
    scheduler.remove_all_jobs()
    await message.answer("🧹 Все задачи удалены")


# --- PLAN ---
@dp.message(Command("plan"))
async def plan(message: types.Message, state: FSMContext):
    await message.answer("Во сколько ложишься спать? (например 23:00)")
    await state.set_state(KernelStates.waiting_for_sleep)


@dp.message(KernelStates.waiting_for_sleep)
async def sleep(message: types.Message, state: FSMContext):
    await state.update_data(sleep_time=message.text)
    await message.answer("Теперь отправь список дел через запятую")
    await state.set_state(KernelStates.waiting_for_tasks)


@dp.message(KernelStates.waiting_for_tasks)
async def ai_plan(message: types.Message, state: FSMContext):
    data = await state.get_data()
    sleep_time = data.get("sleep_time", "23:00")
    now = datetime.now(kz_tz)

    status = await message.answer("🧠 Генерация плана...")

    prompt = (
        f"Сейчас {now.strftime('%H:%M')}. "
        f"Сон: {sleep_time}. "
        f"Задачи: {message.text}. "
        f"Составь план с временем (HH:MM)."
    )

    try:
        response = model.generate_content(prompt)
    except Exception as e:
        await status.edit_text("❌ ИИ временно недоступен")
        logging.error(e)
        await state.clear()
        return

    lines = response.text.split("\n")
    count = 0

    for line in lines:
        match = re.search(r"(\d{2}:\d{2})", line)
        if not match:
            continue

        time_str = match.group(1)
        task = re.sub(r"\d{2}:\d{2}", "", line).strip(" -*—")

        try:
            t = datetime.strptime(time_str, "%H:%M").time()
        except:
            continue

        run_dt = kz_tz.localize(datetime.combine(now.date(), t))

        if run_dt <= now:
            run_dt += timedelta(days=1)

        job_id = f"{message.chat.id}{time_str}{count}"

        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)

        scheduler.add_job(
            send_reminder,
            "date",
            run_date=run_dt,
            args=[message.chat.id, task or "Дело"],
            id=job_id
        )

        count += 1

    await status.edit_text(
        f"🎯 План готов\n\n{response.text}\n\nУведомлений: {count}"
    )

    await state.clear()


# --- MANUAL TASK ---
@dp.message(F.text)
async def manual(message: types.Message):
    match = re.search(r"(\d{2}:\d{2})", message.text)
    if not match:
        return

    time_str = match.group(1)
    task = message.text.replace(time_str, "").strip(" -:—")

    now = datetime.now(kz_tz)

    try:
        t = datetime.strptime(time_str, "%H:%M").time()
    except:
        await message.answer("❌ Неверное время")
        return

    run_dt = kz_tz.localize(datetime.combine(now.date(), t))

    if run_dt <= now:
        run_dt += timedelta(days=1)

    job_id = f"{message.chat.id}{time_str}{now.microsecond}"

    scheduler.add_job(
        send_reminder,
        "date",
        run_date=run_dt,
        args=[message.chat.id, task or "Напоминание"],
        id=job_id
    )

    await message.answer(f"✅ Запланировано на {run_dt.strftime('%H:%M')}")


# --- MAIN ---
async def main():
    try:
        scheduler.start()
    except Exception as e:
        logging.error(e)

    await asyncio.gather(
        run_web_server(),
        dp.start_polling(bot)
    )


if __name__ == "__main__":
    asyncio.run(main())
