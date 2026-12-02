# Freedom FDM Telegram Bot

Telegram-интерфейс к существующему приложению **Freedom FDM**. Бот подключается к той же PostgreSQL-базе, что и веб-приложение: отдельной копии пользователей или реестра услуг нет.

Бот повторяет фактические возможности FDM и не вводит собственные задачи, группы, календари или другие бизнес-сущности.

## Возможности

- Привязка существующей учётной записи FDM к Telegram через одноразовый код на email.
- Просмотр профиля и роли пользователя.
- Просмотр общего реестра услуг: все, просроченные, ближайшие (до 45 дней), завершённые.
- Поиск по организации, ответственному, расположению, отделу и типу услуги командой /search <текст>.
- Просмотр карточки услуги: тип, организация, следующая дата обслуживания, статус, ответственный, расположение, отдел и комментарий.
- Просмотр и переключение подписок по типам услуг.
- Telegram-напоминания о предстоящем обслуживании.
- Администратору доступна ссылка на веб-раздел управления FDM. Создание, редактирование и завершение услуг выполняются на сайте.

## Интеграция с FDM

### Общая база данных

Бот использует ту же PostgreSQL, что и сайт. В текущем Docker-развёртывании:

- Docker-сеть: **freedom-fdm_default**;
- имя PostgreSQL-сервиса внутри сети: **db**;
- база: **freedom_fdm**;
- пользователь БД: **freedom**;
- порт внутри сети: **5432**.

Отдельную базу для бота создавать не нужно. DATABASE_URL контейнера бота должен указывать на существующую базу по адресу db:5432.

### Используемые таблицы

Бот читает и использует существующие таблицы FDM:

- users;
- services;
- service_types;
- mailing_subscriptions.

Бот создаёт только три собственные таблицы:

- telegram_bindings — связь пользователя FDM с Telegram ID;
- telegram_link_codes — временные коды подтверждения email;
- telegram_reminder_deliveries — журнал Telegram-отправок для защиты от повторов.

При старте SQLAlchemy create_all вызывается только для трёх Telegram-моделей. Существующие таблицы FDM бот не создаёт и не мигрирует.

### Подписки и напоминания

Раздел «Мои подписки» использует существующую таблицу mailing_subscriptions и меняет подписку пользователя на тип услуги. Это общая настройка подписки FDM, а не отдельный независимый переключатель только для Telegram.

Напоминание отправляется, если одновременно выполняются условия:

1. Telegram привязан к активной учётной записи FDM.
2. У пользователя включена подписка на соответствующий тип услуги.
3. Услуга активна и не завершена.
4. До next_service_date осталось ровно 45, 30 или 14 дней.

Планировщик APScheduler запускает проверку ежедневно в 09:00 и 15:00. Часовой пояс задаётся APP_TIMEZONE; для текущего сервера используется Etc/GMT-5 (UTC+5).

В сообщение включаются тип услуги, организация, дата обслуживания, количество оставшихся дней, расположение и ответственный.

Успешные отправки фиксируются в telegram_reminder_deliveries. Уникальность доставки учитывает услугу, дату, количество дней до срока, час отправки и Telegram ID. Неуспешная отправка помечается failed и может быть повторена при следующей проверке.

## Привязка аккаунта

1. Пользователь отправляет боту /start.
2. Бот просит email, зарегистрированный в FDM.
3. Для активного пользователя генерируется шестизначный код.
4. Код отправляется на email через SMTP.
5. Пользователь вводит код в Telegram.
6. При успешной проверке создаётся запись в telegram_bindings.

Защита кода:
- хранится SHA-256-хеш, а не исходный код;
- срок действия по умолчанию — 10 минут;
- максимум — 5 попыток;
- повторная отправка ограничена 60 секундами.

Бот не запрашивает и не хранит пароль FDM. Команда /unlink удаляет Telegram-привязку. Команда /menu показывает главное меню.

## Команды

| Команда | Назначение |
|---|---|
| /start | Начать работу или привязать аккаунт |
| /menu | Открыть главное меню |
| /search <текст> | Найти услугу |
| /unlink | Отвязать Telegram от аккаунта FDM |

Основные разделы также доступны через кнопки меню.

## Права доступа

- Для работы с данными требуется привязка Telegram к активной учётной записи.
- Привязанные пользователи могут просматривать общий реестр услуг.
- Через бота нельзя создавать, редактировать, завершать или удалять услуги.
- Административная ссылка показывается, если is_admin=true и email пользователя присутствует в ADMIN_EMAILS.
- Администрирование остаётся в веб-приложении FDM.

## Переменные окружения

Полный пример находится в .env.example.

| Переменная | Назначение |
|---|---|
| BOT_TOKEN | Токен Telegram-бота от BotFather |
| DATABASE_URL | SQLAlchemy URL существующей PostgreSQL FDM |
| APP_TIMEZONE | Часовой пояс планировщика |
| APP_BASE_URL | Адрес веб-приложения FDM |
| ADMIN_EMAILS | Email администраторов через запятую; список должен соответствовать настройке сайта |
| SMTP_HOST, SMTP_PORT | SMTP-сервер и порт |
| SMTP_USER, SMTP_PASSWORD | Учётные данные SMTP |
| SMTP_FROM, SMTP_FROM_NAME | Отправитель писем |
| SMTP_USE_TLS | Использовать STARTTLS |
| LINK_CODE_TTL_MINUTES | Срок действия кода привязки |
| LINK_CODE_MAX_ATTEMPTS | Максимум попыток ввода кода |
| LOG_LEVEL | Уровень логирования; текущая реализация настроена на INFO |

Не добавляйте реальные токены, пароли БД и SMTP в Git. Файл .env исключён через .gitignore. Секреты хранятся в закрытом env-файле на сервере.

## Развёртывание на сервере через Docker

Инструкция рассчитана на текущий сервер, где сайт уже работает в Docker Compose, а сеть называется freedom-fdm_default.

### 1. Получить исходники

Для публичного репозитория:

~~~bash
mkdir -p /opt/fdm-tgbot/app
curl -fL https://codeload.github.com/mgnkick/fdm-tgbot/tar.gz/refs/heads/main \
  | tar -xz --strip-components=1 -C /opt/fdm-tgbot/app
~~~

Если репозиторий приватный, скачивание через публичный codeload URL без авторизации не сработает. Используйте аутентифицированный Git-клиент или безопасную доставку исходников.

### 2. Собрать образ

~~~bash
docker build -t freedom-fdm-tgbot:latest /opt/fdm-tgbot/app
~~~

### 3. Создать env-файл

Создайте /etc/fdm-tgbot.env. Не копируйте SQLite URL из исходного .env сайта: работающий web-контейнер получает PostgreSQL URL через переопределение Docker Compose.

Пример формата; значения нужно заменить реальными:

~~~dotenv
BOT_TOKEN=
DATABASE_URL=postgresql+psycopg://freedom:REPLACE_ME@db:5432/freedom_fdm
APP_TIMEZONE=Etc/GMT-5
APP_BASE_URL=https://fdm.freedom1.ru
ADMIN_EMAILS=
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=
SMTP_FROM_NAME=fdm.freedom1.ru
SMTP_USE_TLS=true
LINK_CODE_TTL_MINUTES=10
LINK_CODE_MAX_ATTEMPTS=5
LOG_LEVEL=INFO
~~~

Ограничьте доступ к файлу:

~~~bash
chown root:root /etc/fdm-tgbot.env
chmod 600 /etc/fdm-tgbot.env
~~~

### 4. Запустить контейнер

~~~bash
docker run -d \
  --name freedom-fdm-bot \
  --restart unless-stopped \
  --network freedom-fdm_default \
  --env-file /etc/fdm-tgbot.env \
  freedom-fdm-tgbot:latest
~~~

### 5. Проверить работу

~~~bash
docker ps --filter name=freedom-fdm-bot
docker logs --tail 100 freedom-fdm-bot
~~~

При успешной авторизации Telegram в логах aiogram появляется сообщение вида: Run polling for bot @имя_бота.

Проверка соединения с БД:

~~~bash
docker run --rm \
  --network freedom-fdm_default \
  --env-file /etc/fdm-tgbot.env \
  --entrypoint python \
  freedom-fdm-tgbot:latest \
  -c 'from sqlalchemy import create_engine, text; import os; e=create_engine(os.environ["DATABASE_URL"]); c=e.connect(); print(c.execute(text("select current_database()")).scalar()); c.close()'
~~~

### 6. Обновить бота

~~~bash
docker stop freedom-fdm-bot
docker rm freedom-fdm-bot
docker build -t freedom-fdm-tgbot:latest /opt/fdm-tgbot/app
docker run -d \
  --name freedom-fdm-bot \
  --restart unless-stopped \
  --network freedom-fdm_default \
  --env-file /etc/fdm-tgbot.env \
  freedom-fdm-tgbot:latest
~~~

После обновления проверьте логи. Не удаляйте PostgreSQL volume и не пересоздавайте контейнер базы ради обновления бота.

## Локальная разработка

Требуется Python 3.12.

~~~bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Заполнить .env локальными параметрами
python bot.py
~~~

Для разработки используйте тестовую базу, а не production FDM.

## Структура проекта

- bot.py — Telegram handlers, меню, привязка аккаунта, поиск и планировщик напоминаний.
- db.py — SQLAlchemy engine и модели существующих таблиц FDM плюс Telegram-таблицы.
- config.py — загрузка настроек из окружения.
- requirements.txt — зависимости Python.
- Dockerfile — сборка контейнера.
- .github/workflows/ci.yml — базовая проверка Python-файлов через compileall.

## Диагностика

~~~bash
# Смотреть логи
docker logs -f freedom-fdm-bot

# Перезапустить бота
docker restart freedom-fdm-bot

# Остановить бота
docker stop freedom-fdm-bot

# Проверить состояние
docker inspect freedom-fdm-bot --format 'Status={{.State.Status}} RestartCount={{.RestartCount}}'
~~~

Если Telegram API недоступен из сети сервера, бот не сможет выполнять polling и отправлять сообщения. Проверьте DNS и HTTPS-доступ к https://api.telegram.org как с хоста, так и из Docker-сети.

## Текущие ограничения

- Используется long polling; входящий HTTPS webhook не настроен.
- Бот не создаёт и не редактирует услуги.
- Управление пользователями, типами услуг и самими записями остаётся в веб-интерфейсе.
- Фактическую доставку напоминаний необходимо проверять на привязанном Telegram-аккаунте с включённой подпиской и подходящей датой обслуживания.
- CI workflow выполняет синтаксическую проверку Python; она не заменяет интеграционные тесты с PostgreSQL и Telegram API.

## Безопасность

- Никогда не коммитьте .env, реальные токены, пароли и резервные копии базы.
- Если токен Telegram попал в публичный репозиторий, переписку, скриншот или лог, отзовите его через BotFather и выпустите новый.
- Перед публикацией проверьте всю историю Git, а не только текущие файлы: удалённый из последнего коммита секрет может остаться в предыдущих коммитах.
- В production храните env-файл вне репозитория с минимальными правами доступа.
