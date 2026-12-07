from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import smtplib
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from html import escape
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
    Message
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select, delete, or_, and_, func
from sqlalchemy.exc import IntegrityError

from config import settings
from assistant_features import router as assistant_router
from db import (
    SessionLocal, User, Service, ServiceType, TelegramServiceSubscription,
    TelegramBinding, TelegramLinkCode, TelegramReminderDelivery,
    init_bot_tables, get_linked_user, PersonalReminder, ReminderCategory,
    ReminderSubscription, UserGroup, UserGroupMembership,
    ChatConversation, ChatMember, ChatMessage, ChatAttachment, TelegramChatNotificationPreference,
    TelegramChatNotificationDelivery, TelegramChatNotificationCursor
)

logging.basicConfig(
    level=getattr(logging, "INFO", logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("freedom-fdm-bot")
router = Router()
LAST_REMINDER_RUN = None
LAST_REMINDER_STATS = {"matched": 0, "sent": 0, "failed": 0}

class LinkFlow(StatesGroup):
    waiting_email = State()
    waiting_code = State()

BOT_HELP_TEXT = (
    "ℹ️ <b>Freedom FDM — Telegram-помощник</b>\n\n"
    "Я помогаю сотрудникам работать с корпоративным порталом Фридом: "
    "показываю обслуживание и сроки, открываю задачи, отправляю персональные сводки "
    "и помогаю разобраться, почему не пришло уведомление. Я не заменяю сайт: "
    "изменения карточек и административные операции выполняются в Freedom FDM.\n\n"
    "<b>Что доступно:</b>\n"
    "• Реестр сервисов: все, просроченные, ближайшие и завершённые.\n"
    "• Карточки обслуживания с переходом на сайт.\n"
    "• Мои задачи, групповые и общие задачи; просмотр и отметка выполнения.\n"
    "• Личная сводка по просроченным и предстоящим срокам.\n"
    "• Поиск организаций и сервисов.\n"
    "• Настройка подписок на типы услуг и уведомлений чатов Messenger.\n"
    "• Диагностика причин отсутствия уведомлений и просмотр профиля.\n\n"
    "<b>Подключение:</b> отправьте /start, укажите email учётной записи FDM "
    "и подтвердите одноразовый код, который придёт на почту.\n\n"
    "<b>Команды:</b> /menu — меню, /search — поиск, /tasks — задачи, "
    "/digest — сводка, /why — диагностика уведомления, /chats — настройки уведомлений чатов, "
    "/unlink — отвязать Telegram.\n\n"
    "Открыть портал: " + settings.app_base_url.rstrip("/") + "\n"
    "Подробная помощь: /help"
)

def code_digest(telegram_id: int, code: str) -> str:
    return hashlib.sha256(f"{telegram_id}:{code}".encode("utf-8")).hexdigest()

def send_email(to: str, subject: str, body: str) -> None:
    if not settings.smtp_host or not settings.smtp_from:
        raise RuntimeError("SMTP не настроен в окружении Telegram-бота")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((settings.smtp_from_name, settings.smtp_from))
    msg["To"] = to
    msg.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
        if settings.smtp_use_tls:
            server.starttls()
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(msg)

def main_menu(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="📋 Все сервисы", callback_data="services:0"),
         InlineKeyboardButton(text="⚠️ Просроченные", callback_data="services:overdue")],
        [InlineKeyboardButton(text="📅 Ближайшие сроки", callback_data="services:upcoming"),
         InlineKeyboardButton(text="✅ Завершённые", callback_data="services:completed")],
        [InlineKeyboardButton(text="📝 Мои задачи", callback_data="tasks:mine"),
         InlineKeyboardButton(text="👥 Задачи групп", callback_data="tasks:group")],
        [InlineKeyboardButton(text="🌐 Общие задачи", callback_data="tasks:all")],
        [InlineKeyboardButton(text="✅ Завершённые задачи", callback_data="tasks:completed")],
        [InlineKeyboardButton(text="📊 Моя сводка", callback_data="digest"), InlineKeyboardButton(text="❓ Почему нет уведомления?", callback_data="why")],
        [InlineKeyboardButton(text="🔔 Мои подписки", callback_data="subscriptions")],
        [InlineKeyboardButton(text="💬 Уведомления чатов", callback_data="chatnotify:list")],
        [InlineKeyboardButton(text="👤 Мой профиль", callback_data="profile")],
        [InlineKeyboardButton(text="ℹ️ Справка", callback_data="help")],
        [InlineKeyboardButton(text="🌐 Открыть Freedom FDM", url=settings.app_base_url.rstrip("/"))],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton(text="🩺 Состояние рассылок", callback_data="botstatus")])
        rows.append([InlineKeyboardButton(text="🛠 Управление в FDM", url=f"{settings.app_base_url.rstrip(chr(47))}/admin/users")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def get_user(telegram_id: int) -> User | None:
    with SessionLocal() as db:
        return get_linked_user(db, telegram_id)

def is_admin(user: User) -> bool:
    # Основная роль берётся из users.is_admin на сайте.
    # ADMIN_EMAILS оставляет резервный доступ постоянным администраторам.
    email = user.email.strip().lower()
    return bool(user.is_admin or email in settings.configured_admin_emails)

def service_query(db, mode: str):
    today = datetime.now(ZoneInfo(settings.app_timezone)).date()
    stmt = select(Service, ServiceType).join(ServiceType, Service.service_type_id == ServiceType.id)
    if mode == "overdue":
        stmt = stmt.where(Service.is_active.is_(True), Service.is_completed.is_(False),
                          Service.next_service_date < today)
    elif mode == "upcoming":
        stmt = stmt.where(Service.is_active.is_(True), Service.is_completed.is_(False),
                          Service.next_service_date >= today,
                          Service.next_service_date <= today + timedelta(days=45))
    elif mode == "completed":
        stmt = stmt.where(Service.is_completed.is_(True))
    else:
        stmt = stmt.where(Service.is_active.is_(True))
    return stmt.order_by(Service.next_service_date, Service.organization)

def service_text(service: Service, kind: ServiceType) -> str:
    today = datetime.now(ZoneInfo(settings.app_timezone)).date()
    days = (service.next_service_date - today).days
    if service.is_completed:
        status = f"✅ Выполнено {service.completion_date:%d.%m.%Y}" if service.completion_date else "✅ Выполнено"
    elif days < 0:
        status = f"🔴 Просрочено на {-days} дн."
    elif days == 0:
        status = "🟠 Срок сегодня"
    else:
        status = f"🟢 Осталось {days} дн."
    return (
        f"<b>{escape(service.organization)}</b>\n"
        f"Тип: {escape(kind.name)}\n"
        f"Следующее обслуживание: <b>{service.next_service_date:%d.%m.%Y}</b>\n"
        f"{status}\n"
        f"Ответственный: {escape(service.contact_name or '—')}\n"
        f"Расположение: {escape(service.location or '—')}\n"
        f"Отдел: {escape(service.department or '—')}\n"
        f"Комментарий: {escape(service.notes or '—')}\n"
        f"ID: <code>{service.id}</code>"
    )

async def show_services(target: Message | CallbackQuery, mode: str, page: int = 0):
    with SessionLocal() as db:
        rows = db.execute(service_query(db, mode)).all()
        total = len(rows)
        page_size = 8
        selected = rows[page * page_size:(page + 1) * page_size]
        if not selected:
            text = "Сервисов по этому фильтру не найдено."
            markup = main_menu()
        else:
            title = {"overdue": "⚠️ <b>Просроченные сервисы</b>",
                     "upcoming": "📅 <b>Ближайшие сроки (45 дней)</b>",
                     "completed": "✅ <b>Завершённые сервисы</b>"}.get(mode, "📋 <b>Реестр сервисов</b>")
            lines = [title, f"Найдено: {total}", ""]
            buttons = []
            for service, kind in selected:
                days = (service.next_service_date - datetime.now(ZoneInfo(settings.app_timezone)).date()).days
                date_label = "просрочено" if days < 0 and not service.is_completed else service.next_service_date.strftime("%d.%m.%Y")
                lines.append(f"• <b>{escape(service.organization)}</b> — {escape(kind.name)} · {date_label}")
                buttons.append([InlineKeyboardButton(
                    text=f"Открыть: {service.organization[:45]}",
                    callback_data=f"service:{service.id}"
                )])
            nav = []
            if page > 0:
                nav.append(InlineKeyboardButton(text="← Назад", callback_data=f"services:{mode}:{page-1}"))
            if (page + 1) * page_size < total:
                nav.append(InlineKeyboardButton(text="Далее →", callback_data=f"services:{mode}:{page+1}"))
            if nav:
                buttons.append(nav)
            buttons.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")])
            text = "\n".join(lines)
            markup = InlineKeyboardMarkup(inline_keyboard=buttons)
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=markup)
        await target.answer()
    else:
        await target.answer(text, reply_markup=markup)

@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    user = get_user(message.from_user.id)
    if user:
        await message.answer(
            f"Здравствуйте, {escape(user.full_name or user.email)}!\n\n"
            "Я — Telegram-помощник Freedom FDM. Помогаю следить за обслуживанием, сроками и задачами, "
            "открывать карточки на сайте, получать сводки и настраивать уведомления.\n\n"
            "Используйте кнопки меню или /help, чтобы посмотреть все возможности.",
            reply_markup=main_menu(is_admin(user)),
        )
        return
    await state.set_state(LinkFlow.waiting_email)
    await message.answer(
        "Добро пожаловать в <b>Freedom FDM</b>!\n\n"
        "Я — Telegram-помощник корпоративного портала Фридом. После подключения аккаунта "
        "помогу отслеживать сроки обслуживания, открывать карточки, работать с задачами, "
        "получать сводки и управлять подписками на уведомления.\n\n"
        "Для подключения укажите email, который зарегистрирован на сайте. "
        "Я отправлю на него одноразовый код подтверждения. Подробности: /help"
    )

@router.message(Command("help"))
async def help_command(message: Message):
    user = get_user(message.from_user.id)
    if user:
        await message.answer(BOT_HELP_TEXT, reply_markup=main_menu(is_admin(user)))
    else:
        await message.answer(
            BOT_HELP_TEXT + "\n\nСначала подключите аккаунт: /start",
            reply_markup=main_menu(False),
        )


@router.callback_query(F.data == "help")
async def help_callback(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала подключите аккаунт: /start", show_alert=True)
        return
    await callback.message.edit_text(BOT_HELP_TEXT, reply_markup=main_menu(is_admin(user)))
    await callback.answer()


@router.message(Command("menu"))
async def menu_command(message: Message):
    user = get_user(message.from_user.id)
    if not user:
        await message.answer("Сначала подключите аккаунт: /start")
        return
    await message.answer("Главное меню Freedom FDM:", reply_markup=main_menu(is_admin(user)))

@router.message(Command("chats"))
async def chats_command(message: Message):
    user = get_user(message.from_user.id)
    if not user:
        await message.answer("Сначала подключите аккаунт: /start")
        return
    with SessionLocal() as db:
        memberships = db.scalars(select(ChatMember).where(ChatMember.user_id == user.id)).all()
        conversation_ids = [item.conversation_id for item in memberships]
        conversations = db.scalars(select(ChatConversation).where(
            ChatConversation.id.in_(conversation_ids)
        ).order_by(ChatConversation.kind, ChatConversation.title, ChatConversation.id)).all() if conversation_ids else []
        enabled_ids = set(db.scalars(select(TelegramChatNotificationPreference.conversation_id).where(
            TelegramChatNotificationPreference.user_id == user.id,
            TelegramChatNotificationPreference.is_enabled.is_(True)
        )).all())
    body = "💬 <b>Настройки уведомлений Messenger</b>\nВыберите диалоги для получения уведомлений в Telegram. По умолчанию всё выключено."
    if not conversations:
        body += "\n\nДоступных диалогов пока нет."
    await message.answer(body, reply_markup=chat_notifications_keyboard(db, conversations, user.id, enabled_ids))


@router.message(Command("unlink"))
async def unlink_command(message: Message, state: FSMContext):
    await state.clear()
    with SessionLocal() as db:
        binding = db.scalar(select(TelegramBinding).where(
            TelegramBinding.telegram_id == message.from_user.id))
        if not binding:
            await message.answer("Аккаунт Telegram не привязан.")
            return
        db.delete(binding)
        db.commit()
    await message.answer("Привязка Telegram удалена. Для повторного подключения используйте /start.")

@router.message(LinkFlow.waiting_email)
async def receive_email(message: Message, state: FSMContext):
    email = (message.text or "").strip().lower()
    if len(email) > 320 or email.count("@") != 1 or "." not in email.rsplit("@", 1)[-1]:
        await message.answer("Укажите корректный email.")
        return
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
        if not user:
            await message.answer("Активная учётная запись с таким email не найдена. Проверьте адрес или обратитесь к администратору.")
            return
        existing = db.scalar(select(TelegramBinding).where(TelegramBinding.user_id == user.id))
        if existing and existing.telegram_id != message.from_user.id:
            await message.answer("Эта учётная запись уже привязана к другому Telegram. Сначала удалите старую привязку через администратора.")
            return
        code = f"{secrets.randbelow(1_000_000):06d}"
        item = db.scalar(select(TelegramLinkCode).where(TelegramLinkCode.email == email))
        if item is not None and item.telegram_id == message.from_user.id and item.created_at > datetime.utcnow() - timedelta(seconds=60):
            await message.answer("Код уже отправлен. Повторный запрос будет доступен через минуту.")
            return
        if item is None:
            item = TelegramLinkCode(email=email, telegram_id=message.from_user.id,
                code_hash=code_digest(message.from_user.id, code),
                expires_at=datetime.utcnow() + timedelta(minutes=settings.link_code_ttl_minutes),
                attempts=0)
            db.add(item)
        else:
            item.created_at = datetime.utcnow()
            item.telegram_id = message.from_user.id
            item.code_hash = code_digest(message.from_user.id, code)
            item.expires_at = datetime.utcnow() + timedelta(minutes=settings.link_code_ttl_minutes)
            item.attempts = 0
        db.commit()
    try:
        await asyncio.to_thread(send_email, email, "Код привязки Telegram — Freedom FDM",
            f"Код подтверждения: {code}\n\nСрок действия: {settings.link_code_ttl_minutes} минут.\n"
            "Если вы не запрашивали привязку Telegram, просто проигнорируйте это письмо.")
    except Exception:
        log.exception("Failed to send Telegram link code to %s", email)
        await message.answer("Не удалось отправить письмо. Попробуйте позже или обратитесь к администратору.")
        return
    await state.update_data(email=email)
    await state.set_state(LinkFlow.waiting_code)
    await message.answer("Код отправлен на указанную почту. Введите 6 цифр. Код действует ограниченное время.")

@router.message(LinkFlow.waiting_code)
async def receive_code(message: Message, state: FSMContext):
    code = (message.text or "").strip()
    if not (len(code) == 6 and code.isdigit()):
        await message.answer("Введите шестизначный код из письма.")
        return
    data = await state.get_data()
    email = data.get("email")
    with SessionLocal() as db:
        item = db.scalar(select(TelegramLinkCode).where(
            TelegramLinkCode.email == email,
            TelegramLinkCode.telegram_id == message.from_user.id))
        if not item or item.expires_at < datetime.utcnow():
            if item:
                db.delete(item)
                db.commit()
            await state.clear()
            await message.answer("Код истёк. Начните привязку заново: /start")
            return
        if item.attempts >= settings.link_code_max_attempts:
            db.delete(item)
            db.commit()
            await state.clear()
            await message.answer("Превышено число попыток. Начните заново: /start")
            return
        if item.code_hash != code_digest(message.from_user.id, code):
            item.attempts += 1
            db.commit()
            await message.answer(f"Неверный код. Осталось попыток: {max(0, settings.link_code_max_attempts-item.attempts)}")
            return
        user = db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
        if not user:
            db.delete(item)
            db.commit()
            await state.clear()
            await message.answer("Учётная запись недоступна. Обратитесь к администратору.")
            return
        old = db.scalar(select(TelegramBinding).where(TelegramBinding.user_id == user.id))
        if old and old.telegram_id != message.from_user.id:
            db.delete(item)
            db.commit()
            await state.clear()
            await message.answer("Аккаунт уже привязан к другому Telegram. Обратитесь к администратору.")
            return
        binding = db.scalar(select(TelegramBinding).where(TelegramBinding.telegram_id == message.from_user.id))
        if binding and binding.user_id != user.id:
            db.delete(binding)
        if old is None:
            db.add(TelegramBinding(user_id=user.id, telegram_id=message.from_user.id,
                username=message.from_user.username or ""))
        else:
            old.username = message.from_user.username or ""
        db.delete(item)
        db.commit()
        admin = is_admin(user)
        display_name = user.full_name or user.email
    await state.clear()
    await message.answer(
        f"✅ Аккаунт <b>{escape(display_name)}</b> успешно привязан.\n"
        "Теперь доступны сервисы и настройки уведомлений.",
        reply_markup=main_menu(admin),
    )

@router.callback_query(F.data == "menu")
async def menu_callback(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала подключите аккаунт: /start", show_alert=True)
        return
    await callback.message.edit_text("Главное меню Freedom FDM:", reply_markup=main_menu(is_admin(user)))
    await callback.answer()

@router.callback_query(F.data.startswith("services:"))
async def services_callback(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) == 2:
        mode, page = parts[1], 0
    else:
        mode, page = parts[1], int(parts[2])
    if mode.isdigit():
        mode, page = "all", int(mode)
    await show_services(callback, mode, page)

@router.callback_query(F.data.startswith("service:"))
async def service_callback(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    service_id = int(callback.data.split(":", 1)[1])
    with SessionLocal() as db:
        row = db.execute(select(Service, ServiceType).join(
            ServiceType, Service.service_type_id == ServiceType.id
        ).where(Service.id == service_id)).first()
        if not row:
            await callback.answer("Сервис не найден.", show_alert=True)
            return
        text = service_text(*row)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К сервисам", callback_data="services:0")],
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")],
    ])
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


def visible_reminder_filter(user_id: int):
    return or_(
        PersonalReminder.author_id == user_id,
        PersonalReminder.assignee_id == user_id,
        PersonalReminder.visibility == "public",
        PersonalReminder.id.in_(
            select(ReminderSubscription.reminder_id).where(ReminderSubscription.user_id == user_id)
        ),
        and_(
            PersonalReminder.visibility == "group",
            PersonalReminder.group_id.in_(
                select(UserGroupMembership.group_id).where(UserGroupMembership.user_id == user_id)
            )
        ),
    )

def can_change_reminder_status(task: PersonalReminder, user_id: int, db) -> bool:
    if task.author_id == user_id or task.assignee_id == user_id or task.visibility == "public":
        return True
    if task.visibility == "group" and task.group_id is not None:
        return db.scalar(select(UserGroupMembership.id).where(
            UserGroupMembership.user_id == user_id,
            UserGroupMembership.group_id == task.group_id
        )) is not None
    return False

@router.callback_query(F.data.startswith("tasks:"))
async def tasks_callback(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    mode = callback.data.split(":", 1)[1]
    with SessionLocal() as db:
        stmt = select(PersonalReminder).where(visible_reminder_filter(user.id))
        if mode == "mine":
            stmt = stmt.where(or_(PersonalReminder.author_id == user.id, PersonalReminder.assignee_id == user.id))
            heading = "📝 <b>Мои задачи</b>"
        elif mode == "group":
            group_ids = select(UserGroupMembership.group_id).where(UserGroupMembership.user_id == user.id)
            stmt = stmt.where(PersonalReminder.visibility == "group", PersonalReminder.group_id.in_(group_ids))
            heading = "👥 <b>Задачи групп</b>"
        elif mode == "all":
            stmt = stmt.where(PersonalReminder.visibility == "public", PersonalReminder.status == "open")
            heading = "🌐 <b>Общие задачи</b>"
        elif mode == "completed":
            stmt = stmt.where(PersonalReminder.status == "completed")
            heading = "✅ <b>Завершённые задачи</b>"
        else:
            stmt = stmt.where(PersonalReminder.status == "open")
            heading = "📋 <b>Открытые задачи</b>"
        rows = db.scalars(stmt.order_by(PersonalReminder.due_at).limit(25)).all()
        if not rows:
            body = f"{heading}\\n\\nЗадач по этому фильтру нет."
            buttons = [[InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")]]
        else:
            lines = [heading, ""]
            buttons = []
            for task in rows:
                due = task.due_at.strftime("%d.%m.%Y %H:%M")
                status = "✅" if task.status == "completed" else "🟢"
                lines.append(f"{status} <b>{escape(task.title)}</b> · {due}")
                buttons.append([InlineKeyboardButton(text=f"{status} {task.title[:42]}", callback_data=f"task:{task.id}")])
            buttons.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")])
            body = "\\n".join(lines)
    await callback.message.edit_text(body, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()

async def render_task_detail(callback: CallbackQuery, task_id: int):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    with SessionLocal() as db:
        task = db.get(PersonalReminder, task_id)
        if not task:
            await callback.answer("Задача не найдена.", show_alert=True)
            return
        visible = db.scalar(select(PersonalReminder.id).where(
            PersonalReminder.id == task.id, visible_reminder_filter(user.id)
        )) is not None
        if not visible:
            await callback.answer("Нет доступа к этой задаче.", show_alert=True)
            return
        author = db.get(User, task.author_id)
        assignee = db.get(User, task.assignee_id) if task.assignee_id else None
        category = db.get(ReminderCategory, task.category_id) if task.category_id else None
        group = db.get(UserGroup, task.group_id) if task.group_id else None
        lines = [
            f"<b>{escape(task.title)}</b>", escape(task.description or ""),
            f"Срок: <b>{task.due_at:%d.%m.%Y %H:%M}</b>",
            f"Автор: {escape((author.full_name or author.email) if author else '—')}",
            f"Исполнитель: {escape(task.assignee_name or ((assignee.full_name or assignee.email) if assignee else 'не назначен'))}",
            f"Категория: {escape(category.name if category else 'Без категории')}",
            f"Доступ: {'Общее' if task.visibility == 'public' else ('Группа: ' + escape(group.name if group else '—') if task.visibility == 'group' else 'Личное')}",
            f"Статус: {'Выполнено' if task.status == 'completed' else 'Открыто'}",
        ]
        can_change = can_change_reminder_status(task, user.id, db)
        buttons = []
        if can_change and task.status != "completed":
            buttons.append([InlineKeyboardButton(text="✅ Выполнено", callback_data=f"taskdone:{task.id}")])
        if can_change and task.status == "completed":
            buttons.append([InlineKeyboardButton(text="↩️ Возобновить", callback_data=f"taskreopen:{task.id}")])
        buttons.append([InlineKeyboardButton(text="⬅️ К задачам", callback_data="tasks:mine")])
        body = "\\n".join(line for line in lines if line)
    await callback.message.edit_text(body, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

@router.callback_query(F.data.startswith("task:"))
async def task_detail_callback(callback: CallbackQuery):
    await render_task_detail(callback, int(callback.data.split(":", 1)[1]))
    await callback.answer()

async def change_task_status(callback: CallbackQuery, task_id: int, completed: bool):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    with SessionLocal() as db:
        task = db.get(PersonalReminder, task_id)
        if not task:
            await callback.answer("Задача не найдена.", show_alert=True)
            return
        visible = db.scalar(select(PersonalReminder.id).where(
            PersonalReminder.id == task.id, visible_reminder_filter(user.id)
        )) is not None
        if not visible or not can_change_reminder_status(task, user.id, db):
            await callback.answer("Недостаточно прав для изменения статуса.", show_alert=True)
            return
        task.status = "completed" if completed else "open"
        task.completed_at = datetime.utcnow() if completed else None
        task.updated_at = datetime.utcnow()
        db.commit()
    await callback.answer("Задача выполнена." if completed else "Задача возобновлена.")
    await render_task_detail(callback, task_id)

@router.callback_query(F.data.startswith("taskdone:"))
async def task_done_callback(callback: CallbackQuery):
    await change_task_status(callback, int(callback.data.split(":", 1)[1]), True)

@router.callback_query(F.data.startswith("taskreopen:"))
async def task_reopen_callback(callback: CallbackQuery):
    await change_task_status(callback, int(callback.data.split(":", 1)[1]), False)

@router.callback_query(F.data == "profile")
async def profile_callback(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    with SessionLocal() as db:
        binding = db.scalar(select(TelegramBinding).where(TelegramBinding.telegram_id == callback.from_user.id))
    role = "Администратор" if is_admin(user) else "Просмотр"
    await callback.message.edit_text(
        f"👤 <b>Профиль Freedom FDM</b>\n\n"
        f"ФИО: {escape(user.full_name or '—')}\n"
        f"Email: {escape(user.email)}\n"
        f"Роль: {role}\n"
        f"Статус: {'Активен' if user.is_active else 'Отключён'}\n"
        f"Telegram: @{escape(binding.username or 'не указан')}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")]
        ])
    )
    await callback.answer()

@router.callback_query(F.data == "subscriptions")
async def subscriptions_callback(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    with SessionLocal() as db:
        types = db.scalars(select(ServiceType).order_by(ServiceType.name)).all()
        subs = {s.service_type_id: s.is_enabled for s in db.scalars(
            select(TelegramServiceSubscription).where(TelegramServiceSubscription.user_id == user.id)).all()}
        rows = []
        for kind in types:
            enabled = subs.get(kind.id, False)
            rows.append([InlineKeyboardButton(
                text=f"{'🟢' if enabled else '⚪'} {kind.name}",
                callback_data=f"subtoggle:{kind.id}"
            )])
        rows.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")])
    await callback.message.edit_text(
        "🔔 <b>Уведомления Telegram</b>\nНажмите на тип услуги, чтобы включить или отключить Telegram-напоминания. Почтовые подписки настраиваются на сайте.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
    )
    await callback.answer()

@router.callback_query(F.data.startswith("subtoggle:"))
async def subscription_toggle(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    type_id = int(callback.data.split(":", 1)[1])
    with SessionLocal() as db:
        kind = db.get(ServiceType, type_id)
        if not kind:
            await callback.answer("Тип услуги не найден.", show_alert=True)
            return
        sub = db.scalar(select(TelegramServiceSubscription).where(
            TelegramServiceSubscription.user_id == user.id,
            TelegramServiceSubscription.service_type_id == type_id))
        if sub:
            sub.is_enabled = not sub.is_enabled
        else:
            sub = TelegramServiceSubscription(
                user_id=user.id, service_type_id=type_id, is_enabled=True,
            )
            db.add(sub)
        db.commit()
    await subscriptions_callback(callback)



def chat_notifications_keyboard(db, conversations, user_id: int, enabled_ids: set[int]) -> InlineKeyboardMarkup:
    rows = []
    for conversation in conversations:
        if conversation.pair_key == "company-general" or conversation.kind == "general":
            title = conversation.title or "Общий чат компании"
        elif conversation.kind == "group":
            title = conversation.title or f"Группа #{conversation.id}"
        else:
            other = db.scalar(select(User).join(
                ChatMember, ChatMember.user_id == User.id
            ).where(ChatMember.conversation_id == conversation.id,
                    ChatMember.user_id != user_id).limit(1))
            title = (other.full_name or other.email) if other else f"Личный диалог #{conversation.id}"
        rows.append([InlineKeyboardButton(
            text=f"{'🟢' if conversation.id in enabled_ids else '⚪'} {title[:48]}",
            callback_data=f"chatnotify:{conversation.id}"
        )])
    rows.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "chatnotify:list")
async def chat_notifications_list(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    with SessionLocal() as db:
        memberships = db.scalars(select(ChatMember).where(ChatMember.user_id == user.id)).all()
        conversation_ids = [item.conversation_id for item in memberships]
        conversations = db.scalars(select(ChatConversation).where(
            ChatConversation.id.in_(conversation_ids)
        ).order_by(ChatConversation.kind, ChatConversation.title, ChatConversation.id)).all() if conversation_ids else []
        enabled_ids = set(db.scalars(select(TelegramChatNotificationPreference.conversation_id).where(
            TelegramChatNotificationPreference.user_id == user.id,
            TelegramChatNotificationPreference.is_enabled.is_(True)
        )).all())
    body = (
        "💬 <b>Уведомления Freedom Messenger в Telegram</b>\n"
        "Включайте только те диалоги, сообщения из которых хотите получать в Telegram. "
        "Настройка действует независимо от звука и push-уведомлений браузера. "
        "Новые подписки по умолчанию выключены."
    )
    if not conversations:
        body += "\n\nУ вас пока нет доступных диалогов Messenger."
    await callback.message.edit_text(body, reply_markup=chat_notifications_keyboard(conversations, enabled_ids))
    await callback.answer()


@router.callback_query(F.data.startswith("chatnotify:"))
async def chat_notification_toggle(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    try:
        conversation_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный диалог.", show_alert=True)
        return
    with SessionLocal() as db:
        membership = db.scalar(select(ChatMember).where(
            ChatMember.conversation_id == conversation_id,
            ChatMember.user_id == user.id
        ))
        conversation = db.get(ChatConversation, conversation_id)
        if not membership or not conversation:
            await callback.answer("Диалог не найден или у вас нет доступа.", show_alert=True)
            return
        preference = db.scalar(select(TelegramChatNotificationPreference).where(
            TelegramChatNotificationPreference.conversation_id == conversation_id,
            TelegramChatNotificationPreference.user_id == user.id
        ))
        if preference:
            preference.is_enabled = not preference.is_enabled
        else:
            preference = TelegramChatNotificationPreference(
                conversation_id=conversation_id, user_id=user.id, is_enabled=True
            )
            db.add(preference)
        enabled = preference.is_enabled
        db.commit()
    await chat_notifications_list(callback)


@router.message(Command("search"))
async def search_command(message: Message):
    user = get_user(message.from_user.id)
    if not user:
        await message.answer("Сначала подключите аккаунт: /start")
        return
    query = " ".join((message.text or "").split()[1:]).strip().lower()
    if not query:
        await message.answer("Использование: /search название организации или ответственного")
        return
    with SessionLocal() as db:
        rows = db.execute(select(Service, ServiceType).join(
            ServiceType, Service.service_type_id == ServiceType.id
        ).where(Service.is_active.is_(True)).order_by(Service.next_service_date)).all()
        found = [(s, k) for s, k in rows if query in " ".join([
            s.organization, s.contact_name or "", s.location or "", s.department or "",
            k.name
        ]).lower()][:10]
    if not found:
        await message.answer("Ничего не найдено.")
        return
    buttons = [[InlineKeyboardButton(
        text=f"{s.organization[:40]} · {k.name}",
        callback_data=f"service:{s.id}"
    )] for s, k in found]
    await message.answer(
        f"Результаты поиска: {len(found)}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
    )

def service_schedule(raw: str | None) -> list[dict]:
    default = [
        {"days_before": 30, "times": ["09:00", "15:00"]},
        {"days_before": 21, "times": ["09:00", "15:00"]},
        {"days_before": 7, "times": ["09:00", "15:00"]},
    ]
    try:
        rows = json.loads(raw) if raw else default
        if not isinstance(rows, list):
            return default
        valid = []
        for row in rows:
            days = int(row["days_before"])
            times = row["times"]
            if not 0 <= days <= 3650 or not isinstance(times, list):
                continue
            normalized = []
            for value in times:
                hour, minute = map(int, str(value).split(":"))
                if 0 <= hour <= 23 and 0 <= minute <= 59:
                    normalized.append(f"{hour:02d}:{minute:02d}")
            if normalized:
                valid.append({"days_before": days, "times": set(normalized)})
        return valid or default
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return default




async def send_chat_message_notifications(bot: Bot):
    """Forward new FDM Messenger messages only to members who opted in per conversation."""
    with SessionLocal() as db:
        cursor = db.get(TelegramChatNotificationCursor, 1)
        if cursor is None:
            latest_id = db.scalar(select(func.max(ChatMessage.id))) or 0
            db.add(TelegramChatNotificationCursor(id=1, last_message_id=latest_id))
            db.commit()
            log.info("Telegram Messenger notification cursor initialized at message %s", latest_id)
            return
        rows = db.scalars(select(ChatMessage).where(
            ChatMessage.id > cursor.last_message_id
        ).order_by(ChatMessage.id).limit(100)).all()
        if not rows:
            return
        for message in rows:
            conversation = db.get(ChatConversation, message.conversation_id)
            attachments = db.scalars(select(ChatAttachment).where(ChatAttachment.message_id == message.id)).all()
            if message.deleted_at is None and (message.body.strip() or attachments) and conversation:
                members = db.scalars(select(ChatMember).where(
                    ChatMember.conversation_id == message.conversation_id,
                    ChatMember.user_id != (message.sender_id or -1)
                )).all()
                for member in members:
                    preference = db.scalar(select(TelegramChatNotificationPreference).where(
                        TelegramChatNotificationPreference.conversation_id == message.conversation_id,
                        TelegramChatNotificationPreference.user_id == member.user_id,
                        TelegramChatNotificationPreference.is_enabled.is_(True)
                    ))
                    if not preference:
                        continue
                    binding = db.scalar(select(TelegramBinding).where(TelegramBinding.user_id == member.user_id))
                    recipient = db.get(User, member.user_id)
                    if not binding or not recipient or not recipient.is_active:
                        continue
                    delivery = db.scalar(select(TelegramChatNotificationDelivery).where(
                        TelegramChatNotificationDelivery.message_id == message.id,
                        TelegramChatNotificationDelivery.user_id == member.user_id
                    ))
                    if delivery and delivery.status == "sent":
                        continue
                    if delivery is None:
                        delivery = TelegramChatNotificationDelivery(
                            message_id=message.id, user_id=member.user_id,
                            telegram_id=binding.telegram_id, status="sending"
                        )
                        db.add(delivery)
                        try:
                            db.commit()
                        except IntegrityError:
                            db.rollback()
                            continue
                    else:
                        delivery.status = "sending"
                        delivery.error = ""
                        db.commit()
                    sender = db.get(User, message.sender_id) if message.sender_id else None
                    sender_name = (sender.full_name or sender.email) if sender else "Сотрудник"
                    room_title = conversation.title or ("Общий чат компании" if conversation.kind == "general" else "Личный диалог")
                    snippet = message.body[:2500]
                    if len(message.body) > 2500:
                        snippet += "…"
                    attachment_lines = [
                        f"📎 {escape(item.original_name)} ({item.size_bytes / 1024:.1f} КБ)"
                        for item in attachments[:8]
                    ]
                    if len(attachments) > 8:
                        attachment_lines.append(f"И ещё вложений: {len(attachments) - 8}")
                    content_lines = [escape(snippet)] if snippet else []
                    content_lines.extend(attachment_lines)
                    body = (
                        f"💬 <b>Freedom Messenger · {escape(room_title)}</b>\n"
                        f"<b>{escape(sender_name)}</b>:\n" + "\n".join(content_lines) + "\n\n"
                        f'<a href="{settings.app_base_url.rstrip(chr(47))}/chat">Открыть Messenger</a>'
                    )
                    try:
                        await bot.send_message(binding.telegram_id, body)
                        delivery.status = "sent"
                        delivery.error = ""
                    except Exception as exc:
                        delivery.status = "failed"
                        delivery.error = str(exc)[:2000]
                        log.warning("Messenger Telegram notification failed for user %s: %s", member.user_id, exc)
                    delivery.sent_at = datetime.utcnow()
                    db.commit()
            cursor.last_message_id = message.id
            cursor.updated_at = datetime.utcnow()
            db.commit()


async def send_reminders(bot: Bot, send_time: str | None = None):
    """Send service reminders at each recipient's local scheduled time."""
    stats = {"matched": 0, "sent": 0, "failed": 0}
    with SessionLocal() as db:
        services = db.scalars(select(Service).where(
            Service.is_active.is_(True),
            Service.is_completed.is_(False),
        )).all()
        for service in services:
            schedule = service_schedule(service.reminder_schedule)
            kind = db.get(ServiceType, service.service_type_id)
            if not kind:
                continue
            recipients = db.execute(select(
                TelegramBinding.telegram_id, User.email, User.full_name, User.timezone
            ).join(User, User.id == TelegramBinding.user_id).join(TelegramServiceSubscription, and_(
                TelegramServiceSubscription.user_id == User.id,
                TelegramServiceSubscription.service_type_id == service.service_type_id
            )).where(
                TelegramServiceSubscription.is_enabled.is_(True),
                User.is_active.is_(True),
            )).all()
            for telegram_id, email, full_name, timezone_name in recipients:
                try:
                    local_now = datetime.now(ZoneInfo(timezone_name or "Etc/GMT-5"))
                except Exception:
                    local_now = datetime.now(ZoneInfo("Etc/GMT-5"))
                local_time = local_now.strftime("%H:%M")
                if send_time is not None and local_time != send_time:
                    continue
                days = (service.next_service_date - local_now.date()).days
                if days < 0 or not any(row["days_before"] == days and local_time in row["times"] for row in schedule):
                    continue
                stats["matched"] += 1
                send_key = local_now.hour * 100 + local_now.minute
                delivery = db.scalar(select(TelegramReminderDelivery).where(
                    TelegramReminderDelivery.service_id == service.id,
                    TelegramReminderDelivery.due_date == service.next_service_date,
                    TelegramReminderDelivery.days_before == days,
                    TelegramReminderDelivery.send_hour == send_key,
                    TelegramReminderDelivery.telegram_id == telegram_id,
                ))
                if delivery and delivery.status == "sent":
                    continue
                if delivery is None:
                    delivery = TelegramReminderDelivery(
                        service_id=service.id, due_date=service.next_service_date,
                        days_before=days, send_hour=send_key,
                        telegram_id=telegram_id, status="sending"
                    )
                    db.add(delivery)
                    try:
                        db.commit()
                    except IntegrityError:
                        db.rollback()
                        continue
                else:
                    delivery.status = "sending"
                    delivery.error = ""
                    db.commit()
                text = (
                    f"🔔 <b>Напоминание о предстоящем обслуживании</b>\n\n"
                    f"Сервис: {escape(kind.name)}\n"
                    f"Организация: {escape(service.organization)}\n"
                    f"Действует до: <b>{service.next_service_date:%d.%m.%Y}</b>\n"
                    f"Осталось: {days} дн.\n"
                    f"Расположение: {escape(service.location or 'не указано')}\n"
                    f"Ответственный: {escape(service.contact_name or 'не указан')}\n"
                    f"Время отправки: {local_time} (UTC{local_now.strftime('%z')})"
                )
                try:
                    await bot.send_message(
                        telegram_id, text,
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text="Открыть карточку услуги", url=f"{settings.app_base_url.rstrip('/')}/services/{service.id}")
                        ]])
                    )
                    delivery.status = "sent"
                    delivery.sent_at = datetime.utcnow()
                    delivery.error = ""
                    stats["sent"] += 1
                except Exception as exc:
                    delivery.status = "failed"
                    delivery.error = str(exc)[:2000]
                    stats["failed"] += 1
                    log.warning("Telegram reminder failed for %s: %s", telegram_id, exc)
                db.commit()
    log.info("Telegram reminders per-user local schedule: %s", stats)

async def main():
    init_bot_tables()
    bot = Bot(token=settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)
    dp.include_router(assistant_router)

    # Telegram displays these commands in the persistent Menu button.
    await bot.set_my_commands([
        BotCommand(command="start", description="Запустить бота / подключить аккаунт"),
        BotCommand(command="menu", description="Открыть главное меню"),
        BotCommand(command="help", description="Возможности бота и справка"),
        BotCommand(command="search", description="Найти организацию или сервис"),
        BotCommand(command="tasks", description="Открыть задачи"),
        BotCommand(command="digest", description="Моя сводка по срокам"),
        BotCommand(command="why", description="Диагностика уведомления"),
        BotCommand(command="chats", description="Настройки уведомлений чатов Messenger"),
        BotCommand(command="unlink", description="Отвязать Telegram от аккаунта FDM"),
    ])

    scheduler = AsyncIOScheduler(timezone=ZoneInfo(settings.app_timezone))
    scheduler.add_job(send_chat_message_notifications, "interval", args=[bot], seconds=5,
                      id="telegram-messenger-notifications", replace_existing=True, max_instances=1)
    scheduler.add_job(send_reminders, "cron", args=[bot], minute="*",
                      id="telegram-reminders-flexible", replace_existing=True, max_instances=1)
    scheduler.start()
    log.info("Freedom FDM Telegram bot started")
    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
