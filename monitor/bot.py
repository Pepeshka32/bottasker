import asyncio
import logging
import aiosqlite
import aiohttp
from bs4 import BeautifulSoup
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# Замените на свой токен от @BotFather
BOT_TOKEN = "8393165298:AAGB_VRGTtkLU1jt8lnSc7y03PJgo9cgFd0"
DB_NAME = "tasks.db"

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
scheduler = AsyncIOScheduler()



# --- 1. Работа с базой данных ---
async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
                         CREATE TABLE IF NOT EXISTS tasks
                         (
                             id         INTEGER PRIMARY KEY AUTOINCREMENT,
                             user_id    INTEGER,
                             url        TEXT,
                             last_value TEXT
                         )
                         """)
        await db.commit()


# --- 2. Коннект к сайту и парсинг ---
async def fetch_site_data(url: str) -> str | None:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    try:
        async with aiohttp.ClientSession(headers=headers) as session:
            async with session.get(url, timeout=10) as response:
                if response.status != 200:
                    return f"HTTP Error: {response.status}"

                html = await response.text()
                soup = BeautifulSoup(html, "html.parser")

                # Пример: отслеживаем тег <title> или первый <h1>
                # Для реальных сайтов здесь указывается конкретный CSS-селектор (например, цена или заголовок)
                title = soup.find("h1") or soup.find("title")
                return title.get_text(strip=True) if title else "Контент не найден"
    except Exception as e:
        logging.error(f"Ошибка при запросе {url}: {e}")
        return None


# --- 3. Фоновая проверка всех задач ---
async def check_tasks():
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT id, user_id, url, last_value FROM tasks") as cursor:
            rows = await cursor.fetchall()

        for task_id, user_id, url, last_value in rows:
            current_value = await fetch_site_data(url)
            if current_value and current_value != last_value:
                # Обновляем значение в БД
                await db.execute(
                    "UPDATE tasks SET last_value = ? WHERE id = ?",
                    (current_value, task_id)
                )
                await db.commit()

                # Уведомляем пользователя
                text = (
                    f"🔔 <b>Обновление по задаче #{task_id}!</b>\n"
                    f"🌐 Сайт: {url}\n"
                    f"📌 Новое значение: <code>{current_value}</code>"
                )
                await bot.send_message(user_id, text, parse_mode="HTML")


# --- 4. Команды Telegram-бота ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "Привет! Я бот-таскер для мониторинга сайтов.\n\n"
        "Команды:\n"
        "/add <url> — добавить сайт в отслеживание\n"
        "/list — список активных задач\n"
        "/del <id> — удалить задачу"
    )


@dp.message(Command("add"))
async def cmd_add(message: types.Message):
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].startswith("http"):
        await message.answer("Укажите корректную ссылку. Пример:\n<code>/add https://example.com</code>",
                             parse_mode="HTML")
        return

    url = parts[1].strip()
    initial_value = await fetch_site_data(url)

    if initial_value is None:
        await message.answer("❌ Не удалось подключиться к сайту. Проверьте URL.")
        return

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT INTO tasks (user_id, url, last_value) VALUES (?, ?, ?)",
            (message.from_user.id, url, initial_value)
        )
        await db.commit()

    await message.answer(
        f"✅ Задача добавлена!\n"
        f"Текущее состояние: <code>{initial_value}</code>\n"
        f"Я сообщу, как только оно изменится.",
        parse_mode="HTML"
    )


@dp.message(Command("list"))
async def cmd_list(message: types.Message):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute(
                "SELECT id, url, last_value FROM tasks WHERE user_id = ?",
                (message.from_user.id,)
        ) as cursor:
            rows = await cursor.fetchall()

    if not rows:
        await message.answer("У вас пока нет активных задач.")
        return

    response = "📋 <b>Ваши задачи:</b>\n\n"
    for task_id, url, val in rows:
        response += f"<b>#{task_id}</b> | {url}\n└ Текущее: <i>{val}</i>\n\n"

    await message.answer(response, parse_mode="HTML")


@dp.message(Command("del"))
async def cmd_del(message: types.Message):
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Укажите ID задачи. Пример: <code>/del 1</code>", parse_mode="HTML")
        return

    task_id = int(parts[1])
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "DELETE FROM tasks WHERE id = ? AND user_id = ?",
            (task_id, message.from_user.id)
        )
        await db.commit()

    await message.answer(f"🗑 Задача #{task_id} удалена.")


# --- 5. Запуск приложения ---
async def main():
    await init_db()
    # Запуск проверки каждые 60 секунд
    scheduler.add_job(check_tasks, "interval", seconds=60)
    scheduler.start()

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())