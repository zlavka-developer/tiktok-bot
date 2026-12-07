# TikTok без водяного знака + YouTube — Telegram-бот

Отправляешь боту ссылку на TikTok или YouTube — он присылает видео файлом.
TikTok приходит **без водяного знака**.

- Понимает любые ссылки: `vm.tiktok.com/…`, `vt.tiktok.com/…`, `www.tiktok.com/@user/video/…`, ссылку можно вставить посреди текста.
- Если HD-версия влезает в лимит Telegram, присылает её.
- Фото-карусели приходят альбомом, вместе со звуком.
- Если видео больше 50 МБ (это лимит Telegram для ботов), присылает прямую ссылку на файл без водяного знака.
- Работает и в группах: бот отвечает на сообщения со ссылками.
- **YouTube**: Shorts и обычные видео (`youtube.com/shorts/…`, `youtube.com/watch?v=…`, `youtu.be/…`).
  Бот берёт лучшее качество (до 1080p, h264 + aac), которое влезает в 50 МБ. У YouTube нет
  водяного знака, поэтому видео приходит как есть (логотип, который автор вшил в сам ролик,
  убрать нельзя).

## Как это работает

1. Ссылка отправляется в публичный API [tikwm.com](https://www.tikwm.com). Он отдаёт прямую ссылку на ролик **без** водяного знака (`play`/`hdplay`).
2. Если tikwm не ответил, бот пробует [yt-dlp](https://github.com/yt-dlp/yt-dlp) и берёт формат, который не помечен как `watermarked` (предпочитает h264: такие ролики воспроизводятся в Telegram везде).
3. Видео скачивается на сервер бота и отправляется в чат.

YouTube качается через yt-dlp. Ему нужны `deno` и `yt-dlp-ejs`, они ставятся вместе с ним
(`yt-dlp[default,deno]` в `requirements.txt`), а для склейки видео и звука нужен `ffmpeg`
(в Docker-образе он уже есть).

### YouTube и облачные серверы

YouTube часто не пускает облачные хостинги: отвечает «Sign in to confirm you're not a bot».
Поэтому бот по умолчанию ходит в YouTube через клиенты `web_embedded` и `mweb`: с Railway
они проходят чаще остальных, но **не всегда** — YouTube то пускает сервер, то нет. Тогда бот
отвечает, что YouTube включил защиту от ботов, и просит попробовать позже.

Чтобы YouTube работал стабильно, нужен прокси (`YOUTUBE_PROXY`, лучше резидентный) или
cookies аккаунта YouTube (`YOUTUBE_COOKIES`; заведи для этого отдельный аккаунт: YouTube
может заблокировать аккаунт, через который качают).

Видео, которые автор запретил встраивать на другие сайты, через `web_embedded` не скачать.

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
| `YOUTUBE_PLAYER_CLIENT` | `web_embedded,mweb` | Через какие клиенты YouTube качать |
| `YOUTUBE_PROXY` | — | Прокси для YouTube, например `http://user:pass@host:port` |
| `YOUTUBE_COOKIES` | — | Содержимое `cookies.txt` аккаунта YouTube (формат Netscape) |
| `YOUTUBE_FORCE_IPV6` | — | `1` — ходить в YouTube по IPv6 |

## Тесты

```bash
pip install pytest pytest-asyncio
python -m pytest
```

Тесты прогоняют бота целиком на поддельных серверах Telegram и tikwm, а склейку YouTube-видео
проверяют настоящими yt-dlp и ffmpeg на локальных файлах, поэтому интернет для них не нужен.

## Если перестало работать

TikTok и YouTube время от времени меняют внутреннее устройство сайтов. Чаще всего помогает обновить yt-dlp:

```bash
pip install -U yt-dlp
```
