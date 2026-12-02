# Freedom FDM Telegram Bot

Telegram companion for the existing Freedom FDM application. This bot does not introduce tasks, groups, or any business entities that are absent from the website.

## Scope

- Link an existing FDM account by verifying its email address with a one-time code.
- Show the user's profile and the shared service register.
- Search services and show service details, due dates, overdue and completed records.
- Let users manage their existing mailing-subscription preferences by service type.
- Send Telegram reminders for the same service types and due-date offsets as the website: 45, 30 and 14 days before service, at 09:00 and 15:00 in the configured FDM timezone.
- Enforce the website's existing role model. Regular users are read-only; service and user administration remains in the existing web interface.

## Data and security

The bot connects to the same PostgreSQL database as Freedom FDM. It reads the existing `users`, `services`, `service_types`, `mailing_subscriptions`, `reminder_deliveries`, `reminder_logs`, and `audit_events` tables. It creates only bot-specific tables for Telegram account bindings, email link codes, and Telegram reminder delivery idempotency.

The bot never asks for or stores website passwords. Linking requires a short-lived email verification code. Codes are stored as SHA-256 digests, expire after 10 minutes, and are limited to five attempts.

## Run with systemd (recommended for the current server)

1. Create a Telegram bot with BotFather and copy its token.
2. Copy `.env.example` to `.env` and configure the bot token, the same PostgreSQL `DATABASE_URL` used by FDM, SMTP settings, and timezone.
3. Install Python 3.12 and dependencies: `python -m pip install -r requirements.txt`.
4. Run: `python bot.py`.

Keep the environment file readable only by the service account. Do not commit real tokens, database passwords, or SMTP credentials.

## Environment

See `.env.example`. `DATABASE_URL` must point to the existing FDM PostgreSQL database. Do not create a second database for the bot.
