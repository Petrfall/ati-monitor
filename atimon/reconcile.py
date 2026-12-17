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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Сверка монитора с биржей")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--max-pages", type=int, default=10)
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_env()
    cfg = load_config(a.config)
    m = Monitor(cfg, Sender("console"))
    st = m.store
    if st.get("initialized") is None:
        print("Монитор ещё не запускался: сверять не с чем.")
        return 1
    m.load_dictionaries()
    base = int(st.get("baseline_max_id") or 0)
    print(f"Монитор запущен {st.get('initialized')}, последний тендер на "
          f"момент запуска №{base}. Сверяю всё, что размещено позже.")

    fresh: dict[int, dict] = {}
    for page in range(a.max_pages):
        d = m.src.search_page(None, skip=page * 100)
        ids = [x["tender"]["id"] for x in d["tenders"]]
        for x in d["tenders"]:
            if x["tender"]["id"] > base:
                fresh[x["tender"]["id"]] = x["tender"]
        # Сортировка «новые» — по размещению, номера почти монотонны:
        # страница без единого номера новее базы — дальше только старые.
        if not ids or max(ids) <= base:
            break
    else:
        print(f"! просмотрено {a.max_pages} страниц, увеличьте --max-pages")

    known = st.known()
    sent = {r["tender_id"]: r["sent"] for r in st.db.execute(
        "SELECT tender_id, MIN(sent) AS sent FROM outbox "
        "WHERE kind='new' GROUP BY tender_id")}
    geo = m.geo_for(list(fresh.values()))
    missed, unsent, ok_sent, ok_skip = [], [], 0, 0
    for tid, t in sorted(fresh.items()):
        row = known.get(tid)
        verdict = rules.check(t, m.rules, geo.resolve, m.car_types)
        if row is None:
            missed.append((tid, verdict))
        elif verdict is None:
            if sent.get(tid):
                ok_sent += 1
                lag = sent[tid] - row["first_seen"]
                print(f"  №{tid}: отправлен "
                      f"{datetime.fromtimestamp(sent[tid]):%d.%m %H:%M:%S}, "
                      f"через {lag:.0f} с после обнаружения")
            else:
                unsent.append(tid)
        else:
            ok_skip += 1
            print(f"  №{tid}: видел, отсеян — {verdict}")

    active = {x["tender"]["id"] for x in
              m.src.search_page(ACTIVE)["tenders"]}
    not_known = sorted(active - set(known))

    print()
    print(f"Размещено после запуска: {len(fresh)}")
    print(f"  подходят и отправлены:       {ok_sent}")
    print(f"  отсеяны по правилам:         {ok_skip}")
    print(f"  подходят, но НЕ отправлены:  {len(unsent)} {unsent or ''}")
    print(f"  монитор НЕ ВИДЕЛ:            {len(missed)} "
          f"{[f'№{i} ({v or 'подходит'})' for i, v in missed] or ''}")
    print(f"Активных сейчас: {len(active)}, из них нет в базе: "
          f"{len(not_known)} {not_known or ''}")
    bad = missed or unsent or not_known
    print("ИТОГ: " + ("есть расхождения, см. выше" if bad else
                      "пропусков нет"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
