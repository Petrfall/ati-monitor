"""Сценарии монитора на сохранённых ответах биржи, без сети.

Запуск: python -m unittest discover tests
"""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIX = ROOT / "tests" / "fixtures"

from atimon import price, render, rules  # noqa: E402
from atimon.monitor import Monitor  # noqa: E402
from atimon.source import SourceError  # noqa: E402


def load(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


ACTIVE = [x["tender"] for x in load("active")["tenders"]]
DICT = load("dictionaries")
CITIES = load("geo_cities")["cities"]
REGIONS = load("geo_regions")["regions"]


class FakeSource:
    """Подменяет биржу: отдаёт то, что положили в .active_list."""

    def __init__(self):
        self.active_list = copy.deepcopy(ACTIVE)
        self.closed: dict[int, dict] = {}
        self.down = False
        self.calls = 0

    def _hit(self):
        self.calls += 1
        if self.down:
            raise SourceError("нет связи с ati.su (тест)")

    def active(self):
        self._hit()
        return copy.deepcopy(self.active_list)

    def search_page(self, statuses, skip=0, take=100, tender_id=None):
        self._hit()
        return {"count": len(self.closed),
                "tenders": [{"tender": t} for t in self.closed.values()]}

    def by_id(self, tid):
        self._hit()
        return self.closed.get(tid)

    def dictionaries(self):
        self._hit()
        return DICT

    def geo(self, kind, ids):
        self._hit()
        src = {"cities": (CITIES, "city_id"), "regions": (REGIONS, "region_id"),
               "countries": ([{"country_id": 1, "name": "Россия"},
                              {"country_id": 3, "name": "Беларусь"},
                              {"country_id": 10, "name": "Казахстан"}],
                             "country_id")}[kind]
        return [x for x in src[0] if x[src[1]] in ids]


class Collect:
    channel = "test"

    def __init__(self):
        self.out, self.fail = [], False

    def send(self, text):
        from atimon.send import SendError
        if self.fail:
            raise SendError("тест: мессенджер недоступен")
        self.out.append(text)


def make(db, src=None, sender=None, **flt):
    cfg = {"source": {"poll_seconds": 60},
           "filter": {"countries": [1], **flt},
           "notify": {"channel": "console", "changes": True},
           "storage": {"db_path": db}}
    m = Monitor(cfg, sender or Collect())
    m.src = src or FakeSource()
    m.load_dictionaries()
    return m


def new_tender(base_id=99001):
    t = copy.deepcopy(next(x for x in ACTIVE if x["id"] == 64057))
    t["id"] = base_id
    return t


class Scenarios(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = os.path.join(self.tmp.name, "m.db")

    def tearDown(self):
        self.tmp.cleanup()

    def step(self, m):
        m.cycle()
        m.flush()
        return m.sender.out

    def test_first_run_sends_nothing(self):
        m = make(self.db)
        self.assertEqual(self.step(m), [])
        self.assertEqual(len(m.store.known()), len(ACTIVE))

    def test_new_tender_one_message_and_restart_no_repeat(self):
        src = FakeSource()
        m = make(self.db, src)
        self.step(m)
        src.active_list.append(new_tender())
        out = self.step(m)
        self.assertEqual(len(out), 1)
        self.assertIn("99001", out[0])
        self.assertIn("/рейс", out[0])
        # Перезапуск: новый процесс на той же базе — повторов нет.
        m2 = make(self.db, src)
        self.assertEqual(self.step(m2), [])

    def test_change_and_cancel(self):
        src = FakeSource()
        m = make(self.db, src)
        self.step(m)
        t = new_tender()
        src.active_list.append(t)
        self.step(m)
        t2 = copy.deepcopy(t)
        t2["phases"][0]["end_date"] = "2026-12-30T16:00:00+07:00"
        t2["change_date"] = "2026-12-17T15:00:00+03:00"
        src.active_list[-1] = t2
        out = self.step(m)
        self.assertEqual(len(out), 2)
        self.assertIn("изменён", out[1])
        self.assertIn("Приём до", out[1]); self.assertIn("было", out[1])
        # Отмена: пропал из активных, в архиве статус 4.
        src.active_list.pop()
        gone = copy.deepcopy(t2)
        gone["status"] = 4
        src.closed[gone["id"]] = gone
        out = self.step(m)
        self.assertEqual(len(out), 3)
        self.assertIn("отменён", out[2])

    def test_source_down_loses_nothing(self):
        src = FakeSource()
        m = make(self.db, src)
        self.step(m)
        src.active_list.append(new_tender())
        src.down = True
        with self.assertRaises(SourceError):
            m.cycle()
        m.store.db.rollback()
        src.down = False
        out = self.step(m)
        self.assertEqual(len(out), 1)

    def test_messenger_down_message_waits_in_queue(self):
        src, snd = FakeSource(), Collect()
        m = make(self.db, src, snd)
        self.step(m)
        src.active_list.append(new_tender())
        snd.fail = True
        self.step(m)
        self.assertEqual(snd.out, [])
        snd.fail = False
        m2 = make(self.db, src, snd)       # и даже после перезапуска
        out = self.step(m2)
        self.assertEqual(len(out), 1)

    def test_foreign_route_skipped(self):
        src = FakeSource()
        m = make(self.db, src)
        self.step(m)
        t = new_tender(99002)
        for tr in t["trips"]:
            for r in tr["routes"]:
                r.update(from_city_id=None, from_region_id=128, from_country_id=3,
                         to_city_id=None, to_region_id=128, to_country_id=3)
        src.active_list.append(t)
        self.assertEqual(self.step(m), [])
        self.assertIn("вне выбранных стран", m.store.known()[99002]["reason"])


class Passenger(unittest.TestCase):
    """Реальные тендеры с автобусами и микроавтобусами из архива биржи."""

    def setUp(self):
        self.t = {x["tender"]["id"]: x["tender"] for x in load("bus")["tenders"]}

    def verdict(self, tid):
        return rules.passenger_reason(self.t[tid])

    def test_people_cargo(self):
        self.assertEqual(self.verdict(57949), "груз «Люди»")
        self.assertEqual(self.verdict(29586), "груз «Люди»")

    def test_buses_only(self):
        self.assertIsNotNone(self.verdict(61474))

    def test_text(self):
        self.assertIn("пассажир", self.verdict(51776))

    def test_cargo_in_minibus_kept(self):
        for tid in (64132, 49278, 62766):     # «ТС 4 м³», автозапчасти, медикаменты
            self.assertIsNone(self.verdict(tid), tid)

    def test_text_rules(self):
        def r(subj):
            return rules.passenger_reason({"tender_subject": subj})
        self.assertIsNotNone(r("Оказание услуг по перевозке пассажиров автобусами"))
        self.assertIsNotNone(r("Организация подвоза обучающихся к месту учёбы"))
        self.assertIsNotNone(r("Перевозка работников вахтовым методом"))
        self.assertIsNone(r("Перевозка грузов и пассажиров"))
        self.assertIsNone(r("Оказание услуг по перевозке грузов"))
        self.assertIsNone(r("Перевозка почтовых отправлений"))


class Price(unittest.TestCase):
    def test_bet_per_truck(self):
        t = next(x for x in ACTIVE if x["id"] == 64057)
        p = price.compute(t)
        self.assertEqual(p.per_trip, 6000)
        self.assertEqual(p.per_km, 375)          # 6000 ₽ / 16 км

    def test_total_divided_by_trucks(self):
        t = next(x for x in ACTIVE if x["id"] == 64417)
        p = price.compute(t)
        self.assertEqual(p.per_trip, 3500)       # 35 000 ₽ / 10 машин
        self.assertIsNone(p.per_km)              # расстояние 0 — не делим

    def test_only_contract_sum(self):
        t = next(x for x in ACTIVE if x["id"] == 64454)
        p = price.compute(t)
        self.assertIsNone(p.per_trip)
        self.assertIn("число рейсов не указано", p.why_not)


if __name__ == "__main__":
    unittest.main()
