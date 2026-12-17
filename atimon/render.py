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


def car_names(code: str | int | None, car_types: list[dict]) -> str:
    if not code:
        return "кузов не указан"
    code = int(code)
    named = {int(c["id"]): c["name"] for c in car_types}
    if code in named:
        return named[code]
    parts = [n for b, n in sorted(named.items())
             if b & (b - 1) == 0 and code & b]
    return ", ".join(parts) or f"код кузова {code}"


def _num(x: float | int) -> str:
    return f"{x:g}".replace(".", ",")


def route_lines(t: dict, geo: Geo, car_types: list[dict]) -> list[str]:
    out = []
    for tr in t.get("trips") or []:
        trucks = tr.get("trucks") or []
        truck_txt = "; ".join(
            ", ".join(x for x in (
                car_names(tk.get("car_types"), car_types),
                f"{_num(tk['loading_capacity'])} т" if tk.get("loading_capacity") else "",
                f"{_num(tk['volume'])} м³" if tk.get("volume") else "") if x)
            for tk in trucks)
        for r in tr.get("routes") or []:
            a = {"city": r.get("from_city_id"), "region": r.get("from_region_id"),
                 "country": r.get("from_country_id")}
            b = {"city": r.get("to_city_id"), "region": r.get("to_region_id"),
                 "country": r.get("to_country_id")}
            via = [geo.name({"city": e.get("city_id")})
                   for e in r.get("extra_points") or []]
            path = " → ".join([geo.name(a), *via, geo.name(b)])
            if r.get("distance"):
                dist = f"{_num(r['distance'])} км"
            else:
                k = geo.crow_km(a, b)
                dist = (f"≈{k:.0f} км по прямой, дорога длиннее"
                        if k and k >= 1 else "расстояние не указано")
            n = r.get("number_of_trucks")
            line = f"{path} · {dist}"
            if n:
                line += f" · {n} маш."
            if r.get("starting_bet_for_truck"):
                line += f" · старт {rub(r['starting_bet_for_truck'])}/маш."
            out.append(line)
        if truck_txt:
            out.append(f"Транспорт: {truck_txt}")
    return out


def intensity(t: dict) -> str | None:
    lo, hi = t.get("intensity_min"), t.get("intensity_max")
    if not lo and not hi:
        return None
    per = PERIOD.get(t.get("intensity_period_id"), "")
    top = hi or lo
    rng = f"{_num(lo)}–" if hi and lo and hi != lo else ""
    return f"{rng}{amount(top, t.get('intensity_unit_id'))} {per}".strip()


def price_lines(p: Price) -> list[str]:
    out = []
    if p.per_trip:
        s = f"💰 **≈{rub(p.per_trip)} за рейс**"
        if p.per_km:
            s += f" · {_num(round(p.per_km, 1))} ₽/км"
        out.append(s)
        out.append(f"   ({p.per_trip_how})")
    else:
        out.append(f"💰 За рейс не посчитать: {p.why_not}")
    if p.total:
        out.append(f"Контракт: {rub(p.total)} ({p.total_label})")
    return out


def new_message(t: dict, geo: Geo, car_types: list[dict], link: str) -> str:
    src = ("ATI.SU" if t.get("tender_type") == 0
           else t.get("platform_name") or "другая площадка")
    head = f"🚚 **Тендер №{t['id']}** · {src}"
    if t.get("status") == 1:
        head += " · анонс"
    lines = [head]
    subj = (t.get("tender_subject") or "").strip()
    cargo = t.get("cargo_type_name") or "груз не указан"
    lines.append(f"**{cargo}**" + (f" — {subj[:160]}" + ("…" if len(subj) > 160 else "")
                                   if subj else ""))
    lines += route_lines(t, geo, car_types) or ["Маршрут не указан"]
    vol = ""
    if t.get("contract_volume"):
        vol = ("Объём контракта: " +
               amount(t["contract_volume"], t.get("contract_volume_unit_id")))
    it = intensity(t)
    if vol or it:
        lines.append(" · ".join(x for x in (vol, f"частота {it}" if it else "") if x))
    lines += price_lines(compute(t))
    acc, run = phase(t, 0), phase(t, 1)
    if acc:
        lines.append(f"⏰ Приём предложений до **{msk(acc['end_date'])} МСК**")
    if run:
        lines.append(f"Перевозки: {msk(run['start_date'], False)} – "
                     f"{msk(run['end_date'], False)}")
    lines.append(f"[Открыть тендер]({link})")
    return "\n".join(lines)


# --- изменения ----------------------------------------------------------

def _key_fields(t: dict, geo: Geo, car_types: list[dict]) -> dict[str, str]:
    p = compute(t)
    acc, run = phase(t, 0), phase(t, 1)
    return {
        "статус": STATUS.get(t.get("status"), str(t.get("status"))),
        "приём до": msk(acc["end_date"]) + " МСК" if acc else "—",
        "перевозки": (f"{msk(run['start_date'], False)} – {msk(run['end_date'], False)}"
                      if run else "—"),
        "контракт": f"{rub(p.total)} ({p.total_label})" if p.total else "—",
        "за рейс": rub(p.per_trip) if p.per_trip else "—",
        "маршрут": " | ".join(route_lines(t, geo, car_types)) or "—",
        "груз": t.get("cargo_type_name") or "—",
        "объём": (amount(t["contract_volume"], t.get("contract_volume_unit_id"))
                  if t.get("contract_volume") else "—"),
        "частота": intensity(t) or "—",
    }


def diff(old: dict, new: dict, geo: Geo, car_types: list[dict]) -> list[str]:
    a, b = _key_fields(old, geo, car_types), _key_fields(new, geo, car_types)
    out = []
    for k in a:
        if a[k] != b[k]:
            if k == "маршрут":
                out.append("маршрут или машины изменились:\n" + b[k].replace(" | ", "\n"))
            else:
                out.append(f"{k}: {a[k]} → {b[k]}")
    return out


def change_message(t: dict, changes: list[str], link: str) -> str:
    head = f"✏️ **Тендер №{t['id']} изменён**"
    return "\n".join([head, *changes, f"[Открыть тендер]({link})"])


def gone_message(tender_id: int, now: dict | None, old: dict, link: str) -> str:
    if now is None:
        what = "снят с биржи (в поиске больше не находится)"
    elif now.get("status") == 4:
        what = "отменён заказчиком"
    else:
        acc = phase(old, 0)
        end = acc and datetime.fromisoformat(acc["end_date"])
        early = end and datetime.now(timezone.utc) < end
        what = ("снят досрочно: приём предложений закрыт до срока"
                if early else "приём предложений завершён")
    return f"⛔ **Тендер №{tender_id}** {what}\n[Открыть тендер]({link})"
