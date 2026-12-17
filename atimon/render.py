"""Текст сообщений.

Логист читает с телефона и решает за пару секунд, поэтому порядок такой:
  1. что везём, откуда и куда — первая строка, по ней решают «моё или нет»;
  2. цена за рейс — вторая по важности;
  3. машины и объём;
  4. сроки по Москве;
  5. ссылка словом.
Разметка — markdown (**жирный**, [текст](адрес)); для Telegram
переводится в HTML в send.py.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from .price import Price, compute, rub

MSK = timezone(timedelta(hours=3))
MAX_LEN = 3900        # MAX принимает до 4000 знаков в сообщении
MAX_ROUTES = 8        # больше маршрутов в сообщение не выводим
PERIOD = {1: "в день", 2: "в неделю", 3: "в месяц"}
UNIT = {1: "перевозок", 2: "т", 3: "м³"}
STATUS = {1: "анонс", 2: "идёт приём", 3: "завершён", 4: "отменён"}


def msk(s: str | None, with_time: bool = True) -> str:
    """Срок — по Москве. Дата без времени (период перевозок) — как у
    заказчика: «с 04.01» по Новосибирску не должно стать «с 03.01»."""
    if not s:
        return "?"
    d = datetime.fromisoformat(s)
    if not with_time:
        return d.strftime("%d.%m.%Y")
    return d.astimezone(MSK).strftime("%d.%m.%Y %H:%M")


def plural(n: float, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def amount(n: float, unit_id: int | None) -> str:
    if unit_id == 1:
        return f"{_num(n)} " + plural(n, "рейс", "рейса", "рейсов")
    return f"{_num(n)} {UNIT.get(unit_id, '')}".strip()


def phase(t: dict, kind: int) -> dict | None:
    # 0 — приём предложений, 1 — период перевозок (сверено с датами:
    # приём кончается раньше остальных этапов, перевозки — самый поздний).
    for p in t.get("phases") or []:
        if p.get("phase_type") == kind:
            return p
    return None


class Geo:
    """Названия точек маршрута по справочнику ATI.SU (кэш в базе)."""

    def __init__(self, cities: dict, regions: dict, countries: dict):
        self.cities, self.regions, self.countries = cities, regions, countries

    def resolve(self, p: dict) -> tuple[int | None, int | None]:
        region, country = p.get("region"), p.get("country")
        c = self.cities.get(p.get("city")) if p.get("city") else None
        if c:
            region = region or c.get("region_id")
            country = country or c.get("country_id")
        if region and not country and region in self.regions:
            country = self.regions[region].get("country_id")
        return region, country

    def name(self, p: dict) -> str:
        if p.get("city") and p["city"] in self.cities:
            return self.cities[p["city"]]["name"]
        if p.get("region") and p["region"] in self.regions:
            return self.regions[p["region"]]["name"]
        if p.get("country") and p["country"] in self.countries:
            return self.countries[p["country"]]["name"]
        return "не указано"

    def crow_km(self, a: dict, b: dict) -> float | None:
        ca, cb = self.cities.get(a.get("city")), self.cities.get(b.get("city"))
        if not (ca and cb and ca.get("geo_point") and cb.get("geo_point")):
            return None
        la1, lo1 = map(math.radians, (ca["geo_point"]["lat"], ca["geo_point"]["lon"]))
        la2, lo2 = map(math.radians, (cb["geo_point"]["lat"], cb["geo_point"]["lon"]))
        h = (math.sin((la2 - la1) / 2) ** 2 +
             math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2)
        return 2 * 6371 * math.asin(math.sqrt(h))


def car_names(code: str | int | None, car_types: list[dict],
              short: bool = False) -> str:
    """Название кузова по коду. Код — битовая маска: «реф.+изотерм» = 4|8."""
    if not code:
        return "кузов не указан"
    code = int(code)
    key = "short_name" if short else "name"
    named = {int(c["id"]): c.get(key) or c["name"] for c in car_types}
    if code in named:
        return named[code]
    parts = [n for b, n in sorted(named.items())
             if b & (b - 1) == 0 and code & b]
    return ", ".join(parts) or f"код кузова {code}"


def _num(x: float | int) -> str:
    return f"{x:g}".replace(".", ",")


def short_date(s: str | None, with_time: bool = False) -> str:
    """24.12 или 24.12 12:00 (время по Москве). Год — только если не текущий."""
    if not s:
        return "?"
    d = datetime.fromisoformat(s)
    if with_time:
        d = d.astimezone(MSK)
    out = d.strftime("%d.%m")
    if d.year != datetime.now(MSK).year:
        out += f".{d.year}"         # полностью: у биржи бывает и 4202 год
    return out + (d.strftime(" %H:%M") if with_time else "")


def period(run: dict) -> str:
    """«возить 21.12–27.12»; если одной из дат нет — «возить до 31.12»."""
    a, b = run.get("start_date"), run.get("end_date")
    if a and b:
        return f"возить {short_date(a)}–{short_date(b)}"
    if b:
        return f"возить до {short_date(b)}"
    return f"возить с {short_date(a)}" if a else "срок перевозок не указан"


def short_rub(x: float) -> str:
    """600 000 ₽, 215 млн ₽."""
    if x >= 10_000_000:
        return f"{_num(round(x / 1_000_000, 1))} млн ₽"
    return rub(x)


def truck_line(tr: dict, car_types: list[dict]) -> str:
    """«Изотерм 20 т, 86 м³». Одинаковые машины пишем один раз."""
    parts = []
    for tk in tr.get("trucks") or []:
        code = int(tk.get("car_types") or 0)
        single = code & (code - 1) == 0      # один тип кузова — полным словом
        bits = [car_names(code, car_types, short=not single)]
        size = ", ".join(x for x in (
            f"{_num(tk['loading_capacity'])} т" if tk.get("loading_capacity") else "",
            f"{_num(tk['volume'])} м³" if tk.get("volume") else "") if x)
        if size:
            bits.append(size)
        text = " ".join(bits)
        if text not in parts:
            parts.append(text)
    return "; ".join(parts)


def route_lines(t: dict, geo: Geo, car_types: list[dict]) -> list[str]:
    """Строка на каждый маршрут: «Новосибирск – Красный Восток, 16 км, 1 маш.»."""
    out = []
    for tr in t.get("trips") or []:
        for r in tr.get("routes") or []:
            a = {"city": r.get("from_city_id"), "region": r.get("from_region_id"),
                 "country": r.get("from_country_id")}
            b = {"city": r.get("to_city_id"), "region": r.get("to_region_id"),
                 "country": r.get("to_country_id")}
            via = [geo.name({"city": e.get("city_id")})
                   for e in r.get("extra_points") or []]
            names = [geo.name(a), *via, geo.name(b)]
            if len(names) == 2 and names[0] == names[1]:
                line = f"{names[0]}, внутри"     # перевозки по городу или региону
            else:
                line = " – ".join(names)
            if r.get("distance"):
                line += f", {_num(r['distance'])} км"
            else:
                k = geo.crow_km(a, b)
                if k and k >= 1:
                    km = f"{int(round(k, -1)):,}".replace(",", "\u00a0")
                    line += f", ~{km} км по прямой"
            n = r.get("number_of_trucks")
            if n:
                line += f", {n} маш."
            out.append(line)
    if len(out) > MAX_ROUTES:          # бывает 40 маршрутов в одном тендере
        rest = len(out) - MAX_ROUTES
        out = out[:MAX_ROUTES] + [f"и ещё {rest} " + plural(
            rest, "маршрут", "маршрута", "маршрутов") + " — в тендере"]
    return out


def intensity(t: dict) -> str | None:
    """«3–4 в день», «20–100 т в день»."""
    lo, hi = t.get("intensity_min"), t.get("intensity_max")
    if not lo and not hi:
        return None
    per = PERIOD.get(t.get("intensity_period_id"), "")
    unit = "" if t.get("intensity_unit_id") == 1 else " " + UNIT.get(
        t.get("intensity_unit_id"), "")
    rng = f"{_num(lo)}–{_num(hi)}" if hi and lo and hi != lo else _num(hi or lo)
    return f"{rng}{unit} {per}".strip()


def price_line(p: Price, capacity: float | None = None) -> str:
    """«Старт 6 000 ₽/рейс» — ставка заказчика; «≈21 000 ₽/рейс» — наш расчёт."""
    if p.per_trip:
        if p.source == "bet":
            s = f"Старт {rub(p.per_trip)}/рейс"
        elif p.per_ton:
            s = (f"≈{rub(p.per_ton)}/т, ≈{rub(p.per_trip)}/рейс"
                 f" при {_num(capacity or 0)} т")
        else:
            s = f"≈{rub(p.per_trip)}/рейс"
        if p.per_km:
            km = round(p.per_km) if p.per_km >= 10 else round(p.per_km, 1)
            s += f", {_num(km)} ₽/км"
        if p.warning:
            s += f" ({p.warning})"
        if p.total:
            s += f", всего {short_rub(p.total)} {p.total_label}"
        return s
    if p.total:
        return f"{short_rub(p.total)} за контракт, {p.why_not}"
    return p.why_not[0].upper() + p.why_not[1:]


def new_message(t: dict, geo: Geo, car_types: list[dict], link: str) -> str:
    cargo = " ".join((t.get("cargo_type_name") or "груз не указан").split())
    head = f"**{t['id']} · {cargo}**"
    if t.get("tender_type") != 0:
        head += f" · {t.get('platform_name') or 'другая площадка'}"
    if t.get("status") == 1:
        head += " · анонс"
    lines = [head]
    lines += route_lines(t, geo, car_types) or ["Маршрут не указан"]

    # Машины, объём и частота — одной строкой.
    what = []
    for tr in t.get("trips") or []:
        w = truck_line(tr, car_types)
        if w and w not in what:
            what.append(w)
    if t.get("contract_volume"):     # объём за контракт: рейсы, тонны или м³
        what.append(amount(t["contract_volume"], t.get("contract_volume_unit_id")))
    it = intensity(t)
    if it:
        what.append(it)
    if what:
        line = ", ".join(what)
        lines.append(line[0].upper() + line[1:])

    from .price import _capacity
    lines.append(price_line(compute(t), _capacity(t)))

    acc, run = phase(t, 0), phase(t, 1)
    when = []
    if acc:
        when.append(f"приём до {short_date(acc['end_date'], True)} мск")
    if run:
        when.append(period(run))
    if when:
        line = ", ".join(when)
        lines.append(line[0].upper() + line[1:])

    tail = f"[Открыть тендер]({link})"
    subj = " ".join((t.get("tender_subject") or "").split())
    if subj:                       # описание закупки — целиком, если влезает
        room = MAX_LEN - len("\n".join(lines)) - len(tail) - 2
        if len(subj) > room:
            subj = subj[:max(room - 1, 0)].rsplit(" ", 1)[0] + "…"
        lines.append(subj)
    lines.append(tail)
    return "\n".join(lines)


# --- изменения ----------------------------------------------------------

def _key_fields(t: dict, geo: Geo, car_types: list[dict]) -> dict[str, str]:
    """Поля, об изменении которых стоит сообщить логисту."""
    p = compute(t)
    acc, run = phase(t, 0), phase(t, 1)
    return {
        "статус": STATUS.get(t.get("status"), str(t.get("status"))),
        "приём до": short_date(acc["end_date"], True) + " мск" if acc else "—",
        "возить": period(run)[len("возить "):] if run else "—",
        "сумма": f"{short_rub(p.total)}" if p.total else "—",
        "за рейс": rub(p.per_trip) if p.per_trip else "—",
        "маршрут": "; ".join(route_lines(t, geo, car_types)) or "—",
        "машины": "; ".join(truck_line(tr, car_types)
                            for tr in t.get("trips") or []) or "—",
        "груз": t.get("cargo_type_name") or "—",
        "объём": (amount(t["contract_volume"], t.get("contract_volume_unit_id"))
                  if t.get("contract_volume") else "—"),
        "частота": intensity(t) or "—",
    }


def diff(old: dict, new: dict, geo: Geo, car_types: list[dict]) -> list[str]:
    """Список «что стало (было что)» по изменившимся полям."""
    a, b = _key_fields(old, geo, car_types), _key_fields(new, geo, car_types)
    return [f"{k[0].upper()}{k[1:]} {b[k]} (было {a[k]})"
            for k in a if a[k] != b[k]]


def change_message(t: dict, changes: list[str], link: str) -> str:
    return "\n".join([f"**{t['id']} изменён**", *changes,
                      f"[Открыть тендер]({link})"])


def gone_message(tender_id: int, now: dict | None, old: dict, link: str) -> str:
    if now is None:
        what = "снят с биржи"
    elif now.get("status") == 4:
        what = "отменён"
    else:
        acc = phase(old, 0)
        end = acc and datetime.fromisoformat(acc["end_date"])
        early = end and datetime.now(timezone.utc) < end
        what = "снят досрочно, приём закрыт раньше срока" if early else "приём завершён"
    return f"**{tender_id} {what}**\n[Открыть тендер]({link})"
