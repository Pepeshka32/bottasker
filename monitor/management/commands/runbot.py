import asyncio
import logging
import os
import re
from typing import Any

import aiohttp
from aiogram import Bot, Dispatcher, F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from asgiref.sync import sync_to_async
from bs4 import BeautifulSoup
from django.core.management.base import BaseCommand
from django.utils import timezone
from playwright.async_api import async_playwright

from monitor.models import WatchTask

logger = logging.getLogger(__name__)


class TaskWizard(StatesGroup):
    waiting_url = State()
    waiting_mode = State()
    waiting_selector = State()
    waiting_interval = State()


def extract_json_path(data: Any, path: str) -> str:
    if not path:
        return str(data)[:500]
    current = data
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            idx = int(part)
            current = current[idx] if 0 <= idx < len(current) else None
        else:
            return "Ключ не найден в JSON"
        if current is None:
            return "Значение None в JSON"
    return str(current)


async def fetch_html_value(url: str, selector: str) -> str | None:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        )
    }
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return f"HTTP {resp.status}"
                html = await resp.text()
                soup = BeautifulSoup(html, "html.parser")
                if selector:
                    el = soup.select_one(selector)
                else:
                    el = soup.find("h1") or soup.find("title")
                return el.get_text(" ", strip=True) if el else "Элемент не найден"
    except Exception as exc:
        logger.exception("HTML fetch error for %s: %s", url, exc)
        return None


async def fetch_json_value(url: str, selector: str) -> str | None:
    headers = {"Accept": "application/json", "User-Agent": "SiteTaskerBot/1.0"}
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return f"HTTP {resp.status}"
                payload = await resp.json(content_type=None)
                return extract_json_path(payload, selector)
    except Exception as exc:
        logger.exception("JSON fetch error for %s: %s", url, exc)
        return None


async def fetch_playwright_value(url: str, selector: str) -> str | None:
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.goto(url, wait_until="networkidle", timeout=25000)
                if selector:
                    loc = page.locator(selector).first
                    if await loc.count() == 0:
                        return "Селектор не найден на странице"
                    text = (await loc.inner_text()).strip()
                    return re.sub(r"\s+", " ", text)
                return (await page.title()).strip()
            finally:
                await browser.close()
    except Exception as exc:
        logger.exception("Playwright error for %s: %s", url, exc)
        return None


async def fetch_value(mode: str, url: str, selector: str) -> str | None:
    if mode == WatchTask.Mode.JSON:
        return await fetch_json_value(url, selector)
    if mode == WatchTask.Mode.PLAYWRIGHT:
        return await fetch_playwright_value(url, selector)
    return await fetch_html_value(url, selector)


@sync_to_async
def create_task_db(user_id: int, url: str, mode: str, selector: str, interval: int, initial_value: str) -> WatchTask:
    return WatchTask.objects.create(
        user_id=user_id,
        url=url,
        mode=mode,
        selector=selector,
        interval_seconds=interval,
        last_value=initial_value,
        last_checked_at=timezone.now(),
        is_active=True,
    )


@sync_to_async
def list_user_tasks_db(user_id: int) -> list[WatchTask]:
    return list(WatchTask.objects.filter(user_id=user_id).order_by("id"))


@sync_to_async
def delete_user_task_db(user_id: int, task_id: int) -> int:
    deleted, _ = WatchTask.objects.filter(id=task_id, user_id=user_id).delete()
    return deleted


@sync_to_async
def get_active_tasks_db() -> list[WatchTask]:
    return list(WatchTask.objects.filter(is_active=True).order_by("id"))


@sync_to_async
def update_task_state_db(task_id: int, new_value: str | None) -> None:
    now = timezone.now()
    if new_value is not None:
        WatchTask.objects.filter(id=task_id).update(last_value=new_value, last_checked_at=now)
    else:
        WatchTask.objects.filter(id=task_id).update(last_checked_at=now)


def mode_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="html"), KeyboardButton(text="json"), KeyboardButton(text="playwright")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


router = Router()


@router.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Бот-таскер подключен к Django ORM.\n\n"
        "Команды:\n"
        "/newtask — пошагово создать задачу (FSM)\n"
        "/list — список ваших задач\n"
        "/del <id> — удалить задачу\n"
        "/cancel — отменить текущий диалог",
        reply_markup=ReplyKeyboardRemove(),
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Создание задачи отменено.", reply_markup=ReplyKeyboardRemove())


@router.message(Command("newtask"))
async def cmd_newtask(message: types.Message, state: FSMContext):
    await state.set_state(TaskWizard.waiting_url)
    await message.answer(
        "Шаг 1/4: отправьте ссылку (URL) сайта или JSON API, который нужно отслеживать.",
        reply_markup=ReplyKeyboardRemove(),
    )


@router.message(TaskWizard.waiting_url)
async def process_url(message: types.Message, state: FSMContext):
    url = (message.text or "").strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        await message.answer("Нужна ссылка с http:// или https://. Повторите ввод.")
        return

    await state.update_data(url=url)
    await state.set_state(TaskWizard.waiting_mode)
    await message.answer(
        "Шаг 2/4: выберите режим коннекта:\n"
        "• <code>html</code> — быстрый HTML-парсинг (aiohttp + BeautifulSoup)\n"
        "• <code>json</code> — REST API / JSON-ответ\n"
        "• <code>playwright</code> — JS / SPA страницы через Chromium",
        parse_mode="HTML",
        reply_markup=mode_keyboard(),
    )


@router.message(TaskWizard.waiting_mode, F.text.in_({"html", "json", "playwright"}))
async def process_mode(message: types.Message, state: FSMContext):
    mode = message.text.strip()
    await state.update_data(mode=mode)
    await state.set_state(TaskWizard.waiting_selector)

    hint = {
        "html": "CSS-селектор (например, <code>h1</code> или <code>.price</code>) или <code>-</code> для заголовка по умолчанию.",
        "json": "Путь к полю через точку (например, <code>rates.USD</code> или <code>data.0.title</code>) или <code>-</code> для всего ответа.",
        "playwright": "CSS-селектор после рендера JS (например, <code>[data-testid=\"price\"]</code>) или <code>-</code> для title.",
    }[mode]

    await message.answer(
        f"Шаг 3/4: укажите селектор или путь для режима <b>{mode}</b>.\n{hint}",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardRemove(),
    )


@router.message(TaskWizard.waiting_mode)
async def process_mode_invalid(message: types.Message):
    await message.answer("Выберите один из вариантов: html, json или playwright.", reply_markup=mode_keyboard())


@router.message(TaskWizard.waiting_selector)
async def process_selector(message: types.Message, state: FSMContext):
    raw = (message.text or "").strip()
    selector = "" if raw in {"", "-"} else raw
    await state.update_data(selector=selector)
    await state.set_state(TaskWizard.waiting_interval)
    await message.answer(
        "Шаг 4/4: укажите интервал проверки в секундах (от 15 до 86400), например <code>120</code>.",
        parse_mode="HTML",
    )


@router.message(TaskWizard.waiting_interval)
async def process_interval(message: types.Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (15 <= int(raw) <= 86400):
        await message.answer("Введите целое число от 15 до 86400.")
        return

    interval = int(raw)
    data = await state.get_data()
    url = data["url"]
    mode = data["mode"]
    selector = data["selector"]

    status_msg = await message.answer("Выполняю первую проверку источника...")
    initial_value = await fetch_value(mode, url, selector)
    if initial_value is None:
        await status_msg.edit_text("Не удалось получить данные с ресурса. Проверьте URL, селектор или сеть.")
        await state.clear()
        return

    task = await create_task_db(
        user_id=message.from_user.id,
        url=url,
        mode=mode,
        selector=selector,
        interval=interval,
        initial_value=initial_value,
    )
    await state.clear()

    await status_msg.edit_text(
        f"Задача <b>#{task.id}</b> сохранена в БД.\n"
        f"Режим: <code>{mode}</code> | Интервал: <code>{interval}s</code>\n"
        f"Текущее значение: <code>{initial_value[:400]}</code>",
        parse_mode="HTML",
    )


@router.message(Command("list"))
async def cmd_list(message: types.Message):
    tasks = await list_user_tasks_db(message.from_user.id)
    if not tasks:
        await message.answer("Активных и сохраненных задач пока нет. Используйте /newtask.")
        return

    lines = ["<b>Ваши задачи:</b>\n"]
    for t in tasks:
        state_mark = "ON" if t.is_active else "OFF"
        sel_info = t.selector or "(default)"
        lines.append(
            f"<b>#{t.id}</b> [{state_mark}] <code>{t.mode}</code> — каждые {t.interval_seconds}с\n"
            f"URL: {t.url}\n"
            f"Селектор/путь: <code>{sel_info}</code>\n"
            f"Значение: <code>{(t.last_value or '')[:200]}</code>\n"
        )
    await message.answer("\n".join(lines), parse_mode="HTML", disable_web_page_preview=True)


@router.message(Command("del"))
async def cmd_del(message: types.Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer("Формат: <code>/del 1</code>", parse_mode="HTML")
        return

    task_id = int(parts[1].strip())
    deleted = await delete_user_task_db(message.from_user.id, task_id)
    if deleted:
        await message.answer(f"Задача #{task_id} удалена.")
    else:
        await message.answer(f"Задача #{task_id} не найдена.")


async def poll_due_tasks(bot: Bot):
    now = timezone.now()
    tasks = await get_active_tasks_db()
    for task in tasks:
        if task.last_checked_at is not None:
            elapsed = (now - task.last_checked_at).total_seconds()
            if elapsed < task.interval_seconds:
                continue

        current_value = await fetch_value(task.mode, task.url, task.selector)
        await update_task_state_db(task.id, current_value)

        if current_value is not None and current_value != task.last_value:
            text = (
                f"<b>Изменение по задаче #{task.id}</b> (<code>{task.mode}</code>)\n"
                f"URL: {task.url}\n"
                f"Было: <code>{(task.last_value or '')[:250]}</code>\n"
                f"Стало: <code>{current_value[:250]}</code>"
            )
            try:
                await bot.send_message(task.user_id, text, parse_mode="HTML", disable_web_page_preview=True)
            except Exception as exc:
                logger.exception("Failed to notify user %s for task %s: %s", task.user_id, task.id, exc)


async def run_bot_loop(token: str):
    bot = Bot(token=token)
    dp = Dispatcher()
    dp.include_router(router)

    scheduler = AsyncIOScheduler()
    scheduler.add_job(poll_due_tasks, "interval", seconds=15, args=[bot], id="poll_due_tasks", replace_existing=True)
    scheduler.start()

    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()


class Command(BaseCommand):
    help = "Запускает асинхронного Telegram-бота таскера с APScheduler и Django ORM"

    def handle(self, *args, **options):
        token = os.getenv("BOT_TOKEN", "").strip()
        if not token:
            raise RuntimeError("Не задана переменная окружения BOT_TOKEN")
        logging.basicConfig(level=logging.INFO)
        asyncio.run(run_bot_loop(token))
