"""Reconcile one register of outgoing devices with independent drawing readings."""

from collections import Counter
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from .model import Key, Strict

NonNeg = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=10)]
Positive = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=10)]
Count = Annotated[int, Field(strict=True, ge=0)]
Phase = Literal["L1", "L2", "L3", "3P"]
Base = Literal["min", "mean", "max"]
PHASES = ("L1", "L2", "L3")


class Circuit(Strict):
    breaker: Key
    sku: Key
    spare: StrictBool = False
    group: Key | None = None
    phase: Phase | None = None
    kw: NonNeg | None = None
    demand: Annotated[NonNeg, Field(le=1)] | None = None
    pf: Annotated[Positive, Field(le=1)] | None = None
    demand_kvar: Annotated[Decimal, Field(max_digits=18, decimal_places=10)] | None = None

    @model_validator(mode="after")
    def check_load(self):
        values = (self.group, self.phase, self.kw, self.demand)
        if self.spare and any(x is not None for x in (*values, self.pf, self.demand_kvar)):
            raise ValueError("Для свободного аппарата укажите только позицию, артикул и spare=true")
        if not self.spare and None in values:
            raise ValueError("Укажите группу, фазу, установленную мощность и коэффициент спроса")
        return self


class Panel(Strict):
    id: Key
    supply: Phase
    direct_only: StrictBool = Field(
        False, description="Выборка прямых линий без общей нагрузки и резерва щита"
    )
    circuits: list[Circuit] = Field(min_length=1, max_length=1000)
    limit_a: Positive | None = None
    din_total: Annotated[Count, Field(gt=0)] | None = None
    din_used: Count | None = None
    replace_at_input: StrictBool = Field(
        False, description="В режимах нужна входная мощность преобразователя"
    )

    @model_validator(mode="after")
    def check_board(self):
        if self.direct_only and (
            self.limit_a is not None
            or self.din_total is not None
            or any(c.spare for c in self.circuits)
        ):
            raise ValueError("Для выборки прямых линий не проверяют общий ввод, резерв и корпус")
        if (self.din_used is None) != (self.din_total is None):
            raise ValueError("Задайте вместе полную и занятую ёмкость корпуса в модулях")
        for field in ("breaker", "group"):
            ids = [getattr(c, field) for c in self.circuits if getattr(c, field) is not None]
            if len(set(ids)) != len(ids):
                raise ValueError(f"{self.id} — повтор {field}")
        if self.supply != "3P" and any(c.phase not in (None, self.supply) for c in self.circuits):
            raise ValueError(f"{self.id} — фаза группы не соответствует однофазному вводу")
        return self


class Spread(Strict):
    base: Base
    maximum_pct: NonNeg


class Feed(Strict):
    boards: list[Key] = Field(max_length=250)
    limit_kw: Positive | None = None
    extra_kw: NonNeg | None = Field(description="Прочая одновременная нагрузка. Неизвестная — null")


class Mode(Strict):
    id: Key
    evidence: Key
    feeds: dict[Key, Feed] = Field(min_length=1, max_length=100)
    disconnected: list[Key] = Field(default_factory=list, max_length=250)
    input_kw: dict[Key, NonNeg | None] = Field(default_factory=dict, max_length=250)


class Reading(Strict):
    """One position read from a single-line drawing or other independent copy."""

    breaker: Key
    group: Key | None
    phase: Phase | None
    sku: Key | None = None
    kw: NonNeg | None = None
    current_a: NonNeg | None = None
    demand_kw: NonNeg | None = None


class Sheet(Strict):
    source: Key
    board: Key
    installed_kw: NonNeg | None
    demand_kw: NonNeg
    highest_a: NonNeg
    apparent_kva: NonNeg | None = None
    phase_digits: Annotated[int, Field(ge=0, le=6)] | None = None
    phase_a: tuple[NonNeg, NonNeg, NonNeg] | None = None
    kw_digits: Annotated[int, Field(ge=0, le=6)] = 2
    amp_digits: Annotated[int, Field(ge=0, le=6)] = 2
    lines: list[Reading] = Field(min_length=1, max_length=1000)


class View(Strict):
    name: Key
    sheets: list[Sheet] = Field(min_length=1, max_length=2000)


class PanelReview(Strict):
    evidence: Key
    method: Literal["current_sum", "phase_pq"]
    line_neutral_v: Positive
    panels: list[Panel] = Field(min_length=1, max_length=250)
    phase_spread: Spread | None = None
    feed_spread: Spread | None = None
    min_spare_pct: Annotated[NonNeg, Field(le=100)] | None = None
    min_free_pct: Annotated[NonNeg, Field(le=100)] | None = None
    views: list[View] = Field(default_factory=list, max_length=12)
    spec_quantities: dict[Key, Count] | None = None
    modes: list[Mode] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def unique(self):
        for panel in self.panels:
            for c in panel.circuits:
                if c.spare:
                    continue
                pq = self.method == "phase_pq"
                has_pq = c.demand_kvar is not None and c.pf is None
                has_pf = c.pf is not None and c.demand_kvar is None
                if not (has_pq if pq else has_pf):
                    raise ValueError(
                        f"{panel.id} / {c.breaker} — для current_sum задайте только pf, для phase_pq только расчётную demand_kvar со знаком"
                    )
        for names in (
            [p.id for p in self.panels],
            [m.id for m in self.modes],
            [v.name for v in self.views],
        ):
            if len(set(names)) != len(names):
                raise ValueError(
                    "Обозначения щитов, режимов и видов должны быть уникальны в своём перечне"
                )
        return self


def _number(value, digits=6):
    """Half-up for nonnegative drawing readings. Limits use unrounded fractions."""
    if value is None:
        return None
    n = abs(value) * 10**digits + Fraction(1, 2)
    return (1 if value >= 0 else -1) * int(n) / 10**digits


def _spread(values, rule, flag, code, **where):
    if rule is None:
        return None
    if len(values) < 2:
        flag("TOO_FEW_FEEDS", **where)
        return None
    lo, hi = min(values), max(values)
    base = {"min": lo, "mean": sum(values) / len(values), "max": hi}[rule.base]
    if not base:
        flag("ZERO_BASE", **where)
        return None
    pct = 100 * (hi - lo) / base
    if pct > rule.maximum_pct:
        flag(code, actual_pct=_number(pct), limit_pct=float(rule.maximum_pct), base=rule.base, **where)
    return pct


def _hypot(p, q):
    # Keep radicals at high precision until the print comparison.
    sq = p * p + q * q
    with localcontext() as ctx:
        ctx.prec = 50
        return Fraction((Decimal(sq.numerator) / sq.denominator).sqrt())


def _calculate(panel, data, flag):
    p = panel.id
    installed = power = apparent = Fraction(0)
    phases = dict.fromkeys(PHASES, Fraction(0))
    active = phases.copy()
    reactive = phases.copy()
    pq = data.method == "phase_pq"
    currents = {}
    loads = {}
    spare = 0
    for c in panel.circuits:
        if c.spare:
            spare += 1
            continue
        installed += Fraction(c.kw)
        kw = Fraction(c.kw) * Fraction(c.demand)
        loads[c.breaker] = kw
        kvar = Fraction(c.demand_kvar) if pq else Fraction(0)
        kva = _hypot(kw, kvar) if pq else kw / Fraction(c.pf)
        power += kw
        apparent += kva
        legs = PHASES if c.phase == "3P" else (c.phase,)
        amps = 1000 * kva / (len(legs) * Fraction(data.line_neutral_v))
        currents[c.breaker] = amps
        for leg in legs:
            phases[leg] += amps
            active[leg] += kw / len(legs)
            reactive[leg] += kvar / len(legs)
    if pq:
        phases = {
            leg: 1000 * _hypot(active[leg], reactive[leg]) / Fraction(data.line_neutral_v)
            for leg in PHASES
        }
        apparent = _hypot(power, sum(reactive.values()))
    high = max(phases.values())
    margin = Fraction(panel.limit_a) - high if panel.limit_a else None
    if margin is not None and margin < 0:
        flag("CURRENT_LIMIT", board=p, limit_a=float(panel.limit_a), actual_a=_number(high, 9))
    spread = None
    if panel.supply == "3P" and not panel.direct_only:
        spread = _spread(phases.values(), data.phase_spread, flag, "PHASE_SPREAD", board=p)
    share = Fraction(100 * spare, len(panel.circuits))
    if not panel.direct_only and data.min_spare_pct is not None and share < data.min_spare_pct:
        flag(
            "SPARE_DEVICES", board=p, actual_pct=_number(share), required_pct=float(data.min_spare_pct)
        )
    free = None
    if panel.din_total is not None:
        free = Fraction(100 * (panel.din_total - panel.din_used), panel.din_total)
        if free < (data.min_free_pct or 0):
            flag(
                "DIN_SPACE",
                board=p,
                actual_pct=_number(free),
                required_pct=float(data.min_free_pct or 0),
            )
    elif data.min_free_pct is not None and not panel.direct_only:
        flag("NO_DIN_DATA", board=p)
    return dict(
        direct_only=panel.direct_only,
        limit_a=float(panel.limit_a) if panel.limit_a else None,
        installed_kw=installed,
        demand_kw=power,
        apparent_kva=apparent,
        phase_a=phases,
        phase_kw=active,
        phase_kvar=reactive if pq else None,
        highest_a=high,
        margin_a=margin,
        spread_pct=spread,
        spare_pct=None if panel.direct_only else share,
        free_pct=free,
        current_a=currents,
        circuit_kw=loads,
        devices=len(panel.circuits),
        spare=spare,
    )


def _check_view(view, calculations, positions, flag):
    seen = set()
    pages = set()
    for sheet in view.sheets:
        p = sheet.board
        where = dict(view=view.name, source=sheet.source, board=p)
        if p not in calculations:
            flag("UNKNOWN_BOARD", **where)
            continue
        if (p, sheet.source) in pages:
            flag("DUPLICATE_SHEET", **where)
        pages.add((p, sheet.source))
        calc = calculations[p]

        def compare(field, ref, actual, **extra):
            if isinstance(ref, Fraction):
                digits = sheet.amp_digits if field.endswith("_a") else sheet.kw_digits
                if field in ("L1_a", "L2_a", "L3_a") and sheet.phase_digits is not None:
                    digits = sheet.phase_digits
                ref = _number(ref, digits)
            if isinstance(actual, Decimal):
                actual = float(actual)
            if ref != actual:
                flag("PRINT_MISMATCH", field=field, expected=ref, actual=actual, **where, **extra)

        for name in ("installed_kw", "demand_kw", "highest_a"):
            if name == "installed_kw" and calc["direct_only"] and sheet.installed_kw is None:
                continue
            compare(name, calc[name], getattr(sheet, name))
        if sheet.apparent_kva is not None:
            compare("apparent_kva", calc["apparent_kva"], sheet.apparent_kva)
        if sheet.phase_a is not None:
            for leg, actual in zip(PHASES, sheet.phase_a, strict=True):
                compare(leg + "_a", calc["phase_a"][leg], actual)
        for row in sheet.lines:
            key = p, row.breaker
            if key not in positions:
                flag("EXTRA_DEVICE", breaker=row.breaker, **where)
                continue
            if key in seen:
                flag("DUPLICATE_DEVICE", breaker=row.breaker, **where)
            seen.add(key)
            c = positions[key]
            for field in ("group", "phase", "sku", "kw", "current_a", "demand_kw"):
                value = getattr(row, field)
                if value is None and field not in ("group", "phase"):
                    continue
                if field in ("current_a", "demand_kw"):
                    want = calc["current_a" if field == "current_a" else "circuit_kw"].get(row.breaker)
                else:
                    want = getattr(c, field)
                if isinstance(want, Decimal):
                    want = Fraction(want)
                compare(field, want, value, breaker=row.breaker)
    for p, tag in sorted(positions.keys() - seen):
        flag("MISSING_DEVICE", view=view.name, board=p, breaker=tag)


def _mode(mode, data, calc, flag):
    active = [p for f in mode.feeds.values() for p in f.boards]
    counts = Counter([*active, *mode.disconnected])
    inputs = {p.id for p in data.panels if p.replace_at_input} & set(active)
    valid = True
    for p in sorted(counts.keys() | calc.keys()):
        if counts[p] != 1 or p not in calc:
            valid = False
            flag("FEED_ASSIGNMENT", mode=mode.id, board=p, count=counts[p], known=p in calc)
    for p in sorted(mode.input_kw.keys() - inputs):
        valid = False
        flag("UNEXPECTED_INPUT", mode=mode.id, board=p)
    for p in sorted(inputs):
        if mode.input_kw.get(p) is None:
            flag("UNKNOWN_INPUT", mode=mode.id, board=p)
    loads = {}
    for name, f in mode.feeds.items():
        if f.extra_kw is None:
            flag("UNKNOWN_EXTERNAL", mode=mode.id, feed=name)
        if (
            not valid
            or f.extra_kw is None
            or any(p in inputs and mode.input_kw.get(p) is None for p in f.boards)
        ):
            loads[name] = None
            continue
        loads[name] = Fraction(f.extra_kw) + sum(
            Fraction(mode.input_kw[p]) if p in inputs else calc[p]["demand_kw"] for p in f.boards
        )
        if f.limit_kw is not None and loads[name] > f.limit_kw:
            flag(
                "FEED_LIMIT",
                mode=mode.id,
                feed=name,
                actual_kw=_number(loads[name], 9),
                limit_kw=float(f.limit_kw),
            )
    spread = None
    if None not in loads.values():
        spread = _spread(loads.values(), data.feed_spread, flag, "FEED_SPREAD", mode=mode.id)
    return dict(feeds_kw={k: _number(v) for k, v in loads.items()}, spread_pct=_number(spread))


def check(data: PanelReview) -> dict:
    findings = []
    total = 0

    def flag(code, **details):
        nonlocal total
        total += 1
        if len(findings) < 250:
            findings.append(dict(code=code, **details))

    calc = {p.id: _calculate(p, data, flag) for p in data.panels}
    positions = {(p.id, c.breaker): c for p in data.panels for c in p.circuits}
    for view in data.views:
        _check_view(view, calc, positions, flag)
    quantities = Counter(c.sku for c in positions.values())
    if data.spec_quantities is not None:
        for sku in sorted(quantities.keys() | data.spec_quantities.keys()):
            actual = data.spec_quantities.get(sku, 0)
            if quantities[sku] != actual:
                flag("SPEC_QUANTITY", sku=sku, expected=quantities[sku], actual=actual)
    if data.feed_spread and not data.modes:
        flag("NO_MODES")
    modes = {m.id: _mode(m, data, calc, flag) for m in data.modes}
    boards = {}
    for p, results in calc.items():
        boards[p] = {
            k: {n: _number(a) for n, a in v.items()}
            if isinstance(v, dict)
            else _number(v)
            if isinstance(v, Fraction)
            else v
            for k, v in results.items()
        }
    return dict(
        evidence=data.evidence,
        method=data.method,
        status="review" if findings else "ok",
        findings=findings,
        count=total,
        truncated=total > len(findings),
        boards=boards,
        modes=modes,
        quantities=dict(quantities),
        views=[v.name for v in data.views],
        spec_checked=data.spec_quantities is not None,
        scope="Проверены только переданные данные и заданные пределы. Выбор защиты, токи КЗ и селективность требуют отдельного расчёта.",
    )
