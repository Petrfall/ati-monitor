"""Чтение открытых данных раздела «Тендеры» ATI.SU.

Страница ati.su/tenders собирает список в браузере из открытого API
(найдено в скрипте страницы _app-*.js). Его и читаем, теми же запросами,
что делает сайт для гостя без входа:

  POST /gw/tenders/public/v1/tenders/search      список тендеров
  GET  /gw/tenders/public/v2/dictionaries        справочники (кузова, грузы)
  POST /gw/gis-dict/public/v1/geo/{cities,regions,countries}/by-ids

Все запросы идут через один ограничитель — «ведро жетонов»: жетон
прибывает раз в `min_interval` секунд, в запасе не больше `burst`.
В среднем это не больше одного запроса в минуту, но три справочных
запроса подряд (новый город в маршруте) не задерживают сообщение на три
минуты. Защиты от ботов у API нет, ничего не обходим.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("source")

BASE = "https://ati.su/gw"
HEADERS = {
    "User-Agent": "ati-tender-monitor/1.0 (test assignment; 1 req/min)",
    "Content-Type": "application/json",
    "Accept": "application/json",
    # Сайт сам шлёт этот заголовок; без него API тоже отвечает,
    # оставляем, чтобы запрос не отличался от запроса страницы.
    "X-Client-Name": "tenders-search-ssr",
}

# Статусы тендера (из фильтра на странице): 1 анонс, 2 идёт, 3 завершён,
# 4 отменён.
ACTIVE = ["1", "2"]
CLOSED = ["3", "4"]
PAGE = 100


class SourceError(Exception):
    """Биржа недоступна или ответила не тем."""


class Source:
    def __init__(self, min_interval: float = 60.0, burst: int = 3):
        self.min_interval = min_interval
        self.burst = burst
        self._tokens = 1.0          # после старта — один запрос сразу
        self._at = time.monotonic()
        self.calls = 0

    def _wait(self) -> None:
        now = time.monotonic()
        self._tokens = min(self.burst,
                           self._tokens + (now - self._at) / self.min_interval)
        self._at = now
        if self._tokens < 1:
            pause = (1 - self._tokens) * self.min_interval
            time.sleep(pause)
            self._at = time.monotonic()
            self._tokens = 1.0
        self._tokens -= 1
        self.calls += 1

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        self._wait()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method,
                                     headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise SourceError(f"HTTP {e.code} на {path}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise SourceError(f"нет связи с ati.su ({e})") from e
        except json.JSONDecodeError as e:
            raise SourceError(f"ответ {path} не JSON") from e

    def search_page(self, statuses: list[str] | None, skip: int = 0,
                    take: int = PAGE, tender_id: int | None = None) -> dict:
        body: dict = {"order_by": 0, "take": take, "skip": skip,
                      "tender_statuses": statuses}
        if tender_id is not None:
            body["tender_id"] = str(tender_id)
        d = self._call("POST", "/tenders/public/v1/tenders/search", body)
        if "tenders" not in d or "count" not in d:
            raise SourceError("в ответе поиска нет tenders/count")
        return d

    def active(self) -> list[dict]:
        """Все активные и анонсированные тендеры целиком.

        Их немного (на 17.12.2026 — 85), обычно хватает одной страницы.
        Список берётся полностью, поэтому новый тендер не теряется, даже
        если за минуту их появилось несколько.
        """
        out: list[dict] = []
        skip = 0
        while True:
            d = self.search_page(ACTIVE, skip)
            out += [x["tender"] for x in d["tenders"]]
            skip += PAGE
            if skip >= d["count"] or not d["tenders"]:
                break
        if len(out) < d["count"]:
            raise SourceError(f"получено {len(out)} из {d['count']}")
        return out

    def by_id(self, tender_id: int) -> dict | None:
        """Тендер с любым статусом: нужен, когда он пропал из активных."""
        d = self.search_page(None, take=5, tender_id=tender_id)
        for x in d["tenders"]:
            if x["tender"]["id"] == tender_id:
                return x["tender"]
        return None

    def dictionaries(self) -> dict:
        return self._call("GET", "/tenders/public/v2/dictionaries")

    def geo(self, kind: str, ids: list[int]) -> list[dict]:
        """kind: cities | regions | countries."""
        d = self._call("POST", f"/gis-dict/public/v1/geo/{kind}/by-ids",
                       {"ids": ids})
        return d.get(kind) or []


def link(tender_id: int) -> str:
    """Ссылка на тендер: страница поиска с фильтром по номеру.

    Отдельной страницы у тендера нет. Сайт хранит фильтры в адресе одним
    параметром filter=<JSON> (так делает его скрипт, функция
    setQueryFilterParamsIntoUrl). Статус "0" — «все», чтобы ссылка
    открывала и отменённый тендер.
    """
    data = json.dumps({"tender_id": str(tender_id), "tender_statuses": ["0"]},
                      separators=(",", ":"))
    # Кодируем так же, как браузерный encodeURI.
    return "https://ati.su/tenders?filter=" + urllib.parse.quote(
        data, safe=";,/?:@&=+$-_.!~*'()#")
