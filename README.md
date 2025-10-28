# YouTube Live Chat Giveaway Bot

This project provides a macOS-friendly command-line tool for running keyword-based giveaways on **unlisted** YouTube live streams. It authenticates with the YouTube Live Streaming API (via OAuth 2.0), listens for live chat messages in real time, and keeps track of entries and winners across multiple giveaways during a stream.

## Features
- OAuth 2.0 authorization with secure token storage in the macOS Keychain.
- Supports unlisted streams by using your authenticated YouTube account.
- Keyword or catch-all entry tracking with duplicate prevention.
- Real-time entry display and session-wide winner tracking.
- Automatic redraws when a previous winner is selected again.
- Manual accept/redraw workflow for moderator-controlled giveaways.

## Prerequisites
- macOS with Python 3.8 or later.
- A Google Cloud project with YouTube Data API v3 enabled.
- OAuth 2.0 **Desktop App** credentials (`client_secret.json`).
- Terminal access to run the bot.

## 1. Create and Activate the Virtual Environment
```bash
cd /path/to/youtube-giveaway-bot
python3 -m venv .venv
source .venv/bin/activate
```

## 2. Install Dependencies
```bash
pip install --upgrade pip
pip install -r requirements.txt
```

## 3. Provide OAuth Client Credentials
1. Follow the step-by-step guide in `docs/OAUTH_SETUP.md` to create an OAuth client and download the `client_secret.json` file.
2. Place the downloaded file alongside `giveaway_bot.py` (or specify a custom path with `--client-secret` when running the bot).

## 4. Run the Bot
```bash
python giveaway_bot.py
```

You will be asked for:
1. The unlisted YouTube live stream URL.
2. A keyword to monitor (press Enter to accept any message).

The first run will launch a browser window for OAuth consent. Tokens are then stored in the macOS Keychain and reused automatically.

## Command Reference
Once the bot is running, use these commands:

| Command | Description |
| ------- | ----------- |
| `start` | Begin listening for new chat messages (ignores history). |
| `stop` | Pause message collection without clearing entries. |
| `pick <n>` | Randomly select `n` winner(s) from current entries. |
| `reset` | Clear current giveaway entries and prompt for the next keyword. |
| `winners` | Show all winners recorded during the stream. |
| `entries` | Display the current list of eligible participants. |
| `session-reset` | Clear all entries and winners for a new stream session. |
| `help` | Display in-app help text. |
| `exit` | Quit the application. |

During `pick`, you can manually accept, redraw, or cancel each proposed winner.

## How OAuth Credentials Are Stored
The bot uses the `keyring` library to save tokens in the macOS Keychain (`youtube-giveaway-bot` service). If you need to revoke access, open **Keychain Access** and delete the saved item, or run the bot with a different Google account to replace the stored token.

## Additional Documentation
- `docs/OAUTH_SETUP.md` – OAuth 2.0 configuration walkthrough (with screenshot prompts).
- `docs/TROUBLESHOOTING.md` – Common issues and recovery steps.

## Next Steps
- Create a `docs/screenshots/` folder and add your own screenshots referenced in the OAuth guide.
- Test the bot with a private/unlisted test stream to confirm chat access.

## License
This project is delivered as part of a consulting engagement. Apply a license appropriate for your use case before distribution.
