"""Сверка с биржей: не пропустил ли монитор ни одного тендера.

  python -m atimon.reconcile

Берёт с биржи ВСЕ тендеры любого статуса, размещённые после первого
запуска монитора (номер больше, чем у последнего тендера на момент
запуска), и для каждого проверяет:
  * монитор его видел (есть в базе);
  * если подходит под отбор — сообщение о нём ушло, и когда.
Отдельно: все тендеры, активные прямо сейчас, есть в базе.

Тендер, который появился и закрылся, пока монитор был выключен, сверка
покажет как «не видел» — это и есть проверка «без пропусков».
Запросы — с тем же ограничением: не больше одного в минуту.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime

from . import rules
from .monitor import Monitor, load_config
from .send import Sender, load_env
from .source import ACTIVE


def reconcile(m: Monitor, max_pages: int = 10, out=print) -> dict:
    """Сверка. Возвращает итог: что не видел, что не отправил."""
    st = m.store
    base = int(st.get("baseline_max_id") or 0)
    out(f"Монитор запущен {st.get('initialized')}, последний тендер на "
        f"момент запуска №{base}. Сверяю всё, что размещено позже.")

    # 1. Все тендеры с биржи новее базы, любого статуса.
    fresh: dict[int, dict] = {}
    for page in range(max_pages):
        d = m.src.search_page(None, skip=page * 100)
        ids = [x["tender"]["id"] for x in d["tenders"]]
        for x in d["tenders"]:
            if x["tender"]["id"] > base:
                fresh[x["tender"]["id"]] = x["tender"]
        # Сортировка «новые» — по размещению: страница без единого номера
        # новее базы значит, что дальше только старые.
        if not ids or max(ids) <= base:
            break
    else:
        out(f"! просмотрено {max_pages} страниц, увеличьте --max-pages")

    # 2. Что о них знает монитор.
    known = st.known()
    sent = {r["tender_id"]: r["sent"] for r in st.db.execute(
        "SELECT tender_id, MIN(sent) AS sent FROM outbox "
        "WHERE kind='new' GROUP BY tender_id")}
    geo = m.geo_for(list(fresh.values()))
    res = {"fresh": len(fresh), "sent": 0, "skipped": 0,
           "unsent": [], "missed": [], "not_known": []}
    for tid, t in sorted(fresh.items()):
        row = known.get(tid)
        verdict = rules.check(t, m.rules, geo.resolve, m.car_types)
        if row is None:
            res["missed"].append(tid)
            out(f"  №{tid}: НЕ ВИДЕЛ ({verdict or 'подходит'})")
        elif verdict is None:
            if sent.get(tid):
                res["sent"] += 1
                lag = sent[tid] - row["first_seen"]
                out(f"  №{tid}: отправлен "
                    f"{datetime.fromtimestamp(sent[tid]):%d.%m %H:%M:%S}, "
                    f"через {lag:.0f} с после обнаружения")
            else:
                res["unsent"].append(tid)
                out(f"  №{tid}: подходит, но НЕ отправлен")
        else:
            res["skipped"] += 1
            out(f"  №{tid}: видел, отсеян — {verdict}")

    # 3. Все активные сейчас — в базе.
    active = {x["tender"]["id"] for x in m.src.search_page(ACTIVE)["tenders"]}
    res["not_known"] = sorted(active - set(known))

    out("")
    out(f"Размещено после запуска: {res['fresh']}")
    out(f"  подходят и отправлены:      {res['sent']}")
    out(f"  отсеяны по правилам:        {res['skipped']}")
    out(f"  подходят, но не отправлены: {len(res['unsent'])}")
    out(f"  монитор не видел:           {len(res['missed'])}")
    out(f"Активных сейчас: {len(active)}, нет в базе: {len(res['not_known'])}")
    res["ok"] = not (res["missed"] or res["unsent"] or res["not_known"])
    out("ИТОГ: " + ("пропусков нет" if res["ok"] else "есть расхождения, см. выше"))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Сверка монитора с биржей")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--max-pages", type=int, default=10)
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_env()
    m = Monitor(load_config(a.config), Sender("console"))
    if m.store.get("initialized") is None:
        print("Монитор ещё не запускался: сверять не с чем.")
        return 1
    m.load_dictionaries()
    return 0 if reconcile(m, a.max_pages)["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
