# TikTok без водяного знака — Telegram-бот

Отправляешь боту ссылку на TikTok — он присылает видео **без водяного знака**.

- Понимает любые ссылки: `vm.tiktok.com/…`, `vt.tiktok.com/…`, `www.tiktok.com/@user/video/…`, ссылку можно вставить посреди текста.
- Если HD-версия влезает в лимит Telegram, присылает её.
- Фото-карусели приходят альбомом, вместе со звуком.
- Если видео больше 50 МБ (это лимит Telegram для ботов), присылает прямую ссылку на файл без водяного знака.
- Работает и в группах: бот отвечает на сообщения со ссылками TikTok.

## Как это работает

1. Ссылка отправляется в публичный API [tikwm.com](https://www.tikwm.com). Он отдаёт прямую ссылку на ролик **без** водяного знака (`play`/`hdplay`).
2. Если tikwm не ответил, бот пробует [yt-dlp](https://github.com/yt-dlp/yt-dlp) и берёт формат, который не помечен как `watermarked` (предпочитает h264: такие ролики воспроизводятся в Telegram везде).
3. Видео скачивается на сервер бота и отправляется в чат.

## Запуск

### 1. Получи токен бота

Напиши [@BotFather](https://t.me/BotFather) → `/newbot` → придумай имя → скопируй токен.

### 2a. Запуск через Python (3.10+)

```bash
git clone <этот репозиторий>
cd tiktok-bot
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env             # и вставь свой токен в BOT_TOKEN
python bot.py
```

### 2b. Запуск через Docker

```bash
docker build -t tiktok-bot .
docker run -d --restart=always --name tiktok-bot -e BOT_TOKEN=твой_токен tiktok-bot
```

После запуска открой своего бота в Telegram, нажми **Start** и отправь ссылку.

## Настройки (`.env`)

| Переменная | По умолчанию | Описание |
|---|---|---|
| `BOT_TOKEN` | — | Токен от @BotFather (обязательно) |
| `MAX_FILE_MB` | `50` | Максимальный размер видео для отправки |
| `MAX_PARALLEL_DOWNLOADS` | `4` | Сколько видео качать одновременно |
| `TELEGRAM_API_URL` | — | Адрес своего [telegram-bot-api](https://github.com/tdlib/telegram-bot-api) сервера; с ним лимит до 2000 МБ |
| `LOG_LEVEL` | `INFO` | Уровень логов |

## Тесты

```bash
pip install pytest pytest-asyncio
python -m pytest
```

Тесты прогоняют бота целиком на поддельных серверах Telegram и tikwm, поэтому интернет для них не нужен.

## Если перестало работать

TikTok время от времени меняет внутреннее устройство сайта. Чаще всего помогает обновить yt-dlp:

```bash
pip install -U yt-dlp
```
