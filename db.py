from __future__ import annotations

from datetime import date, datetime
from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, String, Text,
    UniqueConstraint, create_engine, select
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

class Base(DeclarativeBase):
    pass

# Existing Freedom FDM tables. These mappings intentionally mirror app/models.py.
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320))
    full_name: Mapped[str] = mapped_column(String(160), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)

class ServiceType(Base):
    __tablename__ = "service_types"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

class Service(Base):
    __tablename__ = "services"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    service_type_id: Mapped[int] = mapped_column(ForeignKey("service_types.id"))
    organization: Mapped[str] = mapped_column(String(200))
    last_service_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_service_date: Mapped[date] = mapped_column(Date)
    is_completed: Mapped[bool] = mapped_column(Boolean, default=False)
    completion_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    previous_service_id: Mapped[int | None] = mapped_column(ForeignKey("services.id"), nullable=True)
    location: Mapped[str] = mapped_column(String(240), default="")
    department: Mapped[str] = mapped_column(String(160), default="")
    contact_name: Mapped[str] = mapped_column(String(160), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)

class MailingSubscription(Base):
    __tablename__ = "mailing_subscriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    service_type_id: Mapped[int] = mapped_column(ForeignKey("service_types.id"))
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)

class TelegramBinding(Base):
    __tablename__ = "telegram_bindings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str] = mapped_column(String(64), default="")
    linked_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

class TelegramLinkCode(Base):
    __tablename__ = "telegram_link_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

class TelegramReminderDelivery(Base):
    __tablename__ = "telegram_reminder_deliveries"
    __table_args__ = (UniqueConstraint(
        "service_id", "due_date", "days_before", "send_hour", "telegram_id",
        name="uq_telegram_reminder_delivery"
    ),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), index=True)
    due_date: Mapped[date] = mapped_column(Date)
    days_before: Mapped[int] = mapped_column(Integer)
    send_hour: Mapped[int] = mapped_column(Integer)
    telegram_id: Mapped[int] = mapped_column(BigInteger)
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    status: Mapped[str] = mapped_column(String(20), default="sent")
    error: Mapped[str] = mapped_column(Text, default="")

def init_bot_tables() -> None:
    Base.metadata.create_all(
        bind=engine,
        tables=[
            TelegramBinding.__table__,
            TelegramLinkCode.__table__,
            TelegramReminderDelivery.__table__,
        ],
    )

def get_linked_user(session, telegram_id: int) -> User | None:
    binding = session.scalar(select(TelegramBinding).where(TelegramBinding.telegram_id == telegram_id))
    if not binding:
        return None
    user = session.get(User, binding.user_id)
    return user if user and user.is_active else None
