"""Тесты частей монитора: цена, текст, отбор, база, лимит запросов,
ссылка, отправка, сверка. И прогон всех сохранённых тендеров биржи.

Запуск: python -m unittest discover tests
"""
import copy
import glob
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIX = ROOT / "tests" / "fixtures"

from atimon import price, render, rules, send, source  # noqa: E402
from atimon.monitor import Monitor  # noqa: E402
from atimon.reconcile import reconcile  # noqa: E402
from atimon.store import Store  # noqa: E402


def load(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


DICT = load("dictionaries")
CT = DICT["car_types"]
GEO = render.Geo({c["city_id"]: c for c in load("geo_cities")["cities"]},
                 {r["region_id"]: r for r in load("geo_regions")["regions"]},
                 {c["country_id"]: c for c in load("geo_countries")["countries"]})
ALL = {}
for f in glob.glob(str(FIX / "*.json")):
    for x in json.loads(Path(f).read_text(encoding="utf-8")).get("tenders", []):
        ALL[x["tender"]["id"]] = x["tender"]


def T(tid):
    return copy.deepcopy(ALL[tid])


def bare(**kw):
    """Минимальный тендер биржи: один маршрут Москва → Тверь."""
    t = {"id": 1, "tender_type": 0, "status": 2, "cargo_type_id": 34,
         "cargo_type_name": "Продукты питания", "contract_volume": 0,
         "contract_volume_unit_id": 1, "intensity_min": 0, "intensity_max": None,
         "intensity_unit_id": 1, "intensity_period_id": 1, "phases": [],
         "trips": [{"trucks": [{"loading_capacity": 20.0, "volume": 82.0,
                                "car_types": "1"}],
                    "routes": [{"extra_points": [], "from_city_id": None,
                                "from_region_id": 1, "from_country_id": 1,
                                "to_city_id": None, "to_region_id": 1,
                                "to_country_id": 1, "starting_bet_for_truck": None,
                                "number_of_trucks": 1, "distance": None}]}]}
    t.update(kw)
    return t


# --- прогон всех тендеров ------------------------------------------------

class AllTenders(unittest.TestCase):
    """Все 475 тендеров из архива и активного списка: ни один не ломает
    отбор, расчёт и текст, и ни одно сообщение не длиннее лимита MAX."""

    def test_every_tender_renders(self):
        self.assertGreater(len(ALL), 400)
        for tid, t in ALL.items():
            with self.subTest(tender=tid):
                rules.check(t, rules.Rules(), GEO.resolve, CT)
                p = price.compute(t)
                m = render.new_message(t, GEO, CT, source.link(tid))
                body = m.rsplit("\n", 1)[0]
                self.assertLessEqual(len(m), 4000)
                for bad in ("None", "nan", " ?", "–?", "код кузова", "  "):
                    self.assertNotIn(bad, body)
                if p.per_trip:
                    self.assertTrue(p.per_trip >= price.MIN_TRIP or p.warning)
                else:
                    self.assertTrue(p.why_not)


# --- цена ----------------------------------------------------------------

class Price(unittest.TestCase):
    def test_start_bet(self):
        p = price.compute(T(64057))       # 6 000 ₽ × 100 рейсов = 600 000 ₽
        self.assertEqual((p.per_trip, p.source), (6000, "bet"))
        self.assertEqual(p.per_km, 375)
        self.assertEqual((p.total, p.total_label), (600000, "с НДС"))

    def test_total_divided_by_trips_not_trucks(self):
        # 1 машина, 312 рейсов: делить на рейсы, а не на машины.
        p = price.compute(T(26714))
        self.assertEqual(p.per_trip, 21000)
        self.assertEqual(p.source, "calc")
        self.assertAlmostEqual(p.per_km, 21000 / 1342)

    def test_tons(self):
        t = bare(cashless_with_vat=7_200_000.0, contract_volume=720,
                 contract_volume_unit_id=2)
        p = price.compute(t)
        self.assertEqual(p.per_ton, 10000)
        self.assertEqual(p.per_trip, 200000)      # 10 000 ₽/т × 20 т

    def test_placeholder_total(self):
        p = price.compute(T(53561))               # «1 ₽ за контракт»
        self.assertIsNone(p.per_trip)
        self.assertEqual(p.why_not, "Цена: 1\u00a0₽ (заглушка)")

    def test_tiny_bet_warned(self):
        p = price.compute(T(45902))               # 200 ₽ за рейс
        self.assertEqual(p.per_trip, 200)
        self.assertTrue(p.warning)

    def test_tiny_per_km_warned(self):
        p = price.compute(T(62763))               # Китай — Германия, 3 ₽/км
        self.assertTrue(p.warning)

    def test_only_contract_sum(self):
        p = price.compute(T(64454))
        self.assertIsNone(p.per_trip)
        self.assertIn("число рейсов не указано", p.why_not)

    def test_nothing(self):
        p = price.compute(bare())
        self.assertEqual(p.why_not, "цена не указана")

    def test_no_per_km_without_distance(self):
        t = bare(cash=50000.0, contract_volume=10)
        p = price.compute(t)
        self.assertEqual(p.per_trip, 5000)
        self.assertIsNone(p.per_km)


# --- текст сообщения ----------------------------------------------------

class Text(unittest.TestCase):
    def test_new_message_lines(self):
        m = render.new_message(T(64057), GEO, CT, "L")
        self.assertTrue(m.startswith("**64057 · ТНП**"))
        self.assertIn("Новосибирск – Красный Восток, 16 км, 100 маш.", m)
        self.assertIn("Старт 6 000 ₽/рейс, 375 ₽/км", m)
        self.assertIn("100 рейсов, 3–4 в день", m)
        self.assertIn("мск", m)
        self.assertTrue(m.endswith("[Открыть тендер](L)"))

    def test_calc_marked_approx(self):
        m = render.new_message(T(26714), GEO, CT, "L")
        self.assertIn("≈21 000 ₽/рейс", m)

    def test_deadline_in_moscow_time(self):
        # 24.12 16:00 по Новосибирску (+07) = 24.12 12:00 мск.
        self.assertEqual(render.short_date("2026-12-24T16:00:00+07:00", True)
                         .split(".")[0:2], ["24", "12 12:00"])

    def test_period_date_not_shifted(self):
        # Дата перевозок — как у заказчика, без перевода: 04.01, не 03.01.
        self.assertTrue(render.short_date("2027-01-04T00:00:00+07:00")
                        .startswith("04.01"))

    def test_strange_year_shown_full(self):
        self.assertIn("4202", render.short_date("4202-10-31T00:00:00+03:00"))

    def test_missing_start_date(self):
        self.assertEqual(render.period({"end_date": "2026-12-31T00:00:00+03:00",
                                        "start_date": None}),
                         "возить до 31.12")

    def test_many_routes_cut(self):
        m = render.new_message(T(62669), GEO, CT, "L")
        self.assertIn("+49 маршрутов", m)
        self.assertLessEqual(m.count(" – "), render.MAX_ROUTES + 5)

    def test_long_subject_fits_max_limit(self):
        t = T(64454)
        t["tender_subject"] = "слово " * 2000
        m = render.new_message(t, GEO, CT, "L")
        self.assertLessEqual(len(m), 4000)
        self.assertTrue(m.endswith("[Открыть тендер](L)"))

    def test_platform_in_header(self):
        m = render.new_message(T(64454), GEO, CT, "L")
        self.assertIn("· Электронная Торговая Площадка", m.split("\n")[0])

    def test_announce_marked(self):
        t = T(64057)
        t["status"] = 1
        self.assertIn("анонс", render.new_message(t, GEO, CT, "L").split("\n")[0])

    def test_crow_distance_when_no_distance(self):
        m = render.new_message(T(64454), GEO, CT, "L")
        self.assertIn("~6 360 км по прямой", m)

    def test_plural(self):
        self.assertEqual([render.amount(n, 1) for n in (1, 2, 5, 11, 21, 22)],
                         ["1 рейс", "2 рейса", "5 рейсов", "11 рейсов",
                          "21 рейс", "22 рейса"])

    def test_car_bitmask(self):
        self.assertEqual(render.car_names("12", CT), "рефрижератор, изотермический")
        self.assertEqual(render.car_names("844424930131980", CT, short=True),
                         "реф.+терм.")

    def test_diff_and_change_message(self):
        old = T(64057)
        new = copy.deepcopy(old)
        new["phases"][0]["end_date"] = "2026-12-26T16:00:00+07:00"
        new["cashless_with_vat"] = 550000.0
        ch = render.diff(old, new, GEO, CT)
        self.assertEqual(len(ch), 2)
        m = render.change_message(new, ch, "L")
        self.assertIn("изменён", m)
        self.assertIn("(было 24.12 12:00 мск)", m)
        self.assertIn("(было 600 000 ₽)", m)

    def test_no_diff_on_same(self):
        self.assertEqual(render.diff(T(64057), T(64057), GEO, CT), [])

    def test_gone_messages(self):
        old = T(64057)
        self.assertIn("отменён", render.gone_message(1, {"status": 4}, old, "L"))
        self.assertIn("снят с биржи", render.gone_message(1, None, old, "L"))
        future = copy.deepcopy(old)
        future["phases"][0]["end_date"] = "2099-01-01T00:00:00+03:00"
        self.assertIn("досрочно", render.gone_message(1, {"status": 3}, future, "L"))
        past = copy.deepcopy(old)
        past["phases"][0]["end_date"] = "2020-01-01T00:00:00+03:00"
        self.assertIn("завершён", render.gone_message(1, {"status": 3}, past, "L"))


# --- отбор --------------------------------------------------------------

class Filter(unittest.TestCase):
    def check(self, t, **kw):
        return rules.check(t, rules.Rules(**kw), GEO.resolve, CT)

    def test_russia_by_region_only(self):
        t = bare()                      # регион 1 — Московская обл., страна 1
        t["trips"][0]["routes"][0].update(from_country_id=None, to_country_id=None)
        self.assertIsNone(self.check(t))

    def test_loading_or_unloading_in_russia(self):
        t = bare()
        t["trips"][0]["routes"][0].update(to_region_id=None, to_country_id=3)
        self.assertIsNone(self.check(t))           # погрузка в России
        t["trips"][0]["routes"][0].update(from_region_id=None, from_country_id=10)
        self.assertIn("вне выбранных стран", self.check(t))

    def test_unknown_country_passes(self):
        t = bare()
        t["trips"][0]["routes"][0].update(
            from_region_id=None, from_country_id=None,
            to_region_id=None, to_country_id=None)
        self.assertIsNone(self.check(t))           # лучше показать, чем пропустить

    def test_regions(self):
        self.assertIsNone(self.check(bare(), regions=[1]))
        self.assertIn("регионов", self.check(bare(), regions=[69]))

    def test_tonnage(self):
        self.assertIn("меньше", self.check(bare(), min_tonnage=25))
        self.assertIn("больше", self.check(bare(), max_tonnage=10))
        self.assertIsNone(self.check(bare(), min_tonnage=10, max_tonnage=20))

    def test_body_types(self):
        self.assertIsNone(self.check(bare(), body_types=["тентованный"]))
        self.assertIn("кузов", self.check(bare(), body_types=["рефрижератор"]))
        with self.assertRaises(ValueError):
            self.check(bare(), body_types=["звездолёт"])

    def test_sources(self):
        self.assertIn("выключен", self.check(bare(), sources=["other"]))
        self.assertIn("выключен", self.check(bare(tender_type=1), sources=["ati"]))

    def test_not_road(self):
        t = bare(tender_type=1, tender_subject="Перевозка грузов железнодорожным транспортом")
        self.assertIn("не автомобильная", self.check(t))
        t["tender_subject"] = "Перевозка грузов автомобильным и ж/д транспортом"
        self.assertIsNone(self.check(t))

    def test_people_variants(self):
        for subj in ("Перевозка пассажиров", "Подвоз обучающихся к школе",
                     "Перевозка детей в лагерь", "Услуги такси",
                     "Перевозка работников вахтовым методом"):
            with self.subTest(subj=subj):
                self.assertIsNotNone(rules.passenger_reason({"tender_subject": subj}))
        for subj in ("Перевозка грузов и пассажиров", "Перевозка оборудования",
                     "Доставка продукции"):
            with self.subTest(subj=subj):
                self.assertIsNone(rules.passenger_reason({"tender_subject": subj}))

    def test_real_archive_counts(self):
        # Архив тендеров с автобусами: 12 пассажирских, остальное груз.
        bus = [x["tender"] for x in load("bus")["tenders"]]
        people = [t["id"] for t in bus if rules.passenger_reason(t)]
        self.assertEqual(len(people), 12)


# --- база ----------------------------------------------------------------

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.st = Store(os.path.join(self.tmp.name, "s.db"))

    def tearDown(self):
        self.st.db.close()
        self.tmp.cleanup()

    def test_outbox_order_and_retry(self):
        for i in (1, 2, 3):
            self.st.enqueue(i, "new", f"m{i}")
        self.st.commit()
        q = self.st.pending()
        self.assertEqual([r["text"] for r in q], ["m1", "m2", "m3"])
        self.st.failed(q[0]["id"], "сбой")
        self.assertEqual(self.st.pending()[0]["attempts"], 1)
        self.st.sent(q[0]["id"])
        self.assertEqual(len(self.st.pending()), 2)

    def test_uncommitted_is_lost_together(self):
        # Снимок тендера и сообщение — одним действием: откат убирает оба.
        self.st.save({"id": 7}, baseline=False, matched=True, reason=None)
        self.st.enqueue(7, "new", "x")
        self.st.db.rollback()
        self.assertEqual(self.st.known(), {})
        self.assertEqual(self.st.pending(), [])

    def test_geo_cache(self):
        self.st.geo_put("cities", {5: {"name": "Тверь"}})
        self.assertEqual(self.st.geo_get("cities", {5, 6}), {5: {"name": "Тверь"}})


# --- источник ------------------------------------------------------------

class SourceTests(unittest.TestCase):
    def test_rate_limit_average(self):
        # Ведро жетонов: 3 запроса подряд можно, дальше — раз в минуту.
        clock = [1000.0]
        slept = []

        def sleep(s):
            slept.append(s)
            clock[0] += s

        with mock.patch("atimon.source.time.monotonic", lambda: clock[0]), \
                mock.patch("atimon.source.time.sleep", sleep):
            s = source.Source(min_interval=60, burst=3)
            clock[0] += 600                     # долго ждали — запас полный
            for _ in range(3):
                s._wait()
            self.assertEqual(slept, [])
            for _ in range(5):
                s._wait()
        self.assertAlmostEqual(sum(slept), 5 * 60, delta=1)

    def test_link_matches_site_format(self):
        url = source.link(64057)
        self.assertTrue(url.startswith("https://ati.su/tenders?filter="))
        self.assertIn("%22tender_id%22:%2264057%22", url)
        self.assertIn("%22tender_statuses%22:%5B%220%22%5D", url)

    def test_active_detects_short_list(self):
        s = source.Source()
        with mock.patch.object(s, "search_page",
                               return_value={"count": 150, "tenders": []}):
            with self.assertRaises(source.SourceError):
                s.active()


# --- отправка ------------------------------------------------------------

class SendTests(unittest.TestCase):
    def test_telegram_html(self):
        h = send.md_to_tg_html("**64057 · ТНП** <x>\n[Открыть тендер](https://a.b/?q=1&z=2)")
        self.assertEqual(h, '<b>64057 · ТНП</b> &lt;x&gt;\n'
                            '<a href="https://a.b/?q=1&amp;z=2">Открыть тендер</a>')

    def test_max_request(self):
        calls = []
        with mock.patch.dict(os.environ, {"MAX_BOT_TOKEN": "tok", "MAX_CHAT_ID": "-5"}), \
                mock.patch("atimon.send._post", lambda *a: calls.append(a)):
            s = send.Sender("max")
            s.GAP = 0
            s.send("**x**")
        url, body, headers = calls[0]
        self.assertEqual(url, "https://platform-api.max.ru/messages?chat_id=-5")
        self.assertEqual(body, {"text": "**x**", "format": "markdown"})
        self.assertEqual(headers, {"Authorization": "tok"})

    def test_missing_secrets(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(send.SendError):
                send.Sender("max")


# --- сверка --------------------------------------------------------------

class ExchangeWithHistory:
    """Биржа для сверки: активные + все когда-либо размещённые."""

    def __init__(self, active):
        self.active_list = active
        self.all = {t["id"]: t for t in active}
        self.calls = 0

    def active(self):
        return copy.deepcopy(self.active_list)

    def search_page(self, statuses, skip=0, take=100, tender_id=None):
        pool = (self.active_list if statuses == source.ACTIVE
                else sorted(self.all.values(), key=lambda t: -t["id"]))
        return {"count": len(pool),
                "tenders": [{"tender": t} for t in pool[skip:skip + take]]}

    def by_id(self, tid):
        return self.all.get(tid)

    def dictionaries(self):
        return DICT

    def geo(self, kind, ids):
        return []


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cfg = {"source": {}, "filter": {"countries": [1]},
               "notify": {"changes": True},
               "storage": {"db_path": os.path.join(self.tmp.name, "r.db")}}
        self.sent = []
        snd = mock.Mock()
        snd.send.side_effect = self.sent.append
        self.m = Monitor(cfg, snd)
        self.ex = ExchangeWithHistory([T(64057)])
        self.m.src = self.ex
        self.m.load_dictionaries()
        self.m.store.geo_put("regions", {80: {"country_id": 1, "name": "Новосиб."}})

    def tearDown(self):
        self.m.store.db.close()
        self.tmp.cleanup()

    def run_cycle(self):
        self.m.cycle()
        self.m.flush()

    def test_all_seen(self):
        self.run_cycle()                                  # первый запуск
        t = T(64057); t["id"] = 70001
        self.ex.active_list.append(t); self.ex.all[70001] = t
        self.run_cycle()
        res = reconcile(self.m, out=lambda *_: None)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["sent"], 1)

    def test_missed_when_monitor_was_off(self):
        self.run_cycle()
        # Тендер появился и закрылся, пока монитор был выключен.
        t = T(64057); t["id"] = 70002; t["status"] = 4
        self.ex.all[70002] = t
        res = reconcile(self.m, out=lambda *_: None)
        self.assertFalse(res["ok"])
        self.assertEqual(res["missed"], [70002])


if __name__ == "__main__":
    unittest.main()
