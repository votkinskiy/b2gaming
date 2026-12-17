import asyncio
import html
import logging
import os
import re
import time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

import db
from a2s_query import query_cs_server

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "977311156"))  # Твой Telegram ID
ADMIN_USERNAME = "@toni_hanzo"  # Контакт для оплаты услуг
PER_PAGE = 10  # Серверов на одной странице
UPDATE_INTERVAL = 60  # Автообновление онлайна каждые 3 минуты (в секундах)
# ===============================================

logging.basicConfig(level=logging.INFO)
router = Router()

IP_PORT_RE = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})$")


class AddServerState(StatesGroup):
    waiting_address = State()


class OrderServiceState(StatesGroup):
    waiting_address = State()


def main_keyboard(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="🎮 Мониторинг серверов")],
        [KeyboardButton(text="➕ Добавить сервер"), KeyboardButton(text="🚀 Раскрутка / Услуги")],
    ]
    if user_id == ADMIN_ID:
        rows.append([KeyboardButton(text="👑 Админ-панель")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def parse_address(text: str):
    match = IP_PORT_RE.match(text.strip())
    if not match:
        return None
    ip, port = match.group(1), int(match.group(2))
    if not (1 <= port <= 65535):
        return None
    return ip, port


def format_server_line(idx: int, srv, now: int) -> str:
    is_top = srv["top_until"] > now
    is_vip = srv["vip_until"] > now
    is_boost = srv["boost_pos"] > 0
    has_color = srv["color_until"] > now and srv["color_badge"]

    # Статус-бейдж
    if is_top:
        tier = "👑 <b>TOP</b>"
    elif is_vip:
        tier = "⭐ <b>VIP</b>"
    elif is_boost:
        tier = f"🚀 <b>BOOST</b> (кругов: {srv['boost_circles']})"
    else:
        tier = f"<b>#{idx}</b>"

    # Выделение цветом
    color_prefix = f"{srv['color_badge']} " if has_color else ""
    status_dot = "🟢" if srv["online"] else "⚫"
    name = html.escape(srv["name"])
    map_name = html.escape(srv["map"])
    addr = f"{srv['ip']}:{srv['port']}"

    if has_color:
        title = f"{color_prefix}<b><u>{name}</u></b>"
    else:
        title = f"<b>{name}</b>"

    return (
        f"{tier} | {status_dot} {title}\n"
        f"├ Карта: <code>{map_name}</code> | Игроки: <b>{srv['players']}/{srv['max_players']}</b>\n"
        f"└ IP: <code>{addr}</code>"
    )


async def render_monitoring_page(page: int = 0):
    servers = await db.get_sorted_servers()
    if not servers:
        return "Список серверов пока пуст. Добавь первый сервер через меню!", None

    total = len(servers)
    total_pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    start = page * PER_PAGE
    chunk = servers[start : start + PER_PAGE]
    now = int(time.time())

    lines = [f"🎮 <b>Мониторинг серверов CS 1.6</b> (стр. {page + 1}/{total_pages})\n"]
    for i, srv in enumerate(chunk, start=start + 1):
        lines.append(format_server_line(i, srv, now))

    lines.append("\n<i>Нажми на IP, чтобы скопировать адрес для connect.</i>")
    text = "\n\n".join(lines)

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"mon_page:{page - 1}"))
    nav_row.append(InlineKeyboardButton(text="🔄 Обновить", callback_data=f"mon_page:{page}"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"mon_page:{page + 1}"))

    kb = InlineKeyboardMarkup(inline_keyboard=[nav_row])
    return text, kb


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 <b>Добро пожаловать в мониторинг серверов CS 1.6!</b>\n\n"
        "• Смотри живой онлайн и карты серверов\n"
        "• Добавляй свой сервер бесплатно\n"
        "• Подключай <b>TOP</b>, <b>VIP</b>, <b>BOOST</b> и выделение цветом",
        reply_markup=main_keyboard(message.from_user.id),
    )


@router.message(F.text == "🎮 Мониторинг серверов")
async def show_monitoring(message: Message):
    text, kb = await render_monitoring_page(0)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("mon_page:"))
async def paginate_monitoring(callback: CallbackQuery):
    page = int(callback.data.split(":")[1])
    text, kb = await render_monitoring_page(page)
    try:
        await callback.message.edit_text(text, reply_markup=kb)
    except Exception:
        pass
    await callback.answer()


# ================== ДОБАВЛЕНИЕ СЕРВЕРА ==================
@router.message(F.text == "➕ Добавить сервер")
async def start_add_server(message: Message, state: FSMContext):
    await state.set_state(AddServerState.waiting_address)
    await message.answer(
        "Отправь адрес сервера в формате <code>IP:PORT</code>\n"
        "Например: <code>46.174.54.125:27015</code>"
    )


@router.message(AddServerState.waiting_address)
async def process_add_server(message: Message, state: FSMContext):
    parsed = parse_address(message.text or "")
    if not parsed:
        await message.answer("❌ Неверный формат. Введи адрес вида <code>46.174.54.125:27015</code>")
        return

    ip, port = parsed
    wait_msg = await message.answer("⏳ Проверяю сервер...")
    info = await query_cs_server(ip, port)

    if not info["online"]:
        await wait_msg.edit_text(
            "❌ Сервер не отвечает на A2S-запрос. Проверь, что он включён и IP:PORT указаны верно."
        )
        await state.clear()
        return

    added = await db.add_or_update_server(ip, port, message.from_user.id, info)
    await state.clear()
    if not added:
        await wait_msg.edit_text("ℹ️ Этот сервер уже есть в мониторинге.")
        return

    await wait_msg.edit_text(
        f"✅ <b>Сервер добавлен в мониторинг!</b>\n\n"
        f"Название: <b>{html.escape(info['name'])}</b>\n"
        f"Карта: <code>{html.escape(info['map'])}</code>\n"
        f"Онлайн: <b>{info['players']}/{info['max_players']}</b>\n"
        f"Адрес: <code>{ip}:{port}</code>"
    )


# ================== УСЛУГИ РАСКРУТКИ ==================
@router.message(F.text == "🚀 Раскрутка / Услуги")
async def show_services(message: Message):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="👑 Заказать TOP (30 дней)", callback_data="order:TOP")],
            [InlineKeyboardButton(text="⭐ Заказать VIP (30 дней)", callback_data="order:VIP")],
            [InlineKeyboardButton(text="🚀 Заказать BOOST (круги)", callback_data="order:BOOST")],
            [InlineKeyboardButton(text="🎨 Выделение цветом", callback_data="order:COLOR")],
        ]
    )
    await message.answer(
        "🚀 <b>Услуги продвижения в мониторинге:</b>\n\n"
        "👑 <b>TOP</b> — закрепление в самом верху списка.\n"
        "⭐ <b>VIP</b> — размещение сразу под TOP на выбранный срок.\n"
        f"🚀 <b>BOOST</b> — очередь из {db.MAX_BOOST_SLOTS} мест с вытеснением по кругу. "
        "Новый сервер встаёт на 1-е место Boost и выталкивает нижний.\n"
        "🎨 <b>Цвет</b> — яркий маркер (🔴/🟡/🟢/🟣) и выделение названия.\n\n"
        f"Выбери услугу ниже или напиши админу: {ADMIN_USERNAME}",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("order:"))
async def start_order(callback: CallbackQuery, state: FSMContext):
    service = callback.data.split(":")[1]
    await state.update_data(service=service)
    await state.set_state(OrderServiceState.waiting_address)
    await callback.message.answer(
        f"Выбрана услуга: <b>{service}</b>.\n"
        "Отправь <code>IP:PORT</code> сервера, который уже добавлен в мониторинг:"
    )
    await callback.answer()


@router.message(OrderServiceState.waiting_address)
async def process_order(message: Message, state: FSMContext):
    parsed = parse_address(message.text or "")
    if not parsed:
        await message.answer("❌ Неверный формат. Укажи <code>IP:PORT</code>.")
        return

    ip, port = parsed
    srv = await db.get_server_by_addr(ip, port)
    if not srv:
        await message.answer("❌ Сначала добавь этот сервер через кнопку «➕ Добавить сервер».")
        await state.clear()
        return

    data = await state.get_data()
    service = data.get("service", "BOOST")
    await state.clear()

    await message.answer(
        f"✅ Заявка на <b>{service}</b> для <code>{ip}:{port}</code> отправлена!\n"
        f"Для оплаты и быстрой активации напиши администратору: {ADMIN_USERNAME}"
    )

    user = message.from_user
    username = f"@{user.username}" if user.username else f"ID {user.id}"
    await message.bot.send_message(
        ADMIN_ID,
        f"🔔 <b>Новая заявка на услугу!</b>\n"
        f"От: {username}\n"
        f"Услуга: <b>{service}</b>\n"
        f"Сервер: <code>{ip}:{port}</code>\n\n"
        f"Быстрая выдача:\n"
        f"<code>/addtop {ip}:{port} 30</code>\n"
        f"<code>/addvip {ip}:{port} 30</code>\n"
        f"<code>/addboost {ip}:{port} 3</code>\n"
        f"<code>/addcolor {ip}:{port} 🔴 30</code>",
    )


# ================== АДМИН-ПАНЕЛЬ ==================
@router.message(F.text == "👑 Админ-панель")
async def admin_help(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        "👑 <b>Команды администратора:</b>\n\n"
        "• <code>/addtop IP:PORT ДНИ</code> — выдать TOP\n"
        "• <code>/addvip IP:PORT ДНИ</code> — выдать VIP\n"
        "• <code>/addboost IP:PORT КРУГИ</code> — закинуть в Boost\n"
        "• <code>/addcolor IP:PORT 🔴 ДНИ</code> — выделить цветом (🔴🟡🟢🟣🔥)\n"
        "• <code>/delserver IP:PORT</code> — удалить сервер\n"
        "• <code>/refresh</code> — принудительно обновить онлайн всех серверов"
    )


@router.message(Command("addtop"))
async def cmd_addtop(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parse_address(parts[1]) or not parts[2].isdigit():
        await message.answer("Формат: <code>/addtop 46.174.54.125:27015 30</code>")
        return
    ip, port = parse_address(parts[1])
    ok = await db.set_top(ip, port, int(parts[2]))
    await message.answer("✅ TOP выдан!" if ok else "❌ Сервер не найден в базе.")


@router.message(Command("addvip"))
async def cmd_addvip(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parse_address(parts[1]) or not parts[2].isdigit():
        await message.answer("Формат: <code>/addvip 46.174.54.125:27015 30</code>")
        return
    ip, port = parse_address(parts[1])
    ok = await db.set_vip(ip, port, int(parts[2]))
    await message.answer("✅ VIP выдан!" if ok else "❌ Сервер не найден в базе.")


@router.message(Command("addboost"))
async def cmd_addboost(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parse_address(parts[1]) or not parts[2].isdigit():
        await message.answer("Формат: <code>/addboost 46.174.54.125:27015 3</code>")
        return
    ip, port = parse_address(parts[1])
    ok = await db.add_boost(ip, port, int(parts[2]))
    await message.answer("🚀 Сервер добавлен в Boost!" if ok else "❌ Сервер не найден в базе.")


@router.message(Command("addcolor"))
async def cmd_addcolor(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 4 or not parse_address(parts[1]) or not parts[3].isdigit():
        await message.answer("Формат: <code>/addcolor 46.174.54.125:27015 🔴 30</code>")
        return
    ip, port = parse_address(parts[1])
    ok = await db.set_color(ip, port, parts[2], int(parts[3]))
    await message.answer("🎨 Выделение цветом включено!" if ok else "❌ Сервер не найден в базе.")


@router.message(Command("delserver"))
async def cmd_delserver(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parse_address(parts[1]):
        await message.answer("Формат: <code>/delserver 46.174.54.125:27015</code>")
        return
    ip, port = parse_address(parts[1])
    ok = await db.delete_server(ip, port)
    await message.answer("🗑 Сервер удалён." if ok else "❌ Сервер не найден.")


@router.message(Command("refresh"))
async def cmd_refresh(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer("⏳ Обновляю статистику всех серверов...")
    await refresh_all_servers()
    await message.answer("✅ Онлайн и карты обновлены.")


# ================== ФОНОВОЕ ОБНОВЛЕНИЕ ==================
async def refresh_all_servers():
    servers = await db.get_all_servers_raw()
    for srv in servers:
        info = await query_cs_server(srv["ip"], srv["port"])
        await db.update_server_stats(srv["id"], info)
        await asyncio.sleep(0.2)


async def background_updater():
    while True:
        try:
            await refresh_all_servers()
        except Exception as e:
            logging.error(f"Ошибка фонового опроса: {e}")
        await asyncio.sleep(UPDATE_INTERVAL)


async def main():
    await db.init_db()
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.include_router(router)

    updater_task = asyncio.create_task(background_updater())
    try:
        await dp.start_polling(bot)
    finally:
        updater_task.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())