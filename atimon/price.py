"""Цена, понятная перевозчику.

Основная цифра — ₽ за рейс одной машины. Почему она:
  * перевозчик считает рейс: топливо, водитель, платные дороги, простой
    на погрузке. Сумма контракта на год и все маршруты ему ничего не
    говорит, а «за рейс» сразу сравнивается с его себестоимостью;
  * для неё на бирже есть данные: начальная ставка за машину
    (starting_bet_for_truck) или общая ставка и число машин на маршруте.
К ней — ₽/км, если биржа указала расстояние: так рейс сравнивается с
обычными ставками на бирже грузов. Расстояние не выдумываем: если его нет,
₽/км не показываем.

Что значат поля (проверено на тендерах 64057 и 64549, 17.12.2026):
  number_of_trucks         — сколько машин (рейсов) по маршруту за контракт:
                             у 64057 100 машин и «100 перевозок», у 64549
                             28 машин × 20 т = 560 т объёма контракта;
  starting_bet_for_truck   — начальная ставка за одну машину;
  cashless_with_vat / cashless_without_vat / cash
                           — ставка за весь контракт: у 64057 600 000 ₽ =
                             6 000 ₽ × 100 машин;
  contract_value           — сумма контракта у тендеров с других площадок.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Price:
    total: float | None          # сумма за контракт
    total_label: str             # «с НДС», «без НДС», «нал», «контракт»
    per_trip: float | None       # ₽ за рейс
    per_trip_how: str            # как получено, коротко
    per_km: float | None
    why_not: str | None          # почему ₽ за рейс не посчитать


def rub(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " ₽"


def _routes(t: dict) -> list[dict]:
    return [r for tr in t.get("trips") or [] for r in tr.get("routes") or []]


def compute(t: dict) -> Price:
    total, label = None, ""
    for key, lab in (("cashless_with_vat", "с НДС"),
                     ("cashless_without_vat", "без НДС"),
                     ("cash", "наличными"),
                     ("contract_value", "начальная цена на площадке")):
        if t.get(key):
            total, label = float(t[key]), lab
            break

    routes = _routes(t)
    bets = [r["starting_bet_for_truck"] for r in routes
            if r.get("starting_bet_for_truck")]
    trucks = [r.get("number_of_trucks") or 0 for r in routes]
    dists = [r.get("distance") for r in routes]

    per_trip, how, why = None, "", None
    if len(bets) == len(routes) and routes:
        # Ставка за машину указана по каждому маршруту.
        if len(set(bets)) == 1:
            per_trip, how = float(bets[0]), "начальная ставка за машину"
        else:
            per_trip = sum(b * n for b, n in zip(bets, trucks)) / max(sum(trucks), 1)
            how = "средняя начальная ставка по маршрутам"
    elif total and sum(trucks) > 0 and all(trucks):
        per_trip = total / sum(trucks)
        how = f"{rub(total)} {label} ÷ {sum(trucks)} машин"
    elif not total:
        why = "заказчик не указал ни ставку, ни сумму контракта"
    elif not any(trucks):
        why = "указана только сумма контракта, число рейсов неизвестно"
    else:
        why = "не по всем маршрутам указано число машин"

    per_km = None
    if per_trip and len(routes) == 1 and dists[0] and dists[0] > 0:
        per_km = per_trip / dists[0]
    return Price(total, label, per_trip, how, per_km, why)
