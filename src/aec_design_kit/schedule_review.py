"""Check the supplied table structure against a specified edition and form."""

import re
from decimal import Decimal
from typing import Literal

from pydantic import Field

from .model import Key, Strict

_SPEC = [
    "Поз.",
    "Наименование и техническая характеристика",
    "Тип, марка, обозначение документа, опросного листа",
    "Код продукции",
    "Поставщик",
    "Ед. измерения",
    "Кол.",
    "Масса 1 ед., кг",
    "Примечание",
]
_ROUTE = ["Трасса / Начало", "Трасса / Конец"]
_SECTION = ["Участок трассы кабеля, провода"]
_COMM = ["Маркировка кабеля", *_ROUTE]
_CABLE = ["Кабель, провод / " + c for c in ("Марка", "Число и сечение жил, напряжение", "Длина, м")]
_PATH = [
    "Проход трассы (способ прокладки) / " + c
    for c in ("Обозначение (маркировка)", "Характеристики", "Длина, м")
]
_POWER = ["Обозначение кабеля, провода", *_ROUTE]
_PIPE = ["Проход через / Трубу / " + c for c in ("Обозначение", "Диаметр по стандарту, мм", "Длина, м")]
_AS_BUILT = [
    "Кабель, провод / " + group + " / " + c
    for group in ("по проекту", "проложен")
    for c in ("Марка", "Кол., число и сечение жил", "Длина, м")
]
FORMS = {
    ("21.110-2013", 1): _SPEC,
    ("Р 70444-2022", 1): _COMM + _CABLE + _PATH,
    ("Р 70444-2022", 2): _COMM + _CABLE,
    ("Р 70444-2022", 3): _COMM + _SECTION + _CABLE,
    ("21.613-2014", 6): _POWER + _PIPE + ["Проход через / Протяжной ящик №"] + _AS_BUILT,
    ("21.613-2014", 7): _POWER + _SECTION + _AS_BUILT,
}


class Schedule(Strict):
    standard: Key = Field(
        description="Обозначение ГОСТ с годом или «Проектная форма» для адресной ведомости"
    )
    form: int = Field(ge=1)
    title: Key
    basis: Key | None = Field(None, description="Пункт, применимость формы, согласование")
    agreement: Key | None = None
    companion: Key | None = None
    method: Literal["routes", "pipes", "other"] | None = None
    headers: list[Key] = Field(max_length=100, description="По порядку слева направо, ярусы через /")
    rows: list[list[str]] = Field(default_factory=list, max_length=5000)
    # Hash independently normalized rows of each rendition, never the source file itself.
    row_hashes: dict[Key, Key] = Field(default_factory=dict)


def norm(value: str):
    return re.sub(r"\s+", "", value.casefold().replace("—", "-").replace("–", "-").replace("ё", "е"))


PORT_HEADERS = [
    "№ записи",
    "№ кабеля",
    *[
        f"Трасса / {side} / № {field}"
        for side in ("Начало", "Конец")
        for field in ("пом.", "стойки", "оборудования", "порта")
    ],
    "Марка и ёмкость кабелей",
    "Кол-во кусков",
    "Общая длина, м",
    "Примечание",
]


def port_list(data):
    return norm(data.standard) == "проектнаяформа" and data.form == 14


def positive_length(value):
    v = value.strip().replace(",", ".")
    return Decimal(v) if re.fullmatch(r"[0-9]+(?:[.][0-9]+)?", v) and Decimal(v) > 0 else None


def check_ports(data, flag):
    if not re.search(r"\b(?:РД|ИД)\b", data.title, re.I):
        flag("JOURNAL_STAGE", data.title, "Проверить стадию журнала по п. 5.1")
    if not data.agreement:
        flag(
            "PORT_AGREEMENT",
            data.title,
            "Подтвердить согласование с проектной организацией, владельцем и эксплуатацией по п. 5.1",
        )
    if len(data.headers) != 14:
        flag("FORM_WIDTH", data.title, "Для адресной ведомости требуется 14 граф")
    for pos, (actual, expected) in enumerate(zip(data.headers, PORT_HEADERS), 1):
        if norm(actual) != norm(expected):
            flag("FORM_HEADER", f"{data.title} / {pos}", expected)
    used = {}

    def unique(key, loc):
        if key in used:
            flag("PORT_DUPLICATE", loc, "Повтор записи, линии или порта. См. " + used[key])
        else:
            used[key] = loc

    for i, r in enumerate(data.rows, 1):
        loc = f"{data.title} / {i}"
        if len(r) != 14:
            flag("ROW_WIDTH", loc, "Проверить 14 граф")
            continue

        def value(j):
            return norm(r[j]).strip("-")

        if not all(value(j) for j in (0, 1, 4, 5, 8, 9, 10)):
            flag(
                "PORT_ADDRESS",
                loc,
                "Заполнить номер записи, марку линии, оба устройства и порта, тип кабеля",
            )
        for j in [0, 1]:
            if value(j):
                unique((j, value(j)), loc)
        for j in [2, 6]:
            if value(j + 2) and value(j + 3):
                unique(tuple(value(k) for k in range(j, j + 4)), loc)
        if not re.fullmatch(r"[0-9]*[1-9][0-9]*", r[11].strip()) or positive_length(r[12]) is None:
            flag("PORT_QUANTITY", loc, "Проверить количество кусков и общую длину")


def check_companions(schedules, flag):
    for data in schedules:
        if not port_list(data):
            continue
        if not data.method:
            flag("ROUTING_METHOD", data.title, "Укажите метод прокладки")
        if data.method != "routes":
            continue
        matches = [
            s
            for s in schedules
            if norm(s.standard).removeprefix("гост") == "р70444-2022"
            and s.form == 3
            and s.method == "routes"
            and (not data.companion or data.companion == s.title)
        ]
        if len(matches) != 1:
            flag(
                "PORT_COMPANION",
                data.title,
                "Укажите один связанный журнал по форме 3 для метода трасс",
            )
            continue

        def totals(rows, width, key, col):
            result = {}
            for r in rows:
                if len(r) == width and norm(r[key]):
                    line = norm(r[key])
                    result[line] = result.get(line, Decimal(0)) + (
                        positive_length(r[col]) or Decimal(0)
                    )
            return result

        a = totals(data.rows, 14, 1, 12)
        b = totals(matches[0].rows, 7, 0, 6)
        for line in sorted(set(a) | set(b)):
            if a.get(line) != b.get(line):
                flag(
                    "PORT_LINK",
                    data.title + " / " + line,
                    "Сверить состав линий и сумму длин с журналом участков",
                )


def check_schedule(data: Schedule, flag):
    if not data.basis:
        flag("FORM_BASIS", data.title, "Укажите основание выбора формы и условия её применения")
    ref = norm(data.standard).removeprefix("гост")
    if len(set(data.row_hashes.values())) > 1:
        flag("RENDITION", data.title, "Состав строк в выданных форматах различается")
    if not data.rows:
        flag("NO_ROWS", data.title, "Не переданы строки документа")
    if port_list(data):
        check_ports(data, flag)
        return
    pair = next(((s, n) for s, n in FORMS if norm(s) == ref and n == data.form), None)
    if pair is None:
        flag("FORM_MANUAL", data.title, "Для этой редакции и формы нужна сверка по первоисточнику")
        return
    cols = FORMS[pair]
    std, num = pair
    if std != "21.110-2013" and not data.method:
        flag("ROUTING_METHOD", data.title, "Укажите метод выполнения чертежей прокладки")
    if std == "Р 70444-2022" and not re.search(r"\b(?:РД|ИД)\b", data.title, re.I):
        flag("JOURNAL_STAGE", data.title, "Проверьте стадию в наименовании по п. 5.1")
    if data.method == "routes" and std != "21.110-2013" and num not in (3, 7):
        flag(
            "ROUTE_FORM",
            data.title,
            "Для метода трасс проверьте форму 3 по п. 5.3 или форму 7 по п. 6.5.4",
        )
    if data.method == "pipes" and std == "21.613-2014" and num != 6:
        flag("PIPE_FORM", data.title, "Проверьте форму кабельнотрубного журнала по п. 6.5.1")
    if len(data.headers) != len(cols):
        flag("FORM_WIDTH", data.title, f"Граф {len(data.headers)}, по форме {len(cols)}")
    for pos, (actual, expected) in enumerate(zip(data.headers, cols), 1):
        if norm(actual) != norm(expected):
            flag("FORM_HEADER", f"{data.title} / {pos}", expected)
    for i, r in enumerate(data.rows, 1):
        loc = f"{data.title} / {i}"
        if len(r) != len(cols):
            flag("ROW_WIDTH", loc, "Проверьте число граф")
        elif any(r) and std != "21.110-2013":
            if not all(r[:3]):
                flag("LINE_ID", loc, "Уточнить маркировку, начало и конец линии")
            if num in (3, 7) and r[3] in ("", "—", "-"):
                flag("ROUTE_ID", loc, "Сверить обозначение участка с планом")
            idx = (6 if num == 7 else 9) if std == "21.613-2014" else (6 if num == 3 else 5)
            if r[idx] in ("", "—", "-"):
                flag("LENGTH", loc, "Проверить основание отсутствия длины", "review")
        elif std == "21.110-2013" and r[0] and (not r[5] or r[6] in ("", "—", "-", "*")):
            flag(
                "QUANTITY",
                loc,
                "Проверить единицу, количество, границу поставки и смежную ссылку",
                "review",
            )
