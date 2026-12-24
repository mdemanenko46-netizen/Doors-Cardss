# Doors Cards

Telegram bot for collecting DOORS character cards.

## Commands
- `/start` — open the menu
- `/doors` — get a card (cooldown: 300 seconds)
- `/inventory` — view cards; duplicates are kept
- `/profile` — view player statistics
- `/timer` — check the next card timer (command cooldown: 360 seconds)
- `/daily` — get a daily card
- `/top` — leaderboard

Buttons are available in the main menu.

## Run locally
1. Use Python 3.11 or newer.
2. Install packages: `pip install -r requirements.txt`
3. Set the environment variable `TELEGRAM_BOT_TOKEN` using the token from BotFather.
4. Run: `python main.py`

Never put the bot token in source code or commit it to GitHub. Configure it as a secret/environment variable on your host.

## Database
SQLite creates `doors_cards.sqlite3` automatically. On a hosting service, use persistent storage and set `DATABASE_PATH` to a file on that storage; otherwise data may disappear after redeploy.

## Hosting
Start command: `python main.py`. Configure `TELEGRAM_BOT_TOKEN` in the service's environment variables.
