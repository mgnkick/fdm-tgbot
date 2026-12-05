from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo
from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import and_, func, select
from config import settings
from db import SessionLocal, User, Service, ServiceType, TelegramBinding, TelegramServiceSubscription, TelegramReminderDelivery

router = Router()

def current_user(tg_id):
    with SessionLocal() as db:
        binding = db.scalar(select(TelegramBinding).where(TelegramBinding.telegram_id == tg_id))
        if not binding:
            return None
        user = db.get(User, binding.user_id)
        return user if user and user.is_active else None

@router.callback_query(F.data == "digest")
async def digest(callback: CallbackQuery):
    user = current_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала подключите аккаунт: /start", show_alert=True)
        return
    try:
        today = datetime.now(ZoneInfo(user.timezone or settings.app_timezone)).date()
    except Exception:
        today = datetime.now(ZoneInfo(settings.app_timezone)).date()
    with SessionLocal() as db:
        rows = db.execute(select(Service, ServiceType).join(ServiceType, Service.service_type_id == ServiceType.id)
            .join(TelegramServiceSubscription, and_(TelegramServiceSubscription.user_id == user.id,
                TelegramServiceSubscription.service_type_id == Service.service_type_id,
                TelegramServiceSubscription.is_enabled.is_(True)))
            .where(Service.is_active.is_(True), Service.is_completed.is_(False))
            .order_by(Service.next_service_date, Service.organization)).all()
    overdue = [(s,k) for s,k in rows if s.next_service_date < today]
    near = [(s,k) for s,k in rows if today <= s.next_service_date <= today + timedelta(days=7)]
    later = [(s,k) for s,k in rows if today + timedelta(days=7) < s.next_service_date <= today + timedelta(days=45)]
    lines = ["📊 <b>Ваша сводка Freedom FDM</b>", f"На дату: {today:%d.%m.%Y}",
        f"Сервисов по подпискам: <b>{len(rows)}</b>", f"🔴 Просрочено: <b>{len(overdue)}</b>",
        f"🟠 Ближайшие 7 дней: <b>{len(near)}</b>", f"🟢 Следующие 8–45 дней: <b>{len(later)}</b>"]
    buttons = []
    for s,k in (overdue + near)[:8]:
        lines.append(f"• {escape(s.organization)} — {escape(k.name)} · {s.next_service_date:%d.%m.%Y}")
        buttons.append([InlineKeyboardButton(text=f"Открыть: {s.organization[:35]}", url=f"{settings.app_base_url.rstrip(chr(47))}/services/{s.id}")])
    if not rows:
        lines.append("Нет активных сервисов с включённой Telegram-подпиской. Проверьте «Мои подписки».")
    buttons += [[InlineKeyboardButton(text="🔔 Мои подписки", callback_data="subscriptions")],
                [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")]]
    await callback.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()

@router.callback_query(F.data == "why")
async def why(callback: CallbackQuery):
    user = current_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала подключите аккаунт: /start", show_alert=True)
        return
    with SessionLocal() as db:
        rows = db.execute(select(Service, ServiceType).join(ServiceType, Service.service_type_id == ServiceType.id)
            .where(Service.is_active.is_(True), Service.is_completed.is_(False))
            .order_by(Service.next_service_date, Service.organization).limit(30)).all()
    buttons = [[InlineKeyboardButton(text=f"{s.organization[:32]} · {k.name[:18]}",
        callback_data=f"whyservice:{s.id}")] for s,k in rows]
    buttons.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")])
    body = "❓ <b>Почему не пришло уведомление?</b>\nВыберите обслуживание — проверю подписку и журнал отправки." if rows else "Активных обслуживаний нет."
    await callback.message.edit_text(body, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()

@router.callback_query(F.data.startswith("whyservice:"))
async def why_service(callback: CallbackQuery):
    user = current_user(callback.from_user.id)
    if not user:
        await callback.answer("Требуется привязка аккаунта.", show_alert=True)
        return
    sid = int(callback.data.split(":",1)[1])
    try:
        now = datetime.now(ZoneInfo(user.timezone or settings.app_timezone))
    except Exception:
        now = datetime.now(ZoneInfo(settings.app_timezone))
    with SessionLocal() as db:
        row = db.execute(select(Service, ServiceType).join(ServiceType, Service.service_type_id == ServiceType.id)
            .where(Service.id == sid)).first()
        if not row:
            await callback.answer("Сервис не найден.", show_alert=True)
            return
        s,k = row
        sub = db.scalar(select(TelegramServiceSubscription).where(TelegramServiceSubscription.user_id == user.id,
            TelegramServiceSubscription.service_type_id == s.service_type_id))
        binding = db.scalar(select(TelegramBinding).where(TelegramBinding.user_id == user.id))
        deliveries = db.scalars(select(TelegramReminderDelivery).where(
            TelegramReminderDelivery.service_id == sid, TelegramReminderDelivery.telegram_id == callback.from_user.id
        ).order_by(TelegramReminderDelivery.sent_at.desc()).limit(5)).all()
    days = (s.next_service_date - now.date()).days
    lines = ["🩺 <b>Диагностика уведомления</b>", f"Организация: <b>{escape(s.organization)}</b>",
        f"Тип: {escape(k.name)}", f"Срок: {s.next_service_date:%d.%m.%Y}",
        f"Telegram привязан: {'да' if binding else 'НЕТ'}",
        f"Подписка включена: {'да' if sub and sub.is_enabled else 'НЕТ'}"]
    if s.is_completed: lines.append("Сервис завершён — напоминания остановлены.")
    elif not s.is_active: lines.append("Сервис неактивен — напоминания не отправляются.")
    elif not binding: lines.append("Причина: Telegram не привязан к аккаунту FDM.")
    elif not sub or not sub.is_enabled: lines.append("Причина: включите подписку на этот тип услуги.")
    elif days < 0: lines.append("Срок прошёл; планировщик не отправляет напоминания задним числом.")
    if deliveries:
        lines.append("<b>Журнал Telegram:</b>")
        for d in deliveries:
            lines.append(f"• {d.sent_at:%d.%m %H:%M} — {d.status}" + (f": {escape(d.error[:250])}" if d.error else ""))
    else:
        lines.append("Записей об отправке этому Telegram-аккаунту пока нет.")
    lines.append("Статус sent означает, что Telegram API принял сообщение, а не что пользователь его прочитал.")
    buttons = [[InlineKeyboardButton(text="🌐 Открыть карточку", url=f"{settings.app_base_url.rstrip(chr(47))}/services/{sid}")],
        [InlineKeyboardButton(text="⬅️ К диагностике", callback_data="why")],
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")]]
    await callback.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()

@router.callback_query(F.data == "botstatus")
async def botstatus(callback: CallbackQuery):
    user = current_user(callback.from_user.id)
    if not user or not (user.is_admin or user.email.strip().lower() in settings.configured_admin_emails):
        await callback.answer("Только для администраторов.", show_alert=True)
        return
    since = datetime.utcnow() - timedelta(hours=24)
    with SessionLocal() as db:
        total = db.scalar(select(func.count(TelegramReminderDelivery.id)).where(TelegramReminderDelivery.sent_at >= since)) or 0
        failed = db.scalar(select(func.count(TelegramReminderDelivery.id)).where(TelegramReminderDelivery.sent_at >= since, TelegramReminderDelivery.status == "failed")) or 0
        linked = db.scalar(select(func.count(TelegramBinding.id)).join(User, User.id == TelegramBinding.user_id).where(User.is_active.is_(True))) or 0
    body = f"🩺 <b>Состояние Telegram-рассылок</b>\nЗа 24 часа записей: {total}\nОшибок: {failed}\nАктивных привязанных пользователей: {linked}\n\nПодробные причины отказов доступны в диагностике конкретного обслуживания."
    await callback.message.edit_text(body, reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Обновить", callback_data="botstatus")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")]]))
    await callback.answer()
