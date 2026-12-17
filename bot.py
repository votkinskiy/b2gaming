import asyncio
import html
import io
import json
import logging
import os
import re
import time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)

import db
from a2s_query import query_cs_players, query_cs_server

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "ВСТАВЬ_СЮДА_ТОКЕН_ОТ_BOTFATHER")
ADMIN_ID = int(os.getenv("ADMIN_ID", "123456789"))
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "@твой_ник")
PER_PAGE = 7
UPDATE_INTERVAL = 180
# ===============================================

logging.basicConfig(level=logging.INFO)
router = Router()

IP_PORT_RE = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})$")

USER_UI_MSG: dict[int, int] = {}
BOT_USERNAME = ""

COLOR_OPTIONS = {
    "red": ("🔴", "Красный"),
    "yellow": ("🟡", "Жёлтый"),
    "green": ("🟢", "Зелёный"),
    "blue": ("🔵", "Синий"),
    "purple": ("🟣", "Фиолетовый"),
}


class AddServerState(StatesGroup):
    waiting_address = State()


class OrderServiceState(StatesGroup):
    waiting_address = State()


# ================== УТИЛИТЫ ДЛЯ ЧИСТОГО ЧАТА ==================
async def safe_delete_msg(message: Message):
    try:
        await message.delete()
    except TelegramBadRequest:
        pass


async def safe_delete_id(bot: Bot, chat_id: int, msg_id: int | None):
    if not msg_id:
        return
    try:
        await bot.delete_message(chat_id, msg_id)
    except TelegramBadRequest:
        pass


async def show_ui(bot: Bot, chat_id: int, text: str, reply_markup: InlineKeyboardMarkup | None = None):
    """Редактирует текущее окно бота или создаёт новое, удаляя старое."""
    msg_id = USER_UI_MSG.get(chat_id)
    if msg_id:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=text,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
            return
        except TelegramBadRequest as e:
            if "message is not modified" in str(e).lower():
                return
            await safe_delete_id(bot, chat_id, msg_id)

    sent = await bot.send_message(
        chat_id, text, reply_markup=reply_markup, disable_web_page_preview=True
    )
    USER_UI_MSG[chat_id] = sent.message_id


def parse_address(text: str):
    match = IP_PORT_RE.match(text.strip())
    if not match:
        return None
    ip, port = match.group(1), int(match.group(2))
    if not (1 <= port <= 65535):
        return None
    return ip, port


def days_left(until_ts: int, now: int) -> int:
    if until_ts <= now:
        return 0
    return max(1, (until_ts - now + 86399) // 86400)


def format_duration(seconds: int) -> str:
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def format_cooldown(seconds: int) -> str:
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    return f"{h} ч {m} мин" if h else f"{max(1, m)} мин"


# ================== ЭКРАНЫ И КЛАВИАТУРЫ ==================
def main_menu_content(user_id: int):
    text = (
        "🎮 <b>Мониторинг серверов CS 1.6</b>\n\n"
        "• Живой онлайн, карты и <b>список игроков</b> по нажатию на название сервера\n"
        "• <b>Для владельцев:</b> бесплатные уведомления о падении сервера и счётчик просмотров\n"
        f"• Бесплатный BOOST: каждые <b>{db.VOTES_FOR_BOOST} 👍</b> дают <b>+1 круг</b>\n\n"
        "Выбери нужный раздел 👇"
    )
    rows = [
        [InlineKeyboardButton(text="🎮 Мониторинг серверов", callback_data="mon:0:0")],
        [
            InlineKeyboardButton(text="➕ Добавить сервер", callback_data="add_srv"),
            InlineKeyboardButton(text="📋 Мои серверы", callback_data="my_srvs"),
        ],
        [InlineKeyboardButton(text="🚀 Раскрутка / Услуги", callback_data="services")],
    ]
    if user_id == ADMIN_ID:
        rows.append([InlineKeyboardButton(text="👑 Админ-панель", callback_data="admin_panel")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def format_server_card(idx: int, srv, now: int) -> str:
    is_top = srv["top_until"] > now
    is_vip = srv["vip_until"] > now
    is_boost = srv["boost_pos"] > 0
    has_color = srv["color_until"] > now and bool(srv["color_badge"])

    if is_top:
        tier = "👑 <b>TOP</b>"
    elif is_vip:
        tier = "⭐ <b>VIP</b>"
    elif is_boost:
        tier = f"🚀 <b>BOOST</b> ({srv['boost_circles']} кр.)"
    else:
        tier = f"<b>#{idx}</b>"

    name = html.escape(srv["name"])
    map_name = html.escape(srv["map"])
    addr = f"{srv['ip']}:{srv['port']}"
    votes = srv["votes"]
    online_str = (
        f"👤 <b>{srv['players']}/{srv['max_players']}</b>"
        if srv["online"]
        else "✖ <i>Офлайн</i>"
    )

    srv_link = f"https://t.me/{BOT_USERNAME}?start=srv_{srv['id']}" if BOT_USERNAME else ""

    if has_color:
        badge = srv["color_badge"]
        title = f'<a href="{srv_link}"><b><u>{name}</u></b></a>' if srv_link else f"<b><u>{name}</u></b>"
        body = (
            f"{badge} {tier} • {title}\n"
            f"🗺 <code>{map_name}</code> | {online_str} | 👍 {votes}\n"
            f"📋 <code>{addr}</code>"
        )
        return f"<blockquote>{body}</blockquote>"

    prefix = "▫" if srv["online"] else "✖"
    title = f'<a href="{srv_link}"><b>{name}</b></a>' if srv_link else f"<b>{name}</b>"
    return (
        f"{prefix} {tier} • {title}\n"
        f"   🗺 <code>{map_name}</code> | {online_str} | 👍 {votes}\n"
        f"   📋 <code>{addr}</code>"
    )


async def render_monitoring_page(page: int = 0, only_players: bool = False):
    servers = await db.get_sorted_servers(only_with_players=only_players)
    total_all, online_cnt, players_cnt = await db.get_monitoring_stats()

    mode_int = 1 if only_players else 0
    filter_btn = (
        InlineKeyboardButton(text="🌐 Все серверы", callback_data="mon:0:0")
        if only_players
        else InlineKeyboardButton(text="👥 С игроками", callback_data="mon:0:1")
    )

    if not servers:
        empty_text = (
            "🔍 Сейчас нет серверов с игроками онлайн.\nПереключи фильтр на «Все серверы»."
            if only_players
            else "🎮 <b>Мониторинг пока пуст.</b>\nДобавь первый сервер через главное меню!"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [filter_btn, InlineKeyboardButton(text="🔄 Обновить", callback_data=f"mon:0:{mode_int}")],
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="home")],
            ]
        )
        return empty_text, kb

    total = len(servers)
    total_pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    start = page * PER_PAGE
    chunk = servers[start : start + PER_PAGE]
    now = int(time.time())

    mode_label = "с игроками" if only_players else "все"
    header = (
        f"🎮 <b>МОНИТОРИНГ CS 1.6</b>\n"
        f"<i>Онлайн: {online_cnt}/{total_all} серв. • Игроков: {players_cnt} • Фильтр: {mode_label}</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━"
    )

    cards = [format_server_card(i, srv, now) for i, srv in enumerate(chunk, start=start + 1)]
    footer = "<i>Нажми на название сервера, чтобы посмотреть игроков и проголосовать • Тап по IP копирует адрес</i>"
    text = f"{header}\n\n" + "\n\n".join(cards) + f"\n\n{footer}"

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="⬅️", callback_data=f"mon:{page - 1}:{mode_int}"))
    nav_row.append(InlineKeyboardButton(text=f"🔄 {page + 1}/{total_pages}", callback_data=f"mon:{page}:{mode_int}"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="➡️", callback_data=f"mon:{page + 1}:{mode_int}"))

    keyboard_rows = [
        nav_row,
        [
            filter_btn,
            InlineKeyboardButton(text="🚀 В ТОП", callback_data="services"),
            InlineKeyboardButton(text="🏠 Меню", callback_data="home"),
        ],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=keyboard_rows)


async def render_server_players(server_id: int, back_page: int, back_mode: int, viewer_id: int | None = None):
    if viewer_id:
        await db.record_server_view(viewer_id, server_id)

    srv = await db.get_server_by_id(server_id)
    if not srv:
        return "❌ Сервер не найден.", InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ К списку", callback_data=f"mon:{back_page}:{back_mode}")]]
        )

    ip, port = srv["ip"], srv["port"]
    info, players, views_today = await asyncio.gather(
        query_cs_server(ip, port),
        query_cs_players(ip, port),
        db.get_server_views_today(server_id),
    )
    await db.update_server_stats(srv["id"], info)

    name = html.escape(info["name"] if info["online"] else srv["name"])
    map_name = html.escape(info["map"] if info["online"] else srv["map"])
    status_line = (
        f"👤 Игроки: <b>{info['players']}/{info['max_players']}</b>"
        if info["online"]
        else "✖ <i>Сервер сейчас офлайн</i>"
    )

    votes = srv["votes"]
    views_total = srv["views_total"]
    rem_to_boost = db.VOTES_FOR_BOOST - (votes % db.VOTES_FOR_BOOST)

    now = int(time.time())
    badges = []
    if srv["top_until"] > now:
        badges.append(f"👑 TOP ({days_left(srv['top_until'], now)} дн.)")
    if srv["vip_until"] > now:
        badges.append(f"⭐ VIP ({days_left(srv['vip_until'], now)} дн.)")
    if srv["boost_pos"] > 0:
        badges.append(f"🚀 BOOST ({srv['boost_circles']} кр.)")
    if srv["color_until"] > now and srv["color_badge"]:
        badges.append(f"{srv['color_badge']} Цвет ({days_left(srv['color_until'], now)} дн.)")
    badges_str = f"\n🏷 Статус: {' • '.join(badges)}" if badges else ""

    if not info["online"]:
        players_block = "<i>Сервер не отвечает на запрос.</i>"
    elif players is None:
        players_block = (
            "<i>Этот сервер не отдаёт список игроков (A2S_PLAYER закрыт защитой хостинга или модом).</i>"
        )
    elif not players:
        if info["players"] > 0:
            players_block = "<i>Список ников скрыт сервером (или на сервере только боты без A2S-выдачи).</i>"
        else:
            players_block = "<i>Сейчас на сервере никого нет.</i>"
    else:
        lines = []
        for idx, p in enumerate(players[:32], start=1):
            p_name = html.escape(p["name"])
            dur = format_duration(p["duration"])
            lines.append(f"<code>{idx:>2}.</code> <b>{p_name}</b> — {p['score']} фр. ({dur})")
        players_block = "\n".join(lines)

    text = (
        f"🖥 <b>{name}</b>\n"
        f"📋 IP: <code>{ip}:{port}</code>\n"
        f"🗺 Карта: <code>{map_name}</code> | {status_line}\n"
        f"👍 Голосов: <b>{votes}</b> <i>(до BOOST: {rem_to_boost})</i> | 👁 Просмотры: <b>{views_today}</b> (всего {views_total})"
        f"{badges_str}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>👥 Игроки на сервере:</b>\n{players_block}"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="👍 Голосовать (+1)",
                    callback_data=f"vote:{server_id}:{back_page}:{back_mode}",
                ),
                InlineKeyboardButton(
                    text="🔄 Обновить",
                    callback_data=f"srv:{server_id}:{back_page}:{back_mode}",
                ),
            ],
            [
                InlineKeyboardButton(text="🚀 Раскрутить", callback_data="services"),
                InlineKeyboardButton(
                    text="⬅️ К списку",
                    callback_data=f"mon:{back_page}:{back_mode}",
                ),
            ],
        ]
    )
    return text, kb


async def render_my_servers(user_id: int):
    servers = await db.get_user_servers(user_id)
    if not servers:
        text = (
            "📋 <b>Твои серверы</b>\n\n"
            "Ты ещё не добавлял серверы в мониторинг.\n"
            "После добавления ты получишь <b>бесплатные уведомления о падении</b> и <b>статистику просмотров</b>!"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="➕ Добавить сервер", callback_data="add_srv")],
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="home")],
            ]
        )
        return text, kb

    now = int(time.time())
    lines = ["📋 <b>Твои серверы в мониторинге:</b>\n"]
    btns = []

    for srv in servers:
        services = []
        if srv["top_until"] > now:
            services.append(f"👑 TOP ({days_left(srv['top_until'], now)} дн.)")
        if srv["vip_until"] > now:
            services.append(f"⭐ VIP ({days_left(srv['vip_until'], now)} дн.)")
        if srv["boost_pos"] > 0:
            services.append(f"🚀 BOOST ({srv['boost_circles']} кр.)")
        if srv["color_until"] > now and srv["color_badge"]:
            services.append(f"{srv['color_badge']} Цвет ({days_left(srv['color_until'], now)} дн.)")

        srv_status = "Онлайн" if srv["online"] else "Офлайн"
        services_str = ", ".join(services) if services else "Нет активных услуг"
        notify_str = "🔔 ВКЛ" if srv["notify_down"] else "🔕 ВЫКЛ"

        srv_link = f"https://t.me/{BOT_USERNAME}?start=srv_{srv['id']}" if BOT_USERNAME else ""
        title = (
            f'<a href="{srv_link}"><b>{html.escape(srv["name"])}</b></a>'
            if srv_link
            else f"<b>{html.escape(srv['name'])}</b>"
        )
        vote_line = f"\n└ 🔗 Ссылка: <code>{srv_link}</code>" if srv_link else ""

        lines.append(
            f"{title}\n"
            f"├ IP: <code>{srv['ip']}:{srv['port']}</code> ({srv_status}, {srv['players']}/{srv['max_players']})\n"
            f"├ 👁 Просмотры: <b>{srv['views_today']}</b> сегодня / <b>{srv['views_total']}</b> всего | 👍 {srv['votes']}\n"
            f"├ Уведомления о падении: <b>{notify_str}</b>\n"
            f"├ Услуги: <i>{services_str}</i>"
            f"{vote_line}"
        )

        toggle_label = f"{'🔕 Выкл' if srv['notify_down'] else '🔔 Вкл'} уведомления: {srv['ip']}:{srv['port']}"
        btns.append(
            [InlineKeyboardButton(text=toggle_label, callback_data=f"toggle_notify:{srv['id']}")]
        )

    btns.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="home")])
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=btns)


def services_content():
    text = (
        "🚀 <b>Услуги продвижения серверов</b>\n\n"
        "👑 <b>TOP</b> — закрепление на самых верхних позициях.\n"
        "⭐ <b>VIP</b> — размещение сразу под TOP на выбранный срок.\n"
        f"🚀 <b>BOOST</b> — очередь из {db.MAX_BOOST_SLOTS} мест с вытеснением по кругу.\n"
        "🎨 <b>Выделение цветом</b> — цветная карточка в рамке и маркер (🔴/🟡/🟢/🔵/🟣).\n\n"
        f"💡 <i>Бесплатно: каждые {db.VOTES_FOR_BOOST} голосов 👍 дают +1 круг BOOST автоматически!</i>\n\n"
        f"Выбери услугу ниже или напиши админу: {ADMIN_USERNAME}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👑 TOP", callback_data="order:TOP"),
                InlineKeyboardButton(text="⭐ VIP", callback_data="order:VIP"),
            ],
            [
                InlineKeyboardButton(text="🚀 BOOST (круги)", callback_data="order:BOOST"),
                InlineKeyboardButton(text="🎨 Цвет", callback_data="pick_color"),
            ],
            [InlineKeyboardButton(text="⬅️ В меню", callback_data="home")],
        ]
    )
    return text, kb


# ================== ОБРАБОТЧИКИ ==================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    raw_text = message.text or ""
    await safe_delete_msg(message)

    parts = raw_text.split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("srv_") and parts[1][4:].isdigit():
        srv_id = int(parts[1][4:])
        text, kb = await render_server_players(srv_id, 0, 0, viewer_id=message.from_user.id)
        await show_ui(message.bot, message.chat.id, text, kb)
        return

    tmp = await message.answer("⏳", reply_markup=ReplyKeyboardRemove())
    await safe_delete_msg(tmp)

    old_id = USER_UI_MSG.pop(message.chat.id, None)
    await safe_delete_id(message.bot, message.chat.id, old_id)

    text, kb = main_menu_content(message.from_user.id)
    await show_ui(message.bot, message.chat.id, text, kb)


@router.callback_query(F.data == "home")
async def cb_home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    text, kb = main_menu_content(callback.from_user.id)
    await show_ui(callback.bot, callback.message.chat.id, text, kb)
    await callback.answer()


@router.callback_query(F.data == "close_msg")
async def cb_close_msg(callback: CallbackQuery):
    await safe_delete_msg(callback.message)
    await callback.answer()


@router.callback_query(F.data.startswith("mon:"))
async def cb_monitoring(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    _, page_str, mode_str = callback.data.split(":")
    text, kb = await render_monitoring_page(int(page_str), only_players=(mode_str == "1"))
    await show_ui(callback.bot, callback.message.chat.id, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("srv:"))
async def cb_server_players(callback: CallbackQuery):
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    _, srv_id, back_page, back_mode = callback.data.split(":")
    await callback.answer("Обновляю...")
    text, kb = await render_server_players(
        int(srv_id), int(back_page), int(back_mode), viewer_id=callback.from_user.id
    )
    await show_ui(callback.bot, callback.message.chat.id, text, kb)


@router.callback_query(F.data.startswith("vote:"))
async def cb_vote(callback: CallbackQuery):
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    _, srv_id_s, back_page, back_mode = callback.data.split(":")
    srv_id = int(srv_id_s)

    res = await db.vote_for_server(callback.from_user.id, srv_id)
    if not res["ok"]:
        if res.get("error") == "cooldown":
            wait_str = format_cooldown(res["wait_seconds"])
            await callback.answer(
                f"⏳ Ты уже голосовал за этот сервер! Повторно через {wait_str}.",
                show_alert=True,
            )
        else:
            await callback.answer("❌ Сервер не найден.", show_alert=True)
        return

    if res["boost_awarded"]:
        await callback.answer(
            f"🎉 Голос засчитан ({res['votes']})! Сервер получил +1 бесплатный круг BOOST!",
            show_alert=True,
        )
    else:
        rem = db.VOTES_FOR_BOOST - (res["votes"] % db.VOTES_FOR_BOOST)
        await callback.answer(
            f"👍 Голос засчитан! Всего: {res['votes']} (до бесплатного BOOST ещё {rem})",
            show_alert=True,
        )

    text, kb = await render_server_players(
        srv_id, int(back_page), int(back_mode), viewer_id=callback.from_user.id
    )
    await show_ui(callback.bot, callback.message.chat.id, text, kb)


@router.callback_query(F.data == "my_srvs")
async def cb_my_servers(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    text, kb = await render_my_servers(callback.from_user.id)
    await show_ui(callback.bot, callback.message.chat.id, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("toggle_notify:"))
async def cb_toggle_notify(callback: CallbackQuery):
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    srv_id = int(callback.data.split(":")[1])
    new_state = await db.toggle_notify_down(
        srv_id, callback.from_user.id, is_admin=(callback.from_user.id == ADMIN_ID)
    )
    if new_state is None:
        await callback.answer("❌ Нет доступа к этому серверу.", show_alert=True)
        return

    status_msg = "🔔 Уведомления о падении включены!" if new_state else "🔕 Уведомления о падении отключены."
    await callback.answer(status_msg)
    text, kb = await render_my_servers(callback.from_user.id)
    await show_ui(callback.bot, callback.message.chat.id, text, kb)


# ================== ДОБАВЛЕНИЕ СЕРВЕРА ==================
@router.callback_query(F.data == "add_srv")
async def cb_add_server(callback: CallbackQuery, state: FSMContext):
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    await state.set_state(AddServerState.waiting_address)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="home")]]
    )
    await show_ui(
        callback.bot,
        callback.message.chat.id,
        "➕ <b>Добавление сервера</b>\n\n"
        "Отправь в чат адрес в формате <code>IP:PORT</code>\n"
        "Например: <code>46.174.54.125:27015</code>\n\n"
        "<i>После добавления автоматически включатся уведомления о падении и счётчик просмотров.</i>",
        kb,
    )
    await callback.answer()


@router.message(AddServerState.waiting_address)
async def process_add_server(message: Message, state: FSMContext):
    raw_text = message.text or ""
    await safe_delete_msg(message)

    parsed = parse_address(raw_text)
    if not parsed:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="home")]]
        )
        await show_ui(
            message.bot,
            message.chat.id,
            "❌ <b>Неверный формат.</b>\nОтправь адрес вида <code>46.174.54.125:27015</code>",
            kb,
        )
        return

    ip, port = parsed
    await show_ui(message.bot, message.chat.id, f"⏳ Проверяю сервер <code>{ip}:{port}</code>...")
    info = await query_cs_server(ip, port)

    back_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎮 К мониторингу", callback_data="mon:0:0")],
            [InlineKeyboardButton(text="📋 Мои серверы", callback_data="my_srvs")],
            [InlineKeyboardButton(text="🏠 В меню", callback_data="home")],
        ]
    )

    if not info["online"]:
        await state.clear()
        await show_ui(
            message.bot,
            message.chat.id,
            f"❌ Сервер <code>{ip}:{port}</code> не отвечает.\nПроверь, что он включён и IP:PORT указаны верно.",
            back_kb,
        )
        return

    added = await db.add_or_update_server(ip, port, message.from_user.id, info)
    await state.clear()

    if not added:
        await show_ui(
            message.bot,
            message.chat.id,
            f"ℹ️ Сервер <code>{ip}:{port}</code> уже есть в мониторинге.",
            back_kb,
        )
        return

    await show_ui(
        message.bot,
        message.chat.id,
        f"✅ <b>Сервер добавлен в мониторинг!</b>\n\n"
        f"Название: <b>{html.escape(info['name'])}</b>\n"
        f"Карта: <code>{html.escape(info['map'])}</code>\n"
        f"Онлайн: <b>{info['players']}/{info['max_players']}</b>\n"
        f"Адрес: <code>{ip}:{port}</code>\n\n"
        "🔔 <i>Уведомления о падении сервера включены (управлять ими можно в «Мои серверы»).</i>",
        back_kb,
    )


# ================== УСЛУГИ ==================
@router.callback_query(F.data == "services")
async def cb_services(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    text, kb = services_content()
    await show_ui(callback.bot, callback.message.chat.id, text, kb)
    await callback.answer()


@router.callback_query(F.data == "pick_color")
async def cb_pick_color(callback: CallbackQuery):
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    buttons = [
        [InlineKeyboardButton(text=f"{emoji} {label}", callback_data=f"order:COLOR:{key}")]
        for key, (emoji, label) in COLOR_OPTIONS.items()
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="services")])
    await show_ui(
        callback.bot,
        callback.message.chat.id,
        "🎨 <b>Выбери цвет выделения для карточки сервера:</b>",
        InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("order:"))
async def cb_start_order(callback: CallbackQuery, state: FSMContext):
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    parts = callback.data.split(":")
    service = parts[1]
    color_emoji = ""
    service_label = service

    if service == "COLOR" and len(parts) == 3 and parts[2] in COLOR_OPTIONS:
        color_emoji, color_name = COLOR_OPTIONS[parts[2]]
        service_label = f"Цвет ({color_emoji} {color_name})"

    await state.update_data(service=service, color_emoji=color_emoji, service_label=service_label)
    await state.set_state(OrderServiceState.waiting_address)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="services")]]
    )
    await show_ui(
        callback.bot,
        callback.message.chat.id,
        f"🚀 Выбрана услуга: <b>{service_label}</b>\n\n"
        "Отправь в чат <code>IP:PORT</code> сервера, который уже добавлен в мониторинг:",
        kb,
    )
    await callback.answer()


@router.message(OrderServiceState.waiting_address)
async def process_order(message: Message, state: FSMContext):
    raw_text = message.text or ""
    await safe_delete_msg(message)

    parsed = parse_address(raw_text)
    if not parsed:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="services")]]
        )
        await show_ui(
            message.bot,
            message.chat.id,
            "❌ <b>Неверный формат.</b> Укажи <code>IP:PORT</code> сервера.",
            kb,
        )
        return

    ip, port = parsed
    srv = await db.get_server_by_addr(ip, port)
    back_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🏠 В меню", callback_data="home")]]
    )

    if not srv:
        await state.clear()
        await show_ui(
            message.bot,
            message.chat.id,
            f"❌ Сервер <code>{ip}:{port}</code> не найден. Сначала добавь его в мониторинг.",
            back_kb,
        )
        return

    data = await state.get_data()
    service = data.get("service", "BOOST")
    service_label = data.get("service_label", service)
    color_emoji = data.get("color_emoji") or "🔴"
    await state.clear()

    await show_ui(
        message.bot,
        message.chat.id,
        f"✅ Заявка на <b>{service_label}</b> для <code>{ip}:{port}</code> отправлена!\n"
        f"Для оплаты и активации напиши администратору: {ADMIN_USERNAME}",
        back_kb,
    )

    user = message.from_user
    username = f"@{user.username}" if user.username else f"ID {user.id}"
    quick_cmd = {
        "TOP": f"/addtop {ip}:{port} 30",
        "VIP": f"/addvip {ip}:{port} 30",
        "BOOST": f"/addboost {ip}:{port} 3",
        "COLOR": f"/addcolor {ip}:{port} {color_emoji} 30",
    }.get(service, f"/addboost {ip}:{port} 3")

    await message.bot.send_message(
        ADMIN_ID,
        f"🔔 <b>Новая заявка на услугу!</b>\n"
        f"От: {username}\n"
        f"Услуга: <b>{service_label}</b>\n"
        f"Сервер: <code>{ip}:{port}</code>\n\n"
        f"Команда для выдачи:\n<code>{quick_cmd}</code>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🗑 Скрыть", callback_data="close_msg")]]
        ),
    )


# ================== АДМИН-ПАНЕЛЬ И БЭКАПЫ ==================
async def admin_panel_content():
    total, online_cnt, players_cnt = await db.get_monitoring_stats()
    text = (
        f"👑 <b>Админ-панель</b>\n"
        f"<i>Серверов: {total} (онлайн: {online_cnt}) | Игроков: {players_cnt}</i>\n\n"
        "• <code>/addtop IP:PORT ДНИ</code> — выдать TOP\n"
        "• <code>/addvip IP:PORT ДНИ</code> — выдать VIP\n"
        "• <code>/addboost IP:PORT КРУГИ</code> — закинуть в Boost\n"
        "• <code>/addcolor IP:PORT 🔴 ДНИ</code> — цветная карточка (🔴🟡🟢🔵🟣)\n"
        "• <code>/delserver IP:PORT</code> — удалить сервер\n"
        "• <code>/refresh</code> — обновить все серверы\n\n"
        "💾 <i>Перед обновлением кода нажми «Скачать бэкап БД». После перезапуска просто отправь этот .json файл боту — база восстановится сама.</i>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить серверы", callback_data="admin_refresh"),
                InlineKeyboardButton(text="💾 Скачать бэкап БД", callback_data="admin_backup"),
            ],
            [InlineKeyboardButton(text="⬅️ В меню", callback_data="home")],
        ]
    )
    return text, kb


@router.callback_query(F.data == "admin_panel")
async def cb_admin_panel(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return
    USER_UI_MSG[callback.message.chat.id] = callback.message.message_id
    text, kb = await admin_panel_content()
    await show_ui(callback.bot, callback.message.chat.id, text, kb)
    await callback.answer()


@router.callback_query(F.data == "admin_refresh")
async def cb_admin_refresh(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.answer("Обновляю серверы...")
    await refresh_all_servers(callback.bot)
    text, kb = await admin_panel_content()
    await show_ui(callback.bot, callback.message.chat.id, text + "\n\n✅ <i>Статистика обновлена!</i>", kb)


@router.callback_query(F.data == "admin_backup")
async def cb_admin_backup(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    data = await db.export_backup_data()
    raw_bytes = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    doc = BufferedInputFile(raw_bytes, filename="monitoring_backup.json")
    await callback.bot.send_document(
        chat_id=callback.message.chat.id,
        document=doc,
        caption=(
            f"💾 <b>Бэкап базы данных</b> (серверов: {len(data['servers'])})\n"
            "Чтобы восстановить после обновления кода — просто перешли этот файл мне в чат."
        ),
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🗑 Скрыть", callback_data="close_msg")]]
        ),
    )
    await callback.answer("Бэкап отправлен!")


@router.message(F.document)
async def handle_backup_restore(message: Message):
    if message.from_user.id != ADMIN_ID:
        return await safe_delete_msg(message)

    doc = message.document
    if not doc or not (doc.file_name or "").lower().endswith(".json"):
        return await safe_delete_msg(message)

    buf = io.BytesIO()
    await message.bot.download(doc, destination=buf)
    await safe_delete_msg(message)

    try:
        data = json.loads(buf.getvalue().decode("utf-8"))
        restored = await db.import_backup_data(data)
        await admin_reply(
            message,
            f"✅ <b>База данных успешно восстановлена!</b>\nЗагружено серверов: <b>{restored}</b>",
        )
    except Exception as e:
        logging.error(f"Ошибка восстановления бэкапа: {e}")
        await admin_reply(message, "❌ Не удалось прочитать файл бэкапа. Проверь, что это верный `.json`.")


async def admin_reply(message: Message, result_text: str):
    await safe_delete_msg(message)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎮 Мониторинг", callback_data="mon:0:0")],
            [InlineKeyboardButton(text="👑 Админ-панель", callback_data="admin_panel")],
        ]
    )
    await show_ui(message.bot, message.chat.id, result_text, kb)


@router.message(Command("addtop"))
async def cmd_addtop(message: Message):
    if message.from_user.id != ADMIN_ID:
        return await safe_delete_msg(message)
    parts = (message.text or "").split()
    if len(parts) != 3 or not parse_address(parts[1]) or not parts[2].isdigit():
        return await admin_reply(message, "Формат: <code>/addtop 46.174.54.125:27015 30</code>")
    ip, port = parse_address(parts[1])
    ok = await db.set_top(ip, port, int(parts[2]))
    await admin_reply(message, f"✅ TOP выдан для <code>{ip}:{port}</code>!" if ok else "❌ Сервер не найден в базе.")


@router.message(Command("addvip"))
async def cmd_addvip(message: Message):
    if message.from_user.id != ADMIN_ID:
        return await safe_delete_msg(message)
    parts = (message.text or "").split()
    if len(parts) != 3 or not parse_address(parts[1]) or not parts[2].isdigit():
        return await admin_reply(message, "Формат: <code>/addvip 46.174.54.125:27015 30</code>")
    ip, port = parse_address(parts[1])
    ok = await db.set_vip(ip, port, int(parts[2]))
    await admin_reply(message, f"✅ VIP выдан для <code>{ip}:{port}</code>!" if ok else "❌ Сервер не найден в базе.")


@router.message(Command("addboost"))
async def cmd_addboost(message: Message):
    if message.from_user.id != ADMIN_ID:
        return await safe_delete_msg(message)
    parts = (message.text or "").split()
    if len(parts) != 3 or not parse_address(parts[1]) or not parts[2].isdigit():
        return await admin_reply(message, "Формат: <code>/addboost 46.174.54.125:27015 3</code>")
    ip, port = parse_address(parts[1])
    ok = await db.add_boost(ip, port, int(parts[2]))
    await admin_reply(message, f"🚀 Boost активирован для <code>{ip}:{port}</code>!" if ok else "❌ Сервер не найден в базе.")


@router.message(Command("addcolor"))
async def cmd_addcolor(message: Message):
    if message.from_user.id != ADMIN_ID:
        return await safe_delete_msg(message)
    parts = (message.text or "").split()
    if len(parts) != 4 or not parse_address(parts[1]) or not parts[3].isdigit():
        return await admin_reply(message, "Формат: <code>/addcolor 46.174.54.125:27015 🔴 30</code>")
    ip, port = parse_address(parts[1])
    ok = await db.set_color(ip, port, parts[2], int(parts[3]))
    await admin_reply(message, f"🎨 Цветная карточка включена для <code>{ip}:{port}</code>!" if ok else "❌ Сервер не найден в базе.")


@router.message(Command("delserver"))
async def cmd_delserver(message: Message):
    if message.from_user.id != ADMIN_ID:
        return await safe_delete_msg(message)
    parts = (message.text or "").split()
    if len(parts) != 2 or not parse_address(parts[1]):
        return await admin_reply(message, "Формат: <code>/delserver 46.174.54.125:27015</code>")
    ip, port = parse_address(parts[1])
    ok = await db.delete_server(ip, port)
    await admin_reply(message, f"🗑 Сервер <code>{ip}:{port}</code> удалён." if ok else "❌ Сервер не найден.")


@router.message(Command("refresh"))
async def cmd_refresh(message: Message):
    if message.from_user.id != ADMIN_ID:
        return await safe_delete_msg(message)
    await safe_delete_msg(message)
    await show_ui(message.bot, message.chat.id, "⏳ Обновляю статистику всех серверов...")
    await refresh_all_servers(message.bot)
    text, kb = await admin_panel_content()
    await show_ui(message.bot, message.chat.id, text + "\n\n✅ <i>Статистика обновлена!</i>", kb)


@router.message()
async def cleanup_stray_messages(message: Message):
    await safe_delete_msg(message)


# ================== ФОНОВОЕ ОБНОВЛЕНИЕ И УВЕДОМЛЕНИЯ ==================
async def send_status_alert(bot: Bot, srv, alert_type: str):
    owner_id = srv["owner_id"]
    if not owner_id:
        return

    name = html.escape(srv["name"])
    addr = f"{srv['ip']}:{srv['port']}"
    if alert_type == "down":
        text = (
            f"⚠️ <b>Внимание! Сервер не отвечает</b>\n\n"
            f"🖥 <b>{name}</b>\n"
            f"📋 IP: <code>{addr}</code>\n\n"
            "<i>Сервер не ответил на 2 проверки подряд. Проверь панель хостинга.</i>"
        )
    else:
        text = (
            f"✅ <b>Сервер снова онлайн!</b>\n\n"
            f"🖥 <b>{name}</b>\n"
            f"📋 IP: <code>{addr}</code>"
        )

    try:
        await bot.send_message(
            chat_id=owner_id,
            text=text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="🗑 Скрыть", callback_data="close_msg")]]
            ),
        )
    except Exception as e:
        logging.warning(f"Не удалось отправить уведомление владельцу {owner_id}: {e}")


async def refresh_all_servers(bot: Bot):
    servers = await db.get_all_servers_raw()
    for srv in servers:
        info = await query_cs_server(srv["ip"], srv["port"])
        alert = await db.update_server_stats_with_alert(srv["id"], info)
        if alert:
            await send_status_alert(bot, srv, alert)
        await asyncio.sleep(0.2)


async def background_updater(bot: Bot):
    while True:
        try:
            await refresh_all_servers(bot)
        except Exception as e:
            logging.error(f"Ошибка фонового опроса: {e}")
        await asyncio.sleep(UPDATE_INTERVAL)


async def main():
    global BOT_USERNAME
    await db.init_db()
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    me = await bot.get_me()
    BOT_USERNAME = me.username or ""

    dp = Dispatcher()
    dp.include_router(router)

    updater_task = asyncio.create_task(background_updater(bot))
    try:
        await dp.start_polling(bot)
    finally:
        updater_task.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())