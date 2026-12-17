"""Цена, понятная перевозчику.

Главная цифра — ₽ за рейс. Перевозчик считает рейс: топливо, водитель,
платные дороги, простой. Сумма контракта на год ему ничего не говорит,
а цену рейса он сразу сравнит со своей себестоимостью. Если биржа знает
расстояние, рядом ставим ₽/км — так рейс сравнивается с обычными
ставками на бирже грузов. Расстояние сами не придумываем.

Что значат поля биржи (документации нет, выведено из данных и сверено
с карточкой на сайте):
  contract_volume + unit 1  — сколько рейсов («перевозок») за контракт;
  contract_volume + unit 2  — сколько тонн за контракт;
  number_of_trucks          — сколько машин нужно на маршруте
                              (у 26714: 1 машина, 312 рейсов);
  starting_bet_for_truck    — начальная ставка за рейс одной машины
                              (у 64057: 6 000 ₽ × 100 рейсов = 600 000 ₽);
  cashless_with_vat / cashless_without_vat / cash
                            — ставка за весь контракт (сайт пишет
                              «600 000 ₽ с НДС»);
  contract_value            — начальная цена у тендеров с госплощадок.

Порядок расчёта цены рейса:
  1. есть начальная ставка за машину — берём её;
  2. есть сумма и число рейсов — сумма ÷ рейсы;
  3. есть сумма и тонны — ₽ за тонну, и рейс при полной загрузке машины;
  4. иначе честно пишем, чего не хватает.
"""
from __future__ import annotations

from dataclasses import dataclass

# Меньше этого за рейс не бывает: такие числа — заглушки вроде «1 ₽».
MIN_TRIP = 500
MIN_TOTAL = 1000
MIN_KM = 10           # ₽/км: дешевле не возят даже попутно


@dataclass
class Price:
    total: float | None       # сумма за контракт
    total_label: str          # «с НДС», «без НДС», «наличными», «начальная цена»
    per_trip: float | None    # ₽ за рейс
    source: str               # "bet" — ставка заказчика, "calc" — наш расчёт
    per_km: float | None
    per_ton: float | None
    why_not: str | None       # почему цену рейса не посчитать
    warning: str | None       # цифра есть, но выглядит странно


def rub(x: float) -> str:
    """6 000 ₽ — с неразрывными пробелами, чтобы не переносилось."""
    return f"{x:,.0f}".replace(",", " ") + " ₽"


def _routes(t: dict) -> list[dict]:
    return [r for tr in t.get("trips") or [] for r in tr.get("routes") or []]


def _capacity(t: dict) -> float | None:
    caps = [tk.get("loading_capacity") for tr in t.get("trips") or []
            for tk in tr.get("trucks") or [] if tk.get("loading_capacity")]
    return max(caps) if caps else None


def compute(t: dict) -> Price:
    # Сумма за контракт: первое заполненное поле.
    total, label = None, ""
    for key, lab in (("cashless_with_vat", "с НДС"),
                     ("cashless_without_vat", "без НДС"),
                     ("cash", "наличными"),
                     ("contract_value", "начальная цена")):
        if t.get(key):
            total, label = float(t[key]), lab
            break
    placeholder = total is not None and total < MIN_TOTAL
    if placeholder:
        total = None            # «1 ₽» — заглушка, считать по ней нельзя

    routes = _routes(t)
    bets = [r["starting_bet_for_truck"] for r in routes
            if r.get("starting_bet_for_truck")]
    unit, volume = t.get("contract_volume_unit_id"), t.get("contract_volume") or 0
    trips = volume if unit == 1 and volume > 0 else None
    tons = volume if unit == 2 and volume > 0 else None

    per_trip = per_ton = None
    source = ""
    if bets:
        per_trip, source = min(bets), "bet"     # при разных ставках — меньшая
    elif total and trips:
        per_trip, source = total / trips, "calc"
    elif total and tons:
        per_ton = total / tons
        cap = _capacity(t)
        if cap:
            per_trip, source = per_ton * cap, "calc"

    why = None
    if per_trip is None:
        if placeholder:
            why = "цена указана символически (меньше 1 000 ₽)"
        elif not total:
            why = "цена не указана"
        else:
            why = "число рейсов не указано, цену рейса не посчитать"

    per_km = None
    dists = [r.get("distance") for r in routes]
    if per_trip and len(routes) == 1 and dists[0] and dists[0] > 0:
        per_km = per_trip / dists[0]

    # Цифра есть, но такой цены не бывает: скорее всего, заказчик ошибся
    # в поле. Показываем как есть и просим проверить.
    warning = None
    if (per_trip is not None and per_trip < MIN_TRIP) or (
            per_km is not None and per_km < MIN_KM):
        warning = "подозрительно мало, проверьте в тендере"
    return Price(total, label, per_trip, source, per_km, per_ton, why, warning)
