import asyncio
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, FileResponse, PlainTextResponse
from aiogram import Bot, Dispatcher, types
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

from engine import LongNardyGame, get_legal_moves

# === НАСТРОЙКИ (берутся из переменных окружения, в коде секретов нет) ===
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
MY_TELEGRAM_ID = int(os.environ.get("MY_TELEGRAM_ID", "0"))
# На Render RENDER_EXTERNAL_URL выставляется автоматически (https://имя.onrender.com)
WEBAPP_URL = (os.environ.get("WEBAPP_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")).rstrip("/")
PORT = int(os.environ.get("PORT", "8000"))

if not BOT_TOKEN:
    raise SystemExit("Не задана переменная окружения BOT_TOKEN")
if not MY_TELEGRAM_ID:
    raise SystemExit("Не задана переменная окружения MY_TELEGRAM_ID")
if not WEBAPP_URL:
    raise SystemExit("Не задана переменная окружения WEBAPP_URL")

BASE_DIR = Path(__file__).resolve().parent

logger = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
app = FastAPI()


class GameRoom:
    def __init__(self, room_id: str, owner_id: int):
        self.room_id = room_id
        self.owner_id = owner_id  # Вы (всегда Белые = 1)
        self.guest_id: int | None = None  # Соперник (Чёрные = -1)
        self.game = LongNardyGame()
        self.sockets: Dict[int, WebSocket] = {}  # tg_user_id -> WebSocket
        self.turn_start_board = []

    def get_role(self, user_id: int) -> int:
        if user_id == self.owner_id:
            return 1
        if self.guest_id is None and user_id != self.owner_id:
            self.guest_id = user_id
        if user_id == self.guest_id:
            return -1
        return 0  # Наблюдатель

    async def broadcast(self):
        state = {
            "type": "state",
            "board": self.game.board,
            "current_player": self.game.current_player,
            "dice": self.game.dice,
            "valid_steps": self.game.get_valid_next_steps(),
            "can_end_turn": self.game.is_turn_complete() and self.game.dice != (0, 0),
            "winner": self.game.winner,
            "win_type": self.game.win_type,
            "guest_joined": self.guest_id is not None
        }
        msg = json.dumps(state)
        for ws in list(self.sockets.values()):
            try:
                await ws.send_text(msg)
            except Exception:
                pass


rooms: Dict[str, GameRoom] = {}


# === TELEGRAM БОТ ===

RULES_TEXT = (
    "📖 <b>Правила и управление</b>\n\n"
    "<b>Цель игры</b> — первым вывести все 15 шашек за доску.\n\n"
    "<b>Как ходить</b>\n"
    "1. Нажмите «🎲 Бросок» — выпадут два числа (заря).\n"
    "2. Шашки, которыми можно ходить, подсвечены жёлтым. Нажмите на шашку, "
    "затем на зелёный пункт назначения.\n"
    "3. Одно число заря — один шаг. Если числа совпали, шашка ходит четыре раза.\n"
    "4. Когда заряд использован, нажмите «✅ Готово» — ход перейдёт сопернику.\n"
    "5. «↩️ Отмена» возвращает доску к началу вашего хода.\n\n"
    "<b>Важно</b>\n"
    "• Если шаг возможен, его нужно сделать: ход нельзя пропустить.\n"
    "• Нельзя строить забор из шести шашек подряд.\n"
    "• Выбрасывать шашки можно, когда все ваши шашки пришли в дом.\n\n"
    "<b>Счёт</b>: оин — 1 очко, марс — 2 очка, кокс — 3 очка."
)

MENU_TEXT = (
    "🎲 <b>Длинные нарды</b>\n\n"
    "Создайте игру и отправьте другу приглашение — он сядет за доску чёрными шашками, "
    "вы играете белыми.\n\n"
    "Как ходить и что делают кнопки — в разделе «📖 Правила игры»."
)

GUEST_MENU_TEXT = (
    "🎲 <b>Длинные нарды</b>\n\n"
    "Создавать партии может только владелец бота.\n"
    "Попросите у него ссылку-приглашение — по ней вы сядете за доску."
)

_bot_username: Optional[str] = None


def player_room(user_id: int) -> Optional[GameRoom]:
    """Последняя комната, где пользователь играет (владелец или гость)."""
    for room in reversed(list(rooms.values())):
        if user_id in (room.owner_id, room.guest_id):
            return room
    return None


def board_button(text: str, room_id: str) -> InlineKeyboardButton:
    """Кнопка, открывающая доску Mini App для конкретной комнаты."""
    return InlineKeyboardButton(
        text=text,
        web_app=WebAppInfo(url=f"{WEBAPP_URL}/?room={room_id}"),
    )


def main_menu(user_id: int) -> InlineKeyboardMarkup:
    rows = []
    if user_id == MY_TELEGRAM_ID:
        rows.append([InlineKeyboardButton(text="🎲 Новая игра", callback_data="create_game")])
    room = player_room(user_id)
    if room is not None:
        rows.append([board_button("▶️ Продолжить партию", room.room_id)])
    rows.append([InlineKeyboardButton(text="📖 Правила игры", callback_data="rules")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def rules_menu(user_id: int) -> InlineKeyboardMarkup:
    rows = []
    if user_id == MY_TELEGRAM_ID:
        rows.append([InlineKeyboardButton(text="🎲 Новая игра", callback_data="create_game")])
    rows.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def create_room(owner_id: int) -> GameRoom:
    room_id = uuid.uuid4().hex[:8]
    room = GameRoom(room_id=room_id, owner_id=owner_id)
    rooms[room_id] = room
    return room


async def invite_link(room_id: str) -> str:
    global _bot_username
    if _bot_username is None:
        _bot_username = (await bot.get_me()).username or ""
    return f"https://t.me/{_bot_username}?start=room_{room_id}"


def lobby_view(room_id: str, link: str) -> Tuple[str, InlineKeyboardMarkup]:
    """Текст и кнопки для создателя игры: приглашение + вход за белых."""
    share_url = (
        f"https://t.me/share/url?url={quote(link)}"
        f"&text={quote('Приглашаю сыграть в длинные нарды!')}"
    )
    text = (
        "✅ <b>Игра создана</b>\n\n"
        "1. Отправьте другу приглашение — кнопкой ниже или скопировав ссылку:\n"
        f"<code>{link}</code>\n\n"
        "2. Когда соперник подключится, нажмите «🎮 Открыть доску».\n\n"
        "⚪ Вы играете белыми и начинаете первым."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [board_button("🎮 Открыть доску (белые)", room_id)],
        [InlineKeyboardButton(text="📩 Пригласить друга", url=share_url)],
        [
            InlineKeyboardButton(text="📖 Правила игры", callback_data="rules"),
            InlineKeyboardButton(text="🔄 Новая игра", callback_data="create_game"),
        ],
    ])
    return text, kb


def invite_view(room_id: str) -> Tuple[str, InlineKeyboardMarkup]:
    """Текст и кнопки для приглашённого игрока."""
    text = (
        "⚫ <b>Вас пригласили в длинные нарды</b>\n\n"
        "Вы играете чёрными шашками, соперник — белыми.\n"
        "Нажмите «Сесть за доску»: доска откроется прямо в Telegram.\n\n"
        "📱 Держите телефон горизонтально — так доска больше и удобнее."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [board_button("⚫ Сесть за доску (чёрные)", room_id)],
        [InlineKeyboardButton(text="📖 Правила игры", callback_data="rules")],
    ])
    return text, kb


async def edit_or_send(
    message: Optional[types.Message],
    text: str,
    markup: InlineKeyboardMarkup,
) -> None:
    """Обновляет сообщение с кнопками, а если Telegram не разрешает — шлёт новое."""
    if message is None:
        logger.warning("Кнопка нажата, но сообщение недоступно для правки")
        return
    if not isinstance(message, types.Message):
        # Сообщение недоступно для правки (очень старое) — отправляем новое в тот же чат
        await bot.send_message(message.chat.id, text, parse_mode="HTML", reply_markup=markup)
        return
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in exc.message:
            return
        await message.answer(text, parse_mode="HTML", reply_markup=markup)


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    if message.chat.type != "private":
        return await message.answer(
            "Откройте личный чат с ботом: доска и кнопки работают там."
        )

    # Проверяем, перешёл ли друг по приглашению: /start room_xxxx
    parts = (message.text or "").split()
    room_id = ""
    if len(parts) > 1 and parts[1].startswith("room_"):
        room_id = parts[1][len("room_"):]

    if room_id:
        room = rooms.get(room_id)
        if room is None:
            return await message.answer(
                "⌛️ <b>Приглашение больше не действует</b>\n\n"
                "Комнаты не сохраняются после перезапуска бота. "
                "Попросите владельца создать новую игру.",
                parse_mode="HTML",
                reply_markup=main_menu(message.from_user.id),
            )

        if message.from_user.id == room.owner_id:
            text, kb = lobby_view(room.room_id, await invite_link(room.room_id))
            return await message.answer(text, parse_mode="HTML", reply_markup=kb)

        if room.guest_id is None or room.guest_id == message.from_user.id:
            text, kb = invite_view(room.room_id)
            return await message.answer(text, parse_mode="HTML", reply_markup=kb)

        return await message.answer(
            "👀 <b>Партия уже идёт</b>\n\n"
            "Оба места за доской заняты. Можно подключиться и посмотреть.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                board_button("👀 Смотреть партию", room.room_id)
            ]]),
        )

    text = MENU_TEXT if message.from_user.id == MY_TELEGRAM_ID else GUEST_MENU_TEXT
    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=main_menu(message.from_user.id),
    )


@dp.callback_query(lambda c: c.data == "create_game")
async def cb_create_game(callback: types.CallbackQuery):
    if callback.from_user.id != MY_TELEGRAM_ID:
        return await callback.answer(
            "Создавать игры может только владелец бота", show_alert=True
        )
    if callback.message is not None and callback.message.chat.type != "private":
        return await callback.answer("Создавайте игры в личном чате с ботом", show_alert=True)

    room = create_room(MY_TELEGRAM_ID)
    await callback.answer("Игра создана ✅")
    text, kb = lobby_view(room.room_id, await invite_link(room.room_id))
    await edit_or_send(callback.message, text, kb)


@dp.callback_query(lambda c: c.data == "rules")
async def cb_rules(callback: types.CallbackQuery):
    await callback.answer()
    await edit_or_send(callback.message, RULES_TEXT, rules_menu(callback.from_user.id))


@dp.callback_query(lambda c: c.data == "menu")
async def cb_menu(callback: types.CallbackQuery):
    if callback.message is not None and callback.message.chat.type != "private":
        return await callback.answer("Откройте личный чат с ботом", show_alert=True)
    await callback.answer()
    user_id = callback.from_user.id
    text = MENU_TEXT if user_id == MY_TELEGRAM_ID else GUEST_MENU_TEXT
    await edit_or_send(callback.message, text, main_menu(user_id))


@dp.message(Command("help", "rules"))
async def cmd_help(message: types.Message):
    if message.chat.type != "private":
        return await message.answer(RULES_TEXT, parse_mode="HTML")
    await message.answer(
        RULES_TEXT,
        parse_mode="HTML",
        reply_markup=rules_menu(message.from_user.id),
    )


# === ВЕБ-СЕРВЕР И WEBSOCKETS ===

@app.get("/")
async def get_webapp():
    return HTMLResponse((BASE_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/health")
async def health():
    # для пингов (например, UptimeRobot), чтобы бесплатный Render не засыпал
    return PlainTextResponse("ok")


@app.get("/board.jpg")
async def get_board_image():
    path = BASE_DIR / "board.jpg"
    if not path.exists():
        return PlainTextResponse("board.jpg не найден", status_code=404)
    return FileResponse(path)


async def notify_guest_joined(room: GameRoom) -> None:
    """Сообщает владельцу, что соперник занял место за доской."""
    try:
        await bot.send_message(
            room.owner_id,
            "⚫ <b>Соперник подключился!</b>\n\n"
            "Можно открывать доску и бросать кубики — вы играете белыми.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [board_button("🎮 Открыть доску (белые)", room.room_id)]
            ]),
        )
    except TelegramAPIError:
        # Например, владелец заблокировал бота: партия не должна из-за этого падать
        logger.warning("Не удалось уведомить владельца комнаты %s", room.room_id)


@app.websocket("/ws/{room_id}/{user_id}")
async def ws_endpoint(websocket: WebSocket, room_id: str, user_id: int):
    await websocket.accept()
    room = rooms.get(room_id)
    if not room:
        await websocket.send_text(json.dumps({"type": "error", "msg": "Комната не найдена"}))
        return await websocket.close()

    guest_was_empty = room.guest_id is None
    role = room.get_role(user_id)
    room.sockets[user_id] = websocket

    await websocket.send_text(json.dumps({"type": "role", "role": role}))
    await room.broadcast()

    # Первый гость за доской — сообщаем владельцу, что можно начинать
    if guest_was_empty and room.guest_id is not None:
        await notify_guest_joined(room)

    try:
        while True:
            try:
                data = json.loads(await websocket.receive_text())
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            action = data.get("action")

            if role != room.game.current_player or room.game.winner is not None:
                continue

            if action == "roll" and room.game.dice == (0, 0):
                room.game.roll_dice()
                room.turn_start_board = list(room.game.board)
                await room.broadcast()

            elif action == "step":
                try:
                    src_pos, dst_pos = int(data["src"]), int(data["dst"])
                except (KeyError, TypeError, ValueError):
                    continue
                if room.game.make_step(src_pos, dst_pos):
                    await room.broadcast()

            elif action == "undo" and room.game.current_turn_steps:
                room.game.board = list(room.turn_start_board)
                saved_dice = room.game.dice
                is_first = room.game.turn_number <= 2
                room.game.current_turn_steps = []
                moves = get_legal_moves(room.game._to_relative_board(), saved_dice, is_first)
                room.game.available_sequences = [
                    [(room.game._rel_to_global_pos(s), room.game._rel_to_global_pos(d)) for s, d in p]
                    for p, _ in moves
                ]
                await room.broadcast()

            elif action == "end_turn" and room.game.is_turn_complete():
                room.game.end_turn()
                await room.broadcast()

    except WebSocketDisconnect:
        pass
    finally:
        # не удаляем сокет, если игрок уже переподключился новым соединением
        if room.sockets.get(user_id) is websocket:
            room.sockets.pop(user_id, None)


async def main():
    config = uvicorn.Config(app, host="0.0.0.0", port=PORT, log_level="warning")
    server = uvicorn.Server(config)

    server_task = asyncio.create_task(server.serve())
    poll_task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))

    # Если упало что-то одно (например, неверный токен), останавливаем и второе
    done, pending = await asyncio.wait({server_task, poll_task}, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    for task in done:
        task.result()


if __name__ == "__main__":
    asyncio.run(main())
