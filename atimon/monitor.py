"""Главный цикл монитора.

Один «круг» раз в 80 секунд:
  1. Скачать с биржи ВЕСЬ список открытых тендеров. Их около сотни,
     это одна страница. Берём всё, а не «последние 10», поэтому новый
     тендер не потеряется, сколько бы их ни появилось за раз.
  2. Сравнить с базой:
       номер новый            → новый тендер;
       номер есть, данные другие → тендер изменили;
       номер пропал из списка → узнать, отменён он или закрыт.
  3. Положить сообщения в очередь (вместе с записью тендера).
  4. Отправить очередь. Не ушло — попробуем в следующем круге.

Первый запуск (пустая база) запоминает всё, что уже есть на бирже, и
ничего не рассылает.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import tomllib
from datetime import datetime, timezone

from . import render, rules
from .send import SendError, Sender, load_env
from .source import CLOSED, Source, SourceError, link
from .store import Store

log = logging.getLogger("monitor")


def setup_logging(path: str) -> None:
    from pathlib import Path
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                            "%d.%m %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(sys.stdout),
              logging.FileHandler(path, encoding="utf-8")):
        h.setFormatter(fmt)
        root.addHandler(h)


def load_config(path: str) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


class Monitor:
    def __init__(self, cfg: dict, sender: Sender):
        self.cfg = cfg
        s = cfg["source"]
        self.src = Source(min_interval=60.0)
        self.poll = max(60, int(s.get("poll_seconds", 60)))
        self.backoff0 = int(s.get("backoff_seconds", 60))
        self.backoff_max = int(s.get("max_backoff_seconds", 900))
        self.store = Store(cfg["storage"]["db_path"])
        self.sender = sender
        f = cfg["filter"]
        self.rules = rules.Rules(
            countries=f.get("countries", [1]), regions=f.get("regions", []),
            min_tonnage=f.get("min_tonnage", 0),
            max_tonnage=f.get("max_tonnage", 0),
            body_types=f.get("body_types", []),
            sources=f.get("sources", ["ati", "other"]))
        self.notify_changes = cfg["notify"].get("changes", True)
        self.car_types: list[dict] = []

    # --- справочники ----------------------------------------------------
    def load_dictionaries(self) -> None:
        cached = self.store.get("dictionaries")
        if cached:
            self.car_types = json.loads(cached)["car_types"]
            return
        d = self.src.dictionaries()
        self.store.put("dictionaries", json.dumps(d, ensure_ascii=False))
        self.store.commit()
        self.car_types = d["car_types"]
        # Проверка настроек кузова сразу, а не в момент первого тендера.
        rules.body_bits(self.rules.body_types, self.car_types)

    def geo_for(self, tenders: list[dict]) -> render.Geo:
        want = {"cities": set(), "regions": set(), "countries": set()}
        for t in tenders:
            for p in rules.points(t):
                if p["city"]:
                    want["cities"].add(p["city"])
                if p["region"]:
                    want["regions"].add(p["region"])
                if p["country"]:
                    want["countries"].add(p["country"])
        have = {k: self.store.geo_get(k, v) for k, v in want.items()}
        # Города дают регион, регионы и города — страну: добираем по цепочке.
        for kind in ("cities", "regions", "countries"):
            missing = sorted(want[kind] - set(have[kind]))
            if missing:
                got = {}
                idf = {"cities": "city_id", "regions": "region_id",
                       "countries": "country_id"}[kind]
                for x in self.src.geo(kind, missing):
                    got[x.get(idf) or x.get("id")] = x
                for m in missing:      # нет в справочнике — запомнить пустым
                    got.setdefault(m, {"name": "не указано"})
                self.store.geo_put(kind, got)
                self.store.commit()     # кэш сохраняем сразу
                have[kind].update(got)
                log.info("справочник: %d новых %s", len(missing), kind)
            if kind == "cities":
                for c in have["cities"].values():
                    if c.get("region_id"):
                        want["regions"].add(c["region_id"])
                    if c.get("country_id"):
                        want["countries"].add(c["country_id"])
                have["regions"] = self.store.geo_get("regions", want["regions"])
            if kind == "regions":
                for r in have["regions"].values():
                    if r.get("country_id"):
                        want["countries"].add(r["country_id"])
                have["countries"] = self.store.geo_get("countries", want["countries"])
        self.store.commit()
        return render.Geo(have["cities"], have["regions"], have["countries"])

    # --- один круг ------------------------------------------------------
    def cycle(self) -> None:
        first = self.store.get("initialized") is None
        active = self.src.active()
        geo = self.geo_for(active)
        known = self.store.known()
        ids = {t["id"] for t in active}
        new_cnt = chg_cnt = 0

        for t in active:
            reason = rules.check(t, self.rules, geo.resolve, self.car_types)
            row = known.get(t["id"])
            if row is None:
                self.store.save(t, baseline=first, matched=reason is None,
                                reason=reason)
                if first:
                    continue
                if reason is None:
                    self.store.enqueue(t["id"], "new", render.new_message(
                        t, geo, self.car_types, link(t["id"])))
                    log.info("№%s новый, подходит → в очередь", t["id"])
                    new_cnt += 1
                else:
                    log.info("№%s новый, пропущен: %s", t["id"], reason)
                continue

            old = json.loads(row["snapshot"])
            if old == t and not row["gone"]:
                continue
            self.store.save(t, baseline=bool(row["baseline"]),
                            matched=reason is None, reason=reason)
            if row["baseline"]:
                continue        # о нём не сообщали — и об изменениях молчим
            if reason is None and not row["matched"]:
                self.store.enqueue(t["id"], "new", render.new_message(
                    t, geo, self.car_types, link(t["id"])))
                log.info("№%s после изменения стал подходить → в очередь", t["id"])
                new_cnt += 1
            elif row["matched"] and self.notify_changes:
                changes = render.diff(old, t, geo, self.car_types)
                if row["gone"]:
                    changes.insert(0, "Снова на бирже")
                if changes:
                    self.store.enqueue(t["id"], "change", render.change_message(
                        t, changes, link(t["id"])))
                    log.info("№%s изменён: %s", t["id"], "; ".join(
                        c.split("\n")[0] for c in changes))
                    chg_cnt += 1
                else:
                    log.info("№%s: изменились второстепенные поля, молчим", t["id"])

        self.store.touch(sorted(ids))
        gone = [r for i, r in known.items() if i not in ids and not r["gone"]]
        if gone:
            self.handle_gone(gone, geo)
        if first:
            self.store.put("initialized", datetime.now(timezone.utc).isoformat())
            self.store.put("baseline_max_id", str(max(ids, default=0)))
            log.info("первый запуск: запомнено %d тендеров, рассылки нет", len(ids))
        self.store.commit()
        log.info("круг: активных %d, новых в рассылку %d, изменений %d, "
                 "пропало %d, запросов к бирже всего %d",
                 len(active), new_cnt, chg_cnt, len(gone), self.src.calls)

    def handle_gone(self, gone, geo) -> None:
        # Одним запросом узнаём итог сразу по многим: последние завершённые
        # и отменённые. Кого там нет — спрашиваем по номеру.
        closed = {x["tender"]["id"]: x["tender"]
                  for x in self.src.search_page(CLOSED, take=100)["tenders"]}
        for row in gone:
            tid = row["id"]
            now = closed.get(tid)
            if now is None:
                now = self.src.by_id(tid)
            old = json.loads(row["snapshot"])
            self.store.mark_gone(tid, now)
            status = now.get("status") if now else None
            if row["baseline"] or not row["matched"] or not self.notify_changes:
                log.info("№%s закрыт (статус %s), не рассылался — молчим", tid, status)
                continue
            if status in (1, 2):
                # Снова активен — пропал из списка на мгновение. Следующий
                # круг увидит его как изменение.
                continue
            text = render.gone_message(tid, now, old, link(tid))
            if status == 3 and "досрочно" not in text:
                log.info("№%s: приём завершён в срок — молчим", tid)
                continue
            self.store.enqueue(tid, "gone", text)
            log.info("№%s снят/отменён → в очередь", tid)

    def flush(self) -> None:
        for m in self.store.pending():
            try:
                self.sender.send(m["text"])
            except SendError as e:
                self.store.failed(m["id"], str(e))
                log.warning("сообщение по №%s не ушло (%s), повтор в "
                            "следующем круге", m["tender_id"], e)
                return              # порядок сообщений сохраняем
            self.store.sent(m["id"])
            log.info("отправлено: №%s (%s)", m["tender_id"], m["kind"])

    def run(self, once: bool = False) -> None:
        backoff = self.backoff0
        self.load_dictionaries()
        while True:
            started = time.monotonic()
            try:
                self.cycle()
                backoff = self.backoff0
            except SourceError as e:
                log.warning("биржа недоступна: %s. Повтор через %d с, "
                            "ничего не теряется: список берётся целиком", e, backoff)
                self.store.db.rollback()
                if once:
                    raise
                time.sleep(backoff)
                backoff = min(backoff * 2, self.backoff_max)
                continue
            self.flush()
            if once:
                return
            time.sleep(max(0, self.poll - (time.monotonic() - started)))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Монитор тендеров ATI.SU")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--once", action="store_true", help="один круг и выход")
    ap.add_argument("--channel", help="переопределить канал: max|telegram|console")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):     # консоль Windows — не UTF-8
        stream.reconfigure(encoding="utf-8", errors="replace")
    load_env()
    cfg = load_config(a.config)
    setup_logging(cfg["storage"]["log_path"])
    try:
        sender = Sender(a.channel or cfg["notify"]["channel"])
    except SendError as e:
        log.error("не запущен: %s. Образец — .env.example; без мессенджера: "
                  "python -m atimon --channel console", e)
        sys.exit(2)
    log.info("старт: канал %s, опрос раз в %s с", sender.channel,
             cfg["source"].get("poll_seconds", 60))
    try:
        Monitor(cfg, sender).run(once=a.once)
    except KeyboardInterrupt:
        log.info("остановлен вручную")


if __name__ == "__main__":
    main()
