"""Review supplied sheet data. No implicit OCR, approved circuits or file writes."""

import re
from collections import Counter
from typing import Annotated, Literal

from pydantic import Field, NonNegativeInt, model_validator

from .model import XY, Key, Strict
from .schedule_review import Schedule, check_companions, check_schedule

Text = Annotated[str, Field(min_length=1, max_length=1800)]
Bound = tuple[float, float, float, float]


class Heading(Strict):
    text: Text
    bbox: Bound = Field(description="Left, top, right, bottom in printed mm from top left")

    @model_validator(mode="after")
    def ordered(self):
        x, y, x1, y1 = self.bbox
        if x1 <= x or y1 <= y:
            raise ValueError("Check heading extent and coordinate order")
        return self


class Stroke(Strict):
    start: XY
    end: XY
    role: Literal[
        "unknown", "decorative", "table", "dimension", "leader", "frame", "circuit", "required"
    ] = "unknown"


class DrawnTerminal(Strict):
    """Values read from the plotted sheet independently of manufacturer data."""

    pin: Key = Field(description="Обозначение вывода с колодкой, если она есть")
    label: Key = Field(description="Назначение или маркировка вывода на чертеже")
    connected: bool = Field(description="Линия доходит до вывода на изображении прибора")
    destination: Key = Field(description="Позиция второго прибора с учётом переходов между листами")


class DevicePin(Strict):
    tag: Key
    model: Key | None = None
    pin: Key | None = None
    manual: Text | None = Field(None, description="Документ изготовителя, редакция")
    locator: Text | None = Field(None, description="Страница, рисунок или таблица")
    allowed: list[Key] = Field(
        default_factory=list, description="Обозначения из документа для данного исполнения"
    )
    reserved: bool = False
    manual_label: Key | None = Field(None, description="Функция вывода с полярностью по РЭ")
    drawn: DrawnTerminal | None = None


class Wire(Strict):
    id: Key
    source: DevicePin
    target: DevicePin
    core: Key | None = None
    signal: Key | None = None
    permitted_cores: list[Key] = Field(
        default_factory=list, description="Допустимые проводники этой цепи по документации изготовителя"
    )
    basis: Text | None = None
    rationale: Text | None = None
    check: Text | None = None
    unresolved: list[Text] = []


class Symbol(Strict):
    function: Key
    used: Key
    legend: Key | None = None
    reference: Text | None = None
    expected: Key | None = None


class PrintedTotal(Strict):
    location: Key = Field(description="Лист, строка или заголовок")
    unit: Key = Field(description="Единица счётных позиций")
    quantities: dict[Key, NonNegativeInt] = Field(
        min_length=1,
        max_length=5000,
        description="Различимые строки исходной ведомости без промежуточных итогов",
    )
    displayed: NonNegativeInt = Field(description="Число на проверяемом отпечатке")


class SystemLink(Strict):
    source: Key
    target: Key
    function: Key = Field(description="Тип связи, интерфейс или назначение сигнала")


class CircuitBand(Strict):
    """Column or row bounded by the ruling on the actual print."""

    ref: Key
    lower: float
    upper: float
    marks: dict[Key, float] = Field(max_length=100)

    @model_validator(mode="after")
    def ordered(self):
        if self.lower >= self.upper:
            raise ValueError("Укажите границы графы или строки по возрастанию")
        return self


class Alignment(Strict):
    axis: Literal["x", "y"]
    required: list[Key] = Field(min_length=1, max_length=100)
    bands: list[CircuitBand] = Field(min_length=1, max_length=500)


class Diagram(Heading):
    """Отдельное поле на отпечатке. Размеры в миллиметрах, отсчёт от левого верхнего угла."""

    kind: Literal["structure", "connection", "schematic"]
    alignment: Alignment | None = None
    links: list[SystemLink] = Field(default_factory=list, max_length=5000)
    wires: list[Wire] = Field(default_factory=list, max_length=5000)
    circuit_refs: list[Key] = Field(
        default_factory=list, description="Обозначения показанных цепей принципиальной схемы"
    )


def check_alignment(d, flag):
    a = d.alignment
    low, high = d.bbox[::2] if a.axis == "x" else d.bbox[1::2]
    assigned = set()
    end = low
    for band in sorted(a.bands, key=lambda x: x.lower):
        loc = f"{d.text} / {band.ref}"
        if band.ref in assigned:
            flag("BAND_DUPLICATE", loc, "Цепь повторяется в разных полосах схемы")
        assigned.add(band.ref)
        if band.lower < low or band.upper > high:
            flag("BAND_OUTSIDE", loc, "Проверить границы поля схемы")
        if band.lower < end and band.lower >= low:
            flag("BAND_OVERLAP", loc, "Соседние строки или графы перекрываются")
        end = max(end, band.upper)
        for key in a.required:
            if key not in band.marks:
                flag("BAND_MISSING", loc, key)
        for key, pos in band.marks.items():
            if not band.lower < pos < band.upper:
                flag(
                    "BAND_SHIFT",
                    loc,
                    f"{key} — {a.axis} = {pos:g} мм, границы {band.lower:g}…{band.upper:g} мм",
                )
    if d.kind == "schematic":
        for tag in sorted(assigned ^ set(d.circuit_refs)):
            flag("BAND_REF", d.text, tag)


def check_diagrams(diagrams, protected, flag):
    for i, d in enumerate(diagrams):
        area = d.text
        x, y, x1, y1 = d.bbox
        if d.alignment:
            check_alignment(d, flag)
        for zone in protected:
            a, b, a1, b1 = zone.bbox
            if max(x, a) < min(x1, a1) and max(y, b) < min(y1, b1):
                flag("DIAGRAM_PROTECTED", area, f"Наложение на поле «{zone.text}»")
        for other in diagrams[:i]:
            a, b, a1, b1 = other.bbox
            if max(x, a) < min(x1, a1) and max(y, b) < min(y1, b1):
                flag("DIAGRAM_OVERLAP", area, f"Поля схем пересекаются с «{other.text}»")
        title = area.casefold()
        structure = "структурн" in title
        connection = "подключен" in title or "расключен" in title
        schematic = "принципиальн" in title
        if (
            (structure and d.kind != "structure")
            or (connection and d.kind != "connection")
            or (schematic and d.kind != "schematic")
        ):
            flag("DIAGRAM_TITLE", area, "Сверить название поля с видом схемы")
        if d.kind == "structure":
            if not d.links:
                flag("NO_STRUCTURE", area, "Указать состав системы и связи между устройствами")
            if d.wires:
                flag("TERMINALS_IN_STRUCTURE", area, "Выделить подключения в отдельное поле")
        if d.kind == "connection" and not d.wires:
            flag("NO_WIRING", area, "Указать цепи с выводами обоих концов именно в этом поле")
        if d.kind == "schematic" and not d.circuit_refs:
            flag("NO_CIRCUITS", area, "Сверить цепи принципиальной схемы, включая питание и защиту")


class SheetCheck(Strict):
    protected: list[Heading] = Field(default_factory=list, max_length=100)
    diagrams: list[Diagram] = Field(default_factory=list, max_length=100)
    sheet: Key
    headings: list[Heading] = []
    strokes: list[Stroke] = []
    notes: list[Text] = []
    symbols: list[Symbol] = []
    wires: list[Wire] = []
    cable_cores: dict[Key, list[Key]] = Field(
        default_factory=dict,
        description="Кабель по КЖ и его проводники по спецификации, включая резерв",
    )
    connection_sheet: bool = False
    totals: list[PrintedTotal] = Field(default_factory=list, max_length=500)
    schedules: list[Schedule] = Field(default_factory=list)


def review(data: SheetCheck):
    issues = []

    def flag(code, item, detail, severity="open"):
        issues.append(dict(code=code, item=item, detail=detail, severity=severity))

    if not any(
        (
            data.diagrams,
            data.headings,
            data.notes,
            data.symbols,
            data.wires,
            data.connection_sheet,
            data.schedules,
            data.totals,
        )
    ):
        flag("NO_INPUT", data.sheet, "Нет проверяемых данных")
    for total in data.totals:
        expected = sum(total.quantities.values())
        if expected != total.displayed:
            flag(
                "PRINTED_TOTAL",
                total.location,
                f"Указано {total.displayed} {total.unit}, сумма строк {expected} {total.unit}",
            )
    for schedule in data.schedules:
        check_schedule(schedule, flag)
    check_companions(data.schedules, flag)
    if data.headings and not data.strokes:
        flag("NO_STROKES", data.sheet, "Графика для проверки заголовков не передана", "review")
    for heading in data.headings:
        left, _, r, b = heading.bbox
        for line in data.strokes:
            if line.role not in {"unknown", "decorative"}:
                continue
            (x, y), (xx, yy) = line.start, line.end
            overlap = min(r, max(x, xx)) - max(left, min(x, xx))
            if abs(y - yy) <= 0.15 and -0.3 <= (y + yy) / 2 - b <= 4 and overlap >= 0.75 * (r - left):
                flag(
                    "HEADING_RULE", heading.text, "Проверить назначение линии под заголовком", "review"
                )
                break
    notes = [" ".join(n.casefold().split()).rstrip(".") for n in data.notes]
    for note, count in Counter(notes).items():
        if count > 1:
            flag("REPEAT", note, f"Повторов на листе — {count}", "review")
        if re.search(
            r"на (?:этой схеме|данном листе) показан|читать по строк|нейросет|как видим|в рамках данного проекта|координаты в системе dwg",
            note,
        ):
            flag("WORDING", note, "Оставить действие, условие, параметр или ссылку", "review")
    for s in data.symbols:
        if s.used != s.legend:
            flag("LEGEND", s.function, "Блок на плане отсутствует в легенде или отличается от неё")
        if not s.reference or not s.expected:
            flag("SYMBOL_BASIS", s.function, "Указать источник и эталон УГО для этого вида чертежа")
        elif s.used != s.expected:
            flag("SYMBOL_MISMATCH", s.function, "Проверить УГО по " + s.reference)
    check_diagrams(data.diagrams, data.protected, flag)
    fields = [(wire, d.kind == "connection") for d in data.diagrams for wire in d.wires]
    if (
        data.connection_sheet
        and not data.wires
        and not any(d.kind == "connection" for d in data.diagrams)
    ):
        flag("NO_WIRING", data.sheet, "Для схемы подключения нужны цепи с выводами обоих концов")
    seen = set()
    for w, connection in [(wire, data.connection_sheet) for wire in data.wires] + fields:
        missing = [s for s in ("core", "signal", "basis", "rationale", "check") if not getattr(w, s)]
        if missing:
            flag("DECISION", w.id, ", ".join(missing))
        if w.unresolved:
            flag("OPEN", w.id, " / ".join(w.unresolved))
        if data.cable_cores and w.id not in data.cable_cores:
            flag("CABLE_ABSENT", w.id, "Кабеля нет в переданном журнале")
        elif w.core and w.id in data.cable_cores and w.core not in data.cable_cores[w.id]:
            flag("MISSING_CORE", w.id, w.core)
        if w.core and w.permitted_cores and w.core not in w.permitted_cores:
            flag("CORE_ROLE", w.id, "Назначение проводника не соответствует документации на изделие")
        pair = (w.id, w.core)
        if w.core and pair in seen:
            flag("CORE_REPEAT", w.id, w.core, "review")
        seen.add(pair)
        for side, endpoint in (("source", w.source), ("target", w.target)):
            item = f"{w.id} / {side} / {endpoint.tag}"
            if connection or endpoint.drawn is not None:
                if not endpoint.manual_label:
                    flag("NO_PIN_LABEL", item, "Не указано назначение вывода по паспорту или РЭ")
                terminal = endpoint.drawn
                if terminal is None:
                    flag("NO_TERMINAL", item, "Нет данных о выводе на печатной схеме")
                else:
                    if terminal.pin != endpoint.pin:
                        flag("DRAWN_PIN", item, terminal.pin)
                    if endpoint.manual_label and terminal.label != endpoint.manual_label:
                        flag("DRAWN_LABEL", item, terminal.label)
                    if not terminal.connected:
                        flag("WIRE_GAP", item, "Линия не доведена до вывода")
                    other = w.target if side == "source" else w.source
                    if terminal.destination != other.tag:
                        flag("DESTINATION", item, terminal.destination)
            if endpoint.reserved:
                flag("RESERVED", item, "Резерв включён в рабочую цепь")
            absent = [
                s for s in ("model", "pin", "manual", "locator", "allowed") if not getattr(endpoint, s)
            ]
            if absent:
                flag("PIN_EVIDENCE", item, ", ".join(absent))
            if endpoint.pin and endpoint.allowed and endpoint.pin not in endpoint.allowed:
                flag("PIN_MISMATCH", item, endpoint.pin)
    return dict(
        sheet=data.sheet,
        findings=issues,
        review_required=bool(issues),
        counts={name: len(getattr(data, name)) for name in ("headings", "strokes", "notes", "symbols")}
        | {"wires": len(data.wires) + len(fields), "diagrams": len(data.diagrams)},
        scope="Только переданные данные. Требуются сверка первоисточников, совместимости, графики и печатного листа.",
    )
