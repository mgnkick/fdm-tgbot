from __future__ import annotations

import argparse
import asyncio
import os
import sys
import unicodedata
from uuid import uuid4
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from sqlalchemy import select, text, func, and_

from config import settings
from db import (
    SessionLocal, User, Service, ServiceType, MailingSubscription,
    TelegramBinding, TelegramServiceSubscription, ManualNotificationDelivery,
)


def normalize_cli_text(value: str) -> str:
    """Repair text typed through legacy Windows/SSH code pages when argv has surrogate bytes."""
    if not any(0xDC80 <= ord(char) <= 0xDCFF for char in value):
        return value
    raw = os.fsencode(value)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        candidates = [raw.decode(encoding, errors="replace") for encoding in ("cp1251", "cp866")]
        def score(candidate: str) -> int:
            cyrillic = sum(char.isalpha() and "CYRILLIC" in unicodedata.name(char, "") for char in candidate)
            letters = sum(char.isalpha() for char in candidate)
            symbols = sum(unicodedata.category(char) in {"So", "Sm", "Sk"} for char in candidate)
            return cyrillic * 2 + letters - symbols * 2
        return max(candidates, key=score)


def recipients_for_broadcast(db):
    rows = db.execute(
        select(TelegramBinding.telegram_id, User.email, User.full_name, User.id)
        .join(User, User.id == TelegramBinding.user_id)
        .where(User.is_active.is_(True))
        .order_by(User.email)
    ).all()
    return rows


def upcoming_rows(db, horizon: int):
    today = datetime.now(ZoneInfo(settings.app_timezone)).date()
    stmt = (
        select(Service, ServiceType)
        .join(ServiceType, Service.service_type_id == ServiceType.id)
        .where(
            Service.is_active.is_(True),
            Service.is_completed.is_(False),
            Service.next_service_date >= today,
            Service.next_service_date <= today + timedelta(days=horizon),
        )
        .order_by(Service.next_service_date, Service.organization)
    )
    return today, db.execute(stmt).all()


def reminder_targets(db, service):
    return db.execute(
        select(TelegramBinding.telegram_id, User.email, User.full_name, User.id)
        .join(User, User.id == TelegramBinding.user_id)
        .join(MailingSubscription, MailingSubscription.user_id == User.id)
        .outerjoin(TelegramServiceSubscription, and_(
            TelegramServiceSubscription.user_id == User.id,
            TelegramServiceSubscription.service_type_id == service.service_type_id,
        ))
        .where(
            User.is_active.is_(True),
            MailingSubscription.service_type_id == service.service_type_id,
            func.coalesce(TelegramServiceSubscription.is_enabled, MailingSubscription.is_enabled).is_(True),
        )
        .order_by(User.email)
    ).all()


async def send_messages(messages, dry_run: bool, source: str):
    total = sum(len(targets) for _, targets, _service_id in messages)
    if dry_run:
        print(f"Предпросмотр: сообщений к отправке — {total}. Для отправки добавьте --send.")
        return
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(),
    )
    sent = failed = 0
    campaign_id = f"{source}:{uuid4()}"
    try:
        with SessionLocal() as db:
            for body, targets, service_id in messages:
                for telegram_id, email, full_name, user_id in targets:
                    status, error = "sent", ""
                    try:
                        await bot.send_message(telegram_id, body, parse_mode=None)
                        sent += 1
                        print(f"OK  {email} (Telegram ID {telegram_id})")
                    except Exception as exc:
                        status, error = "failed", str(exc)[:2000]
                        failed += 1
                        print(f"ERR {email} (Telegram ID {telegram_id}): {exc}")
                    db.add(ManualNotificationDelivery(
                        campaign_id=campaign_id, source=source, service_id=service_id,
                        channel="telegram", recipient_user_id=user_id,
                        recipient=f"{full_name or email} (Telegram ID {telegram_id})", message=body,
                        status=status, error=error))
                    db.commit()
    finally:
        await bot.session.close()
    print(f"Итого: отправлено {sent}, ошибок {failed}, всего {total}.")


async def cmd_health(_args):
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
    print("PostgreSQL: OK")
    bot = Bot(token=settings.bot_token, default=DefaultBotProperties())
    try:
        me = await bot.get_me()
        print(f"Telegram API: OK (@{me.username}, id={me.id})")
    finally:
        await bot.session.close()


def cmd_subscribers(_args):
    with SessionLocal() as db:
        rows = recipients_for_broadcast(db)
    print(f"Активных привязанных подписчиков: {len(rows)}")
    for telegram_id, email, full_name, _user_id in rows:
        print(f"- {full_name or 'Без имени'} | {email} | Telegram ID {telegram_id}")


def cmd_check(_args):
    with SessionLocal() as db:
        today, rows = upcoming_rows(db, 45)
        print(f"Дата сервера: {today}; горизонт: 45 дней; найдено услуг: {len(rows)}")
        for service, kind in rows:
            days = (service.next_service_date - today).days
            recipients = reminder_targets(db, service)
            print(
                f"- {service.organization} | {kind.name} | "
                f"{service.next_service_date:%d.%m.%Y} (через {days} дн.) | "
                f"получателей: {len(recipients)}"
            )
            if not recipients:
                print("  Причина: нет активных привязанных пользователей "
                      "с включённой подпиской на этот тип услуги.")


async def cmd_remind(args):
    with SessionLocal() as db:
        today, rows = upcoming_rows(db, args.days)
        messages = []
        print(f"Обслуживания на ближайшие {args.days} дней (дата: {today}):")
        for service, kind in rows:
            days = (service.next_service_date - today).days
            targets = reminder_targets(db, service)
            print(f"- {service.organization} / {kind.name}: "
                  f"{service.next_service_date:%d.%m.%Y}, {days} дн., "
                  f"получателей {len(targets)}")
            if not targets:
                continue
            body = (
                "🔔 Напоминание о предстоящем обслуживании\n\n"
                f"Организация: {service.organization}\n"
                f"Тип: {kind.name}\n"
                f"Дата обслуживания: {service.next_service_date:%d.%m.%Y}\n"
                f"Осталось дней: {days}\n"
                f"Ответственный: {service.contact_name or 'не указан'}\n"
                f"Расположение: {service.location or 'не указано'}"
            )
            messages.append((body, targets, service.id))
    if not messages:
        print("Нет подходящих получателей. Ничего не отправлено.")
        return
    await send_messages(messages, dry_run=not args.send, source="fdmbot remind")


async def cmd_say(args):
    with SessionLocal() as db:
        targets = recipients_for_broadcast(db)
    if not targets:
        print("Нет активных привязанных подписчиков. Ничего не отправлено.")
        return
    print(f"Рассылка произвольного сообщения: получателей {len(targets)}")
    print("--- ТЕКСТ ---")
    args.text = normalize_cli_text(args.text)
    print(args.text)
    print("-------------")
    await send_messages([(args.text, targets, None)], dry_run=not args.send, source="fdmbot say")



def cmd_tasks(_args):
    with SessionLocal() as db:
        summary = db.execute(text(
            "SELECT status, visibility, count(*) FROM personal_reminders "
            "GROUP BY status, visibility ORDER BY status, visibility"
        )).all()
        groups = db.execute(text("SELECT count(*) FROM user_groups")).scalar_one()
        categories = db.execute(text("SELECT count(*) FROM reminder_categories")).scalar_one()
        pending_checks = db.execute(text(
            "SELECT count(*) FROM service_verification_checks WHERE is_checked = FALSE"
        )).scalar_one()
        open_subtasks = db.execute(text(
            "SELECT count(*) FROM service_subtasks WHERE is_completed = FALSE"
        )).scalar_one()
    print("Сводка Freedom FDM:")
    for status, visibility, count in summary:
        status_label = "открыто" if status == "open" else "выполнено"
        scope_label = {"private": "личные", "group": "групповые", "public": "общие"}.get(visibility, visibility)
        print(f"- {status_label} / {scope_label}: {count}")
    print(f"Групп: {groups}; категорий напоминаний: {categories}")
    print(f"Непроверенных отметок чек-листа пользователей: {pending_checks}")
    print(f"Открытых подзадач карточек: {open_subtasks}")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="fdmbot",
        description="Администрирование Telegram-бота Freedom FDM",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="проверить PostgreSQL и Telegram API")
    sub.add_parser("subscribers", help="показать активных привязанных подписчиков")
    sub.add_parser("check", help="показать ближайшие обслуживания и число получателей")
    sub.add_parser("tasks", help="сводка задач, категорий, групп и проверок сайта")

    remind = sub.add_parser("remind", help="рассылка ближайших обслуживаний")
    remind.add_argument("--days", type=int, choices=(14, 30, 45), default=45,
                        help="горизонт поиска, по умолчанию 45 дней")
    remind.add_argument("--send", action="store_true",
                        help="действительно отправить; без флага только предпросмотр")

    say = sub.add_parser("say", help="произвольное сообщение всем активным подписчикам бота")
    say.add_argument("text", nargs="+", help="текст сообщения")
    say.add_argument("--send", action="store_true",
                     help="действительно отправить; без флага только предпросмотр")
    return parser


async def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "health":
        await cmd_health(args)
    elif args.command == "subscribers":
        cmd_subscribers(args)
    elif args.command == "check":
        cmd_check(args)
    elif args.command == "tasks":
        cmd_tasks(args)
    elif args.command == "remind":
        await cmd_remind(args)
    elif args.command == "say":
        args.text = " ".join(args.text)
        await cmd_say(args)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(130)
