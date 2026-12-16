"""Check the supplied table structure against a specified edition and form."""

import re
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
    standard: Key = Field(description="Обозначение ГОСТ с годом, включая Р при наличии")
    form: int = Field(ge=1)
    title: Key
    basis: Key | None = Field(None, description="Пункт, применимость формы, согласование")
    method: Literal["routes", "pipes", "other"] | None = None
    headers: list[Key] = Field(max_length=100, description="По порядку слева направо, ярусы через /")
    rows: list[list[str]] = Field(default_factory=list, max_length=5000)
    # Hash independently normalized rows of each rendition, never the source file itself.
    row_hashes: dict[Key, Key] = Field(default_factory=dict)


def norm(value: str):
    return re.sub(r"\s+", "", value.casefold().replace("—", "-").replace("–", "-").replace("ё", "е"))


def check_schedule(data: Schedule, flag):
    if not data.basis:
        flag("FORM_BASIS", data.title, "Укажите основание выбора формы и условия её применения")
    ref = norm(data.standard).removeprefix("гост")
    if len(set(data.row_hashes.values())) > 1:
        flag("RENDITION", data.title, "Состав строк в выданных форматах различается")
    if not data.rows:
        flag("NO_ROWS", data.title, "Не переданы строки документа")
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
