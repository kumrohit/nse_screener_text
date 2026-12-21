"""A small Telegram Bot API client (2026-12-18).

Plain HTTPS with `requests` (already a dependency): long polling with
getUpdates, so the bot only ever makes outgoing connections; no webhook,
no open port, nothing on your machine reachable from the internet.

Only what the screener's bot needs: send text (HTML), photos and inline
buttons, answer button presses, and back off when Telegram says to
(HTTP 429 with retry_after). Tests use `FakeTelegram` (tests/) with the
same method names.
"""
from __future__ import annotations

import json
import time

API = "https://api.telegram.org"
MAX_TEXT = 4096                 # Telegram's limit per message
MAX_CAPTION = 1024


class TelegramError(RuntimeError):
    pass


class Telegram:
    def __init__(self, token: str, session=None, timeout: int = 60):
        import requests
        if not token or ":" not in token:
            raise TelegramError("that doesn't look like a bot token "
                                "(BotFather gives '123456:ABC...')")
        self.base = f"{API}/bot{token}"
        self._token = token
        self.s = session or requests.Session()
        self.timeout = timeout

    # ------------------------------------------------------------ core
    def call(self, method: str, data: dict | None = None, files=None,
             timeout: int | None = None) -> object:
        import requests
        for attempt in range(4):
            try:
                resp = self.s.post(f"{self.base}/{method}", data=data, files=files,
                                   timeout=timeout or self.timeout)
            except requests.RequestException as exc:
                # requests puts the full URL, token included, in its messages:
                # never let that reach a log
                raise TelegramError(f"{method}: {self.redact(str(exc))}") from None
            try:
                body = resp.json()
            except ValueError:
                raise TelegramError(f"{method}: HTTP {resp.status_code}") from None
            if body.get("ok"):
                return body.get("result")
            retry = (body.get("parameters") or {}).get("retry_after")
            if resp.status_code == 429 and retry is not None and attempt < 3:
                time.sleep(min(float(retry), 30))
                continue
            raise TelegramError(f"{method}: {body.get('description', resp.status_code)}")
        raise TelegramError(f"{method}: rate limited")

    def redact(self, text: str) -> str:
        return text.replace(self._token, "<token>") if self._token else text

    def get_me(self) -> dict:
        return self.call("getMe")

    def get_updates(self, offset: int | None, poll_seconds: int = 50) -> list[dict]:
        data = {"timeout": poll_seconds,
                "allowed_updates": json.dumps(["message", "callback_query"])}
        if offset is not None:
            data["offset"] = offset
        return self.call("getUpdates", data, timeout=poll_seconds + 15) or []

    # ------------------------------------------------------------ sending
    def send_text(self, chat_id, text: str, buttons=None, silent: bool = False) -> dict:
        """HTML text; anything over Telegram's 4,096 characters is split
        on line breaks, and buttons go on the last part."""
        parts = split_text(text)
        result = None
        for k, part in enumerate(parts):
            data = {"chat_id": chat_id, "text": part, "parse_mode": "HTML",
                    "disable_web_page_preview": "true",
                    "disable_notification": "true" if silent else "false"}
            if buttons and k == len(parts) - 1:
                data["reply_markup"] = json.dumps(keyboard(buttons))
            result = self.call("sendMessage", data)
        return result

    def send_photo(self, chat_id, png: bytes, caption: str = "", buttons=None,
                   silent: bool = False) -> dict:
        data = {"chat_id": chat_id, "caption": caption[:MAX_CAPTION],
                "parse_mode": "HTML",
                "disable_notification": "true" if silent else "false"}
        if buttons:
            data["reply_markup"] = json.dumps(keyboard(buttons))
        return self.call("sendPhoto", data, files={"photo": ("chart.png", png, "image/png")})

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id,
                                          "text": text[:200]})

    def set_commands(self, commands: list[tuple[str, str]]) -> None:
        self.call("setMyCommands", {"commands": json.dumps(
            [{"command": c, "description": d[:256]} for c, d in commands])})


def keyboard(buttons) -> dict:
    """[[(label, callback_data | https-url), ...], ...] -> inline keyboard. A single
    flat row is accepted too. callback_data is capped at 64 bytes by
    Telegram, so it's checked here rather than failing at send time."""
    rows = buttons if buttons and isinstance(buttons[0], list) else [buttons]
    out = []
    for row in rows:
        r = []
        for label, data in row:
            if data.startswith("https://"):          # a link, not a callback
                r.append({"text": label, "url": data})
                continue
            if len(data.encode()) > 64:
                raise TelegramError(f"button data too long: {data!r}")
            r.append({"text": label, "callback_data": data})
        out.append(r)
    return {"inline_keyboard": out}


def split_text(text: str, limit: int = MAX_TEXT) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:              # one huge line: hard split
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts
