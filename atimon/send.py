"""Отправка сообщений: MAX, Telegram или печать в консоль.

MAX Bot API: https://dev.max.ru/docs-api
  POST https://platform-api.max.ru/messages?chat_id=<id>
  тело {"text": "...", "format": "markdown"}, токен в заголовке Authorization.
Секреты берутся из окружения или файла .env, в репозиторий не попадают.
"""
from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.error
import urllib.request

MAX_API = "https://platform-api.max.ru"


class SendError(Exception):
    pass


def load_env(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


def _post(url: str, body: dict, headers: dict | None = None) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise SendError(f"HTTP {e.code}: {detail}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SendError(f"нет связи: {e}") from e


def _get(url: str, headers: dict) -> dict:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def md_to_tg_html(text: str) -> str:
    s = html.escape(text, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
    return s


class Sender:
    # MAX и Telegram принимают не больше пары сообщений в секунду в чат.
    GAP = 0.6

    def __init__(self, channel: str):
        self.channel = channel
        self._last = 0.0
        if channel == "max":
            self.token = os.environ.get("MAX_BOT_TOKEN")
            self.chat = os.environ.get("MAX_CHAT_ID")
            if not self.token or not self.chat:
                raise SendError("нет MAX_BOT_TOKEN или MAX_CHAT_ID в .env")
        elif channel == "telegram":
            self.token = os.environ.get("TG_BOT_TOKEN")
            self.chat = os.environ.get("TG_CHAT_ID")
            if not self.token or not self.chat:
                raise SendError("нет TG_BOT_TOKEN или TG_CHAT_ID в .env")
        elif channel != "console":
            raise SendError(f"неизвестный канал {channel}")

    def send(self, text: str) -> None:
        pause = self._last + self.GAP - time.monotonic()
        if pause > 0:
            time.sleep(pause)
        self._last = time.monotonic()
        if self.channel == "console":
            print("\n" + text + "\n" + "-" * 40, flush=True)
        elif self.channel == "max":
            _post(f"{MAX_API}/messages?chat_id={self.chat}",
                  {"text": text, "format": "markdown"},
                  {"Authorization": self.token})
        else:
            _post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                  {"chat_id": self.chat, "text": md_to_tg_html(text),
                   "parse_mode": "HTML", "disable_web_page_preview": True})


def max_chats() -> list[dict]:
    """Группы, куда бота добавили: события bot_added из ленты бота.

    Списка чатов у MAX Bot API нет (/chats отвечает 404), поэтому id
    группы берём из события «бота добавили в чат». MAX отдаёт событие
    один раз: после первого чтения его в ленте уже нет.
    """
    d = _get(f"{MAX_API}/updates?limit=100&timeout=0",
             {"Authorization": os.environ["MAX_BOT_TOKEN"]})
    out = {}
    for u in d.get("updates", []):
        if u.get("update_type") == "bot_added":
            out[u["chat_id"]] = {"chat_id": u["chat_id"],
                                 "type": "группа",
                                 "title": "добавил " + (u.get("user") or {}).get("name", "?")}
    return list(out.values())
