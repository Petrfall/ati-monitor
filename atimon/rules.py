"""Отбор тендеров: грузы или пассажиры, страна, регион, тоннаж, кузов.

Тендеры на бирже двух видов (поле tender_type):
  0 — размещены на самой ATI.SU: заполнены маршруты, машины, объёмы,
      текстового описания нет;
  1 — собраны биржей с других площадок (РТС-тендер, B2B-Center, ТЭК-Торг
      и др.): есть текст «предмет закупки» и сумма контракта, маршрут
      часто задан только регионом.

Пассажирские перевозки распознаются по трём признакам:
  * груз «Люди» (cargo_type_id 106 в справочнике);
  * все машины тендера — автобусы (код кузова 16384);
  * слова о перевозке людей в предмете закупки или в названии груза.
Если в тексте есть и люди, и грузы («грузов и пассажиров»), тендер
остаётся: в нём есть груз, логист решит сам.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

PEOPLE_CARGO_ID = 106
BUS = 16384

_PEOPLE = re.compile(
    r"пассажир|перевоз\w*\s+(?:\w+\s+){0,2}"
    r"(?:дет|дошкол|школьник|обучающ|учащ|студент|людей|работник|"
    r"сотрудник|персонал|вахт|спортсмен|туристов|делегац|граждан|пациент|"
    r"больных|инвалид|участник)|"
    r"вахтов\w+\s+перевоз|трансфер|экскурс|такси|"
    r"подвоз\w*\s+(?:\w+\s+){0,2}(?:обучающ|дет|школьник|учащ)|"
    r"организованн\w+\s+(?:групп|перевоз)", re.I)
_CARGO = re.compile(r"груз|товар|продукц|материал|топлив|нефтепродукт|"
                    r"оборудован|почтов|ТМЦ|отход|сырь|техник", re.I)
# Не автомобильный транспорт: отсекаем, если автомобиль не назван явно.
_NOT_ROAD = re.compile(r"железнодорож|ж/д|вагон|авиа|морск|речн|"
                       r"контейнерн\w+ поезд", re.I)
_ROAD = re.compile(r"автомоб|автотранспорт|автоцистерн|грузовик|"
                   r"тягач|машин", re.I)


@dataclass
class Rules:
    countries: list[int] = field(default_factory=lambda: [1])
    regions: list[int] = field(default_factory=list)
    min_tonnage: float = 0
    max_tonnage: float = 0
    body_types: list[str] = field(default_factory=list)  # названия кузовов
    sources: list[str] = field(default_factory=lambda: ["ati", "other"])


def text_of(t: dict) -> str:
    return " ".join(x for x in (t.get("tender_subject"),
                                t.get("cargo_type_name")) if x)


def passenger_reason(t: dict) -> str | None:
    """Причина считать тендер пассажирским или None, если это груз."""
    if t.get("cargo_type_id") == PEOPLE_CARGO_ID:
        return "груз «Люди»"
    trucks = [tk for tr in t.get("trips") or [] for tk in tr.get("trucks") or []]
    if trucks and all(int(tk.get("car_types") or 0) == BUS for tk in trucks):
        return "все машины — автобусы"
    txt = text_of(t)
    if _PEOPLE.search(txt) and not _CARGO.search(txt):
        return "перевозка людей: «%s»" % _PEOPLE.search(txt).group(0)
    return None


def not_road_reason(t: dict) -> str | None:
    txt = t.get("tender_subject") or ""
    m = _NOT_ROAD.search(txt)
    if m and not _ROAD.search(txt):
        return "не автомобильная перевозка: «%s»" % m.group(0)
    return None


def points(t: dict) -> list[dict]:
    """Все точки маршрутов: {'role', 'city', 'region', 'country'}."""
    out = []
    for tr in t.get("trips") or []:
        for r in tr.get("routes") or []:
            for role in ("from", "to"):
                out.append({"role": role,
                            "city": r.get(f"{role}_city_id"),
                            "region": r.get(f"{role}_region_id"),
                            "country": r.get(f"{role}_country_id")})
            for e in r.get("extra_points") or []:
                out.append({"role": "extra", "city": e.get("city_id"),
                            "region": e.get("region_id"),
                            "country": e.get("country_id")})
    if not out and (t.get("region_id") or t.get("city_id")):
        out.append({"role": "to", "city": t.get("city_id"),
                    "region": t.get("region_id"),
                    "country": t.get("country_id")})
    return out


def body_bits(names: list[str], car_types: list[dict]) -> int:
    by_name = {c["name"].lower(): int(c["id"]) for c in car_types}
    bits = 0
    for n in names:
        if n.lower() not in by_name:
            raise ValueError(f"нет такого кузова в справочнике ATI.SU: {n}")
        bits |= by_name[n.lower()]
    return bits


def check(t: dict, rules: Rules, geo, car_types: list[dict]) -> str | None:
    """None — тендер подходит, иначе строка с причиной отказа.

    geo(point) -> (region_id, country_id) с добором по справочнику.
    """
    src = "ati" if t.get("tender_type") == 0 else "other"
    if src not in rules.sources:
        return f"источник {src} выключен в настройках"
    why = passenger_reason(t) or not_road_reason(t)
    if why:
        return why

    pts = [geo(p) for p in points(t)]
    known = [p for p in pts if p[1] is not None]
    if rules.countries:
        if not known:
            # Страну не узнали ни по одной точке: лучше показать, чем
            # пропустить. В сообщении будет «маршрут не указан».
            pass
        elif not any(c in rules.countries for _, c in known):
            return "маршрут вне выбранных стран"
    if rules.regions:
        if not any(r in rules.regions for r, _ in pts):
            return "маршрут вне выбранных регионов"

    trucks = [tk for tr in t.get("trips") or [] for tk in tr.get("trucks") or []]
    caps = [tk.get("loading_capacity") for tk in trucks
            if tk.get("loading_capacity")]
    if caps and rules.min_tonnage and max(caps) < rules.min_tonnage:
        return f"тоннаж {max(caps):g} т меньше {rules.min_tonnage:g} т"
    if caps and rules.max_tonnage and min(caps) > rules.max_tonnage:
        return f"тоннаж {min(caps):g} т больше {rules.max_tonnage:g} т"
    if rules.body_types and trucks:
        want = body_bits(rules.body_types, car_types)
        if not any(int(tk.get("car_types") or 0) & want for tk in trucks):
            return "кузов не из выбранных"
    return None
