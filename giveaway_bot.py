#!/usr/bin/env python3
"""YouTube Live Chat Giveaway Bot.

This script monitors a YouTube live chat (including unlisted streams) and runs
keyword-based giveaways with OAuth 2.0 authentication. Credentials are stored
securely in the macOS Keychain via the `keyring` library after the initial OAuth
consent.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence
from urllib.parse import parse_qs, urlparse

# The google-api-core library expects `importlib.metadata.packages_distributions`
# which only exists natively on Python 3.10+. On older runtimes we shim it using
# the importlib-metadata backport to avoid noisy warnings.
try:
    from importlib import metadata as _stdlib_metadata
except ImportError:  # pragma: no cover
    _stdlib_metadata = None

try:
    import importlib_metadata as _backport_metadata  # type: ignore
except ImportError:  # pragma: no cover
    _backport_metadata = None
else:
    if _stdlib_metadata is None:
        sys.modules.setdefault("importlib.metadata", _backport_metadata)
    elif not hasattr(_stdlib_metadata, "packages_distributions"):
        _stdlib_metadata.packages_distributions = (
            _backport_metadata.packages_distributions
        )

import keyring
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

DEFAULT_CLIENT_SECRET = Path(__file__).with_name("client_secret.json")
KEYRING_SERVICE = "youtube-giveaway-bot"
KEYRING_ACCOUNT = "stored-oauth-creds"


class CredentialStore:
    """Persist OAuth credentials in the macOS Keychain via keyring."""

    def __init__(self, service_name: str, account_name: str, scopes: Sequence[str]):
        self.service_name = service_name
        self.account_name = account_name
        self.scopes = list(scopes)

    def load(self) -> Optional[Credentials]:
        payload = keyring.get_password(self.service_name, self.account_name)
        if not payload:
            return None
        data = json.loads(payload)
        creds = Credentials.from_authorized_user_info(data, scopes=self.scopes)
        return creds

    def save(self, creds: Credentials) -> None:
        payload = json.dumps(
            {
                "token": creds.token,
                "refresh_token": creds.refresh_token,
                "token_uri": creds.token_uri,
                "client_id": creds.client_id,
                "client_secret": creds.client_secret,
                "scopes": creds.scopes,
            }
        )
        keyring.set_password(self.service_name, self.account_name, payload)

    def clear(self) -> None:
        try:
            keyring.delete_password(self.service_name, self.account_name)
        except keyring.errors.PasswordDeleteError:
            pass


def build_youtube_service(client_secret: Path, storage: CredentialStore):
    creds = storage.load()
    if not creds:
        if not client_secret.exists():
            raise FileNotFoundError(
                f"Client secret file not found at {client_secret}. "
                "Download OAuth client credentials from Google Cloud Console "
                "and place them at this path."
            )
        flow = InstalledAppFlow.from_client_secrets_file(
            client_secret, scopes=SCOPES
        )
        creds = flow.run_local_server(
            open_browser=True,
            prompt="consent",
            port=0,  # Use an ephemeral port to avoid conflicts with other services.
        )
        storage.save(creds)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        storage.save(creds)
    return build("youtube", "v3", credentials=creds)


def extract_video_id(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname in {"youtu.be"}:
        video_id = parsed.path.lstrip("/")
    else:
        query = parse_qs(parsed.query)
        video_id = query.get("v", [None])[0]
    if not video_id:
        raise ValueError("Unable to parse video ID from URL.")
    return video_id


def get_live_chat_id(youtube, video_id: str) -> str:
    response = (
        youtube.videos()
        .list(part="liveStreamingDetails", id=video_id)
        .execute()
    )
    items = response.get("items", [])
    if not items:
        raise RuntimeError("Video not found or access denied.")
    details = items[0].get("liveStreamingDetails", {})
    live_chat_id = details.get("activeLiveChatId")
    if not live_chat_id:
        raise RuntimeError(
            "This video does not have an active live chat. "
            "Make sure the stream is live and chat is enabled."
        )
    return live_chat_id


def normalize_author(author_details: Dict) -> str:
    handle = author_details.get("channelHandle")
    if handle:
        return f"@{handle.lstrip('@')}"
    return author_details.get("displayName") or author_details.get("channelId")


def iso8601_to_local(iso_value: str) -> datetime:
    if iso_value.endswith("Z"):
        iso_value = iso_value[:-1] + "+00:00"
    return datetime.fromisoformat(iso_value)


@dataclass
class ChatMessage:
    channel_id: str
    display_name: str
    handle: str
    message_text: str
    published_at: datetime

    def formatted_identity(self) -> str:
        handle = self.handle or self.display_name
        return f"{self.display_name} ({handle})"


@dataclass
class WinnerRecord:
    channel_id: str
    display_name: str
    handle: str
    giveaway_number: int
    awarded_at: datetime = field(default_factory=datetime.utcnow)


class ChatListener(threading.Thread):
    def __init__(
        self,
        youtube,
        live_chat_id: str,
        message_callback: Callable[[ChatMessage], None],
        error_callback: Callable[[str], None],
    ):
        super().__init__(daemon=True)
        self.youtube = youtube
        self.live_chat_id = live_chat_id
        self._message_callback = message_callback
        self._error_callback = error_callback
        self._stop_event = threading.Event()
        self._page_token: Optional[str] = None
        self._poll_interval = 2.0
        self._primed = False

    def stop(self):
        self._stop_event.set()

    def prime(self):
        response = (
            self.youtube.liveChatMessages()
            .list(
                liveChatId=self.live_chat_id,
                part="id",
            )
            .execute()
        )
        self._page_token = response.get("nextPageToken")
        self._poll_interval = response.get("pollingIntervalMillis", 2000) / 1000
        self._primed = True

    def run(self):
        if not self._primed:
            self.prime()
        while not self._stop_event.is_set():
            try:
                request = (
                    self.youtube.liveChatMessages()
                    .list(
                        liveChatId=self.live_chat_id,
                        part="id,snippet,authorDetails",
                        pageToken=self._page_token,
                    )
                )
                response = request.execute()
            except HttpError as exc:
                self._error_callback(f"API error: {exc}")
                time.sleep(self._poll_interval)
                continue
            self._page_token = response.get("nextPageToken")
            self._poll_interval = response.get("pollingIntervalMillis", 2000) / 1000
            for item in response.get("items", []):
                author = item["authorDetails"]
                snippet = item["snippet"]
                message = ChatMessage(
                    channel_id=author.get("channelId"),
                    display_name=author.get("displayName", "Unknown user"),
                    handle=normalize_author(author),
                    message_text=snippet.get("displayMessage", ""),
                    published_at=iso8601_to_local(snippet.get("publishedAt")),
                )
                self._message_callback(message)
            if self._stop_event.wait(self._poll_interval):
                break


class GiveawayManager:
    def __init__(self, youtube, live_chat_id: str):
        self.youtube = youtube
        self.live_chat_id = live_chat_id
        self.entries: Dict[str, ChatMessage] = {}
        self.session_winners: List[WinnerRecord] = []
        self.listener: Optional[ChatListener] = None
        self.listener_active = False
        self.keyword: Optional[str] = None
        self.keyword_pattern: Optional[re.Pattern] = None
        self.giveaway_number = 1
        self._lock = threading.Lock()

    def configure_keyword(self, keyword: str):
        self.keyword = keyword.strip()
        if self.keyword:
            escaped = re.escape(self.keyword)
            self.keyword_pattern = re.compile(escaped, re.IGNORECASE)
        else:
            self.keyword_pattern = None

    def start_listener(self):
        with self._lock:
            if self.listener_active:
                print("Listener is already running.")
                return
            self.listener_active = True
        self.listener = ChatListener(
            self.youtube,
            self.live_chat_id,
            self._handle_message,
            self._handle_error,
        )
        self.listener.start()
        if self.keyword:
            print(f'Listening for entries containing "{self.keyword}"...')
        else:
            print("Listening for ANY chat message...")

    def stop_listener(self):
        listener = None
        with self._lock:
            listener = self.listener
            self.listener = None
            self.listener_active = False
        if listener:
            listener.stop()
            listener.join(timeout=3.0)

    def session_reset(self):
        with self._lock:
            self.entries.clear()
            self.session_winners.clear()
            self.giveaway_number = 1

    def _handle_message(self, message: ChatMessage):
        with self._lock:
            if not self.listener_active:
                return
            if self.keyword_pattern and not self.keyword_pattern.search(
                message.message_text
            ):
                return
            if message.channel_id in self.entries:
                duplicate_message = (
                    f"✗ Duplicate: {message.display_name} ({message.handle}) "
                    f'- "{message.message_text}" [already entered]'
                )
                print(duplicate_message)
                return
            self.entries[message.channel_id] = message
            count = len(self.entries)
        print(
            f"✓ Entry #{count}: {message.display_name} ({message.handle}) "
            f'- "{message.message_text}"'
        )
        print(f"Total unique participants: {count}")

    def _handle_error(self, message: str):
        print(f"[API] {message}")

    def pick_winners(self, quantity: int):
        if quantity <= 0:
            print("Specify a positive number of winners.")
            return
        with self._lock:
            if not self.entries:
                print("No entries yet. Start monitoring and wait for participants.")
                return
            pool = list(self.entries.values())
            already = {winner.channel_id for winner in self.session_winners}
            giveaway_number = self.giveaway_number
        if not pool:
            print("No entries yet. Start monitoring and wait for participants.")
            return
        random.shuffle(pool)
        winners_selected = 0
        seen_this_draw: set[str] = set()
        for candidate in pool:
            if winners_selected >= quantity:
                break
            if candidate.channel_id in seen_this_draw:
                continue
            seen_this_draw.add(candidate.channel_id)
            if candidate.channel_id in already:
                print(
                    f"⚠ Selected {candidate.display_name} ({candidate.handle}) "
                    "but already won in this session - redrawing..."
                )
                continue
            decision = self._confirm_winner(candidate)
            if decision == "accept":
                with self._lock:
                    self.session_winners.append(
                        WinnerRecord(
                            channel_id=candidate.channel_id,
                            display_name=candidate.display_name,
                            handle=candidate.handle,
                            giveaway_number=giveaway_number,
                        )
                    )
                    already.add(candidate.channel_id)
                winners_selected += 1
                print(
                    f"! WINNER: {candidate.display_name} ({candidate.handle})   "
                    "[Added to session winners list]"
                )
            elif decision == "cancel":
                print("Winner selection cancelled.")
                break
            else:
                print("Manual redraw requested.")
                continue
        if winners_selected < quantity:
            remaining = quantity - winners_selected
            print(
                f"Could not select {remaining} additional winner(s). "
                "Ensure there are enough eligible participants."
            )

    def _confirm_winner(self, candidate: ChatMessage) -> str:
        while True:
            choice = (
                input(
                    f"Accept {candidate.display_name} ({candidate.handle}) "
                    'as winner? [Y]es/[R]edraw/[C]ancel: '
                )
                .strip()
                .lower()
            )
            if choice in {"y", "yes", ""}:
                return "accept"
            if choice in {"r", "redraw"}:
                return "redraw"
            if choice in {"c", "cancel"}:
                return "cancel"
            print("Please enter Y, R, or C.")

    def print_winners(self):
        with self._lock:
            winners_snapshot = list(self.session_winners)
        if not winners_snapshot:
            print("No winners recorded yet.")
            return
        print(f"Session Winners ({len(winners_snapshot)}):")
        for idx, winner in enumerate(winners_snapshot, start=1):
            print(
                f"{idx}. {winner.display_name} ({winner.handle}) "
                f"- Giveaway #{winner.giveaway_number}"
            )

    def print_entries(self):
        with self._lock:
            entries_snapshot = list(self.entries.values())
        if not entries_snapshot:
            print("No entries captured yet.")
            return
        print(f"Current Entries ({len(entries_snapshot)}):")
        for entry in entries_snapshot:
            print(
                f"- {entry.display_name} ({entry.handle}) "
                f'- "{entry.message_text}"'
            )

    def run(self):
        self._prompt_keyword()
        commands = {
            "start",
            "stop",
            "pick",
            "reset",
            "entries",
            "winners",
            "session-reset",
            "help",
            "exit",
        }
        while True:
            try:
                raw = input("> ").strip()
            except (KeyboardInterrupt, EOFError):
                print("\nExiting…")
                self.stop_listener()
                break
            if not raw:
                continue
            parts = raw.split()
            command = parts[0].lower()
            args = parts[1:]
            if command not in commands:
                print("Unknown command. Type 'help' for available commands.")
                continue
            if command == "help":
                self._print_help()
            elif command == "start":
                self.start_listener()
            elif command == "stop":
                self.stop_listener()
                print("Monitoring paused. Use 'start' to resume.")
            elif command == "pick":
                if not args:
                    print("Usage: pick <number_of_winners>")
                    continue
                try:
                    count = int(args[0])
                except ValueError:
                    print("Please provide a numeric winner count.")
                    continue
                self.pick_winners(count)
            elif command == "reset":
                self._execute_reset()
            elif command == "session-reset":
                self.stop_listener()
                self.session_reset()
                print("All session data cleared. Ready for new stream.")
                self._prompt_keyword()
            elif command == "entries":
                self.print_entries()
            elif command == "winners":
                self.print_winners()
            elif command == "exit":
                self.stop_listener()
                break

    def _prompt_keyword(self):
        print(f"--- GIVEAWAY #{self.giveaway_number} ---")
        keyword = input(
            "Enter keyword to monitor (or press Enter for any message): "
        )
        self.configure_keyword(keyword)
        print("Ready. Type 'start' to begin monitoring chat.")

    def _execute_reset(self):
        self.stop_listener()
        with self._lock:
            self.entries.clear()
            self.giveaway_number += 1
            session_winner_count = len(self.session_winners)
        print(
            "Current giveaway cleared. Session winners: "
            f"{session_winner_count}"
        )
        self._prompt_keyword()

    def _print_help(self):
        print(
            "Commands:\n"
            "  start           Begin listening for chat messages\n"
            "  stop            Pause listening without clearing entries\n"
            "  pick <number>   Select winner(s) from current entries\n"
            "  reset           Clear entries and configure the next giveaway\n"
            "  entries         Show current eligible participants\n"
            "  winners         Show all winners from this session\n"
            "  session-reset   Clear winners and entries for a fresh session\n"
            "  help            Display this help message\n"
            "  exit            Quit the application\n"
        )


def main():
    parser = argparse.ArgumentParser(
        description="YouTube Live Chat Giveaway Bot"
    )
    parser.add_argument(
        "--client-secret",
        dest="client_secret",
        default=str(DEFAULT_CLIENT_SECRET),
        help="Path to OAuth 2.0 client_secret.json downloaded from Google Cloud.",
    )
    args = parser.parse_args()

    storage = CredentialStore(KEYRING_SERVICE, KEYRING_ACCOUNT, SCOPES)
    youtube = build_youtube_service(Path(args.client_secret), storage)

    print("YouTube Giveaway Bot")
    print("====================")
    while True:
        video_url = input("Enter unlisted video URL: ").strip()
        if not video_url:
            continue
        try:
            video_id = extract_video_id(video_url)
            live_chat_id = get_live_chat_id(youtube, video_id)
        except (ValueError, RuntimeError, HttpError) as exc:
            print(f"Error: {exc}")
            retry = input("Try another URL? [Y/n]: ").strip().lower()
            if retry in {"n", "no"}:
                sys.exit(1)
            continue
        break

    manager = GiveawayManager(youtube, live_chat_id)
    manager.run()
    print("Goodbye!")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nGoodbye!")
