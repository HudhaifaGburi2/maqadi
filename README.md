# مقاضي · Maqadi

A private family shopping list inside Telegram. One person sends a voice note or a message; it
becomes a list, and someone else buys it.

- Link by QR code. The owner confirms every person.
- Voice notes and typed text become items, with quantities and shop sections.
- "I'm at the shop, do you need anything?" asks the whole house at once.
- Grouped notifications, quiet hours, urgent items.
- A list screen inside Telegram that keeps working without signal, also installable as a PWA.

## Start the bot

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy its token.
2. Copy `.env.example` to `.env` and fill it in. In Coolify, enter the same names as environment
   variables, and choose `compose.yaml`.
3. Run `docker compose up -d --build`.
4. Send `/start` to the bot. It replies with your Telegram ID. Put it in `OWNER_IDS` and restart.
5. Send `/start` again, create the family, and tap «إضافة فرد».

It works without a domain at this point. For the full list screen, point a domain at the `app`
service (port 8000, HTTPS), set `PUBLIC_URL` and `WEBHOOK_SECRET`, and restart.

## Privacy and security

- Row-level security in PostgreSQL separates families, even if the application has a mistake.
- Item names are encrypted (AES-GCM) with `DATA_KEY`, which is not in the database.
- Audio and transcripts are never saved. Audio exists only in memory while it is transcribed.
- `REQUIRE_ZERO_RETENTION=true` lets OpenRouter use only services that keep nothing. If ElevenLabs is
  refused under that rule, the backup model is used, and the worker log says so.
- This is not end-to-end encryption: the server and the AI services process the content.

## Backups

`scripts/backup.sh` saves the database and `scripts/restore.sh FILE` restores it. Store `DATA_KEY`
separately from the backups.

## Development

```sh
pip install -e ".[dev]"
export TEST_ADMIN_DATABASE_URL=postgresql://postgres@127.0.0.1:5433/postgres  # disposable server
pytest
cd web && npm ci && npm run build
```

| File | What it does |
|---|---|
| `maqadi/migrations/` | Tables, row-level security, linking rules |
| `maqadi/bot.py` | Telegram conversations |
| `maqadi/shopping.py` | "Do you need anything?" |
| `maqadi/ai.py` | OpenRouter: voice to text, text to items |
| `maqadi/worker.py` | Message queue, notifications, clean-up |
| `maqadi/api.py` | Webhook and list screen API |
| `web/` | Vue list screen |

Copyright © 2026. All rights reserved.
