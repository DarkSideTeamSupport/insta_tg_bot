# Instagram Direct + Telegram Bot (установка одной командой в Docker)

Бот выполняет две основные задачи и управляется прямо из Telegram через интерактивную админ-панель:
1. **Мониторинг Instagram Direct:** отслеживает входящие Reels, фото и альбомы (карусели), скачивает их и публикует в Telegram-канал с аккуратным логом (отправитель, кликабельная ссылка вида **Instagram**, вес файла).
2. **Скачивание по ссылкам в Telegram (канал и личка админов):** принимает ссылки на Instagram (Reels/фото/альбомы), YouTube Shorts и видео YouTube, скачивает и публикует в канал с оформленной ссылкой (**YouTube**, **Instagram**, **TikTok**, **VK** и т.д. вместо сырых URL).
3. **Интерактивная админ-панель (`/start` / `/admin`):** переключение всех настроек без перезапуска бота (пауза и интервалы Direct, типы контента, площадки, качество видео, стратегия для файлов >50 МБ, состав лога, последние публикации и управление админами).

---

## Быстрая установка одной командой в Docker (VPS / Ubuntu / Debian)

### Вариант 1 — из архива (на сервере)
Загрузите архив `insta_tg_bot.zip` на сервер и выполните одну команду:
```bash
unzip -o insta_tg_bot.zip && cd insta_tg_bot && bash install.sh
```

### Вариант 2 — с GitHub (если выложили проект в репозиторий)
```bash
git clone https://github.com/DarkSideTeamSupport/insta_tg_bot.git && cd insta_tg_bot && bash install.sh
```

**Что сделает `install.sh` автоматически:**
1. Проверит наличие Docker (и сам установит его, если сервер чистый).
2. Задаст 4 вопроса (`TG_BOT_TOKEN`, `TG_CHANNEL_ID`, `TG_ADMIN_IDS`, режим Instagram) и сам создаст `.env`. *(Если вы уже положили готовый `.env` в папку — пропустит вопросы.)*
3. Соберёт образ со встроенным `ffmpeg` и запустит бота в фоне (`restart: unless-stopped`).

### Установка в Docker на Windows (Docker Desktop)
Распакуйте архив и выполните в PowerShell внутри папки `insta_tg_bot`:
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

### Основные команды управления Docker
```bash
docker compose logs -f      # смотреть логи в реальном времени
docker compose restart      # перезапустить бота (например, после правки .env)
docker compose down         # остановить бота
docker compose up -d --build # пересобрать после обновления кода
```

---

## Подготовка данных перед запуском

1. **Токен бота (`TG_BOT_TOKEN`):** создайте бота через **@BotFather** (`/newbot`).
2. **ID канала (`TG_CHANNEL_ID`):** добавьте бота в канал как **администратора** (с правом публикации), затем перешлите любой пост из канала в **@getmyid_bot** и скопируйте число вида `-1001234567890` (с одним минусом).
3. **ID админа (`TG_ADMIN_IDS`):** отправьте `/start` боту **@getmyid_bot** и скопируйте ваш числовой ID.
4. **Instagram (`IG_SESSION_ID` — рекомендуется):** войдите на `instagram.com` в браузере → **F12** → **Application (Приложение)** → **Cookies** → `https://www.instagram.com` → скопируйте значение **Value** у строки `sessionid`.

---

## Интерфейс бота и админ-панель

Откройте чат с ботом и отправьте `/start` или `/admin`:
- **📊 Статус и статистика** — режим Instagram, интервал Direct, качество видео, режим >50 МБ и счётчик публикаций.
- **📥 Instagram Direct** — пауза/запуск мониторинга, включение Reels / Фото / Альбомов, пресеты интервала опроса (`10–30`, `15–60`, `30–120`, `60–180` сек).
- **🔗 Ссылки и площадки** — тумблеры Instagram / YouTube Shorts / YouTube видео и смена качества (`720p` / `1080p` / `Макс.`).
- **⚙️ Оформление и файлы** — предпросмотр подписи, тумблеры полей лога и выбор режима для файлов >50 МБ (`Сжатие ffmpeg` / `Local API` / `Только ссылка`).
- **📜 Последние логи** — последние 10 публикаций со временем, отправителем и кликабельной ссылкой.
- **👥 Админы** — добавление и удаление админов по Telegram ID прямо из бота.

### Оформление ссылок в канале
Вместо длинного URL в подписи публикуется аккуратная кликабельная ссылка:

> **Отправитель:** @username  
> **Ссылка:** [YouTube](https://www.youtube.com/shorts/zxCP1O-vH1A)  
> **Вес:** 6.40 МБ

---

## Локальный запуск без Docker (Windows PowerShell)

Если нужно протестировать без Docker (требуются Python 3.10+ и `ffmpeg`):
```powershell
Copy-Item .env.example .env
notepad .env
python -m venv venv
.\venv\Scripts\pip install -r requirements.txt
.\venv\Scripts\python main.py
```

---

## Расширенные опции на VPS

- **Прокси для Instagram:** если на VPS используется `IG_MODE=instagrapi`, добавьте резидентский/мобильный прокси в `.env` (`IG_PROXY=http://user:pass@ip:port`) и выполните `docker compose restart`.
- **Файлы до 2 ГБ без сжатия:** раскомментируйте сервис `telegram-bot-api` в `docker-compose.yml` (указав `TELEGRAM_API_ID` и `TELEGRAM_API_HASH` с `my.telegram.org`), в `.env` задайте `TG_LOCAL_BOT_API_URL=http://telegram-bot-api:8081` и `TG_LARGE_FILE_MODE=local_api`, затем `docker compose up -d`.
- **Официальный Instagram Webhook:** укажите `IG_MODE=webhook`, `IG_WEBHOOK_VERIFY_TOKEN` и `IG_APP_SECRET` (App Secret Meta, им проверяется `X-Hub-Signature-256`). Затем откройте порт `8080` в `docker-compose.yml`, проксируйте HTTPS на `http://127.0.0.1:8080/webhook/instagram` и перезапустите контейнер. Без секрета сервер не стартует, POST без подписи отклоняется.
