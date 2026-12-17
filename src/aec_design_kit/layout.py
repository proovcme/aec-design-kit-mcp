"""Read-only comparison of print layouts. Page numbers are physical PDF pages."""

import re
from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack
from typing import Literal

import pymupdf as pdf
from pydantic import Field, PositiveInt, model_validator

from . import storage
from .model import Key, Strict

Kind = Literal[
    "cover",
    "contents",
    "general",
    "plan",
    "structure",
    "schematic",
    "connection",
    "detail",
    "cabinet",
    "journal",
    "spec",
    "calculation",
    "schedule",
    "note",
]
CHECKS = {
    "cover": "Проверить шифр, марку, объект, стадию, том, год и поля подписей по принятому шаблону.",
    "contents": "Сопоставить наименования, обозначения и номера с основными надписями. Отделить прилагаемые документы.",
    "general": "Слева ведомости по составу комплекта, справа общие указания. Проверить порядок, ссылки и действующие редакции.",
    "plan": "Проверить границу, номера и экспликацию помещений, типы линий, УГО, привязки от стен, отметки, переходы и ссылки на узлы.",
    "schematic": "Сверить питание, защиту, позиции цепей, обозначения шин, переходы и расчётные значения со всеми продолжениями.",
    "structure": "Проследить источник, линии, ответвления, адреса, конечные приборы, переходы на смежные листы.",
    "connection": "Сверить исполнение и каждый задействованный вывод с рисунком РЭ. Проверить обе стороны линии, жилы, полярность и адреса.",
    "detail": "Проверить ссылку с плана, границы применимости, основание, сечение, крепление, размеры, отметки и позиции поставки.",
    "cabinet": "Сопоставить фасад и внутреннее размещение с габаритами, вводами, местами, резервом и перечнем аппаратов.",
    "journal": "Сверить форму с методом прокладки, ярусы граф, марки, оба конца и длины с планами, схемами и редактируемым файлом.",
    "spec": "Сверить форму, разделы, единицы, количества, примечания, повторное использование, ссылки и границы поставки между томами.",
    "calculation": "Указать основание, исходные значения с единицами, проверяемую величину, результат и ссылку на принятое решение.",
    "schedule": "Проверить шапку, единицы, уникальность позиций, повторение головки и ссылки на листы.",
    "note": "Оставить условия выполнения, границы и ссылки. Убрать пересказ графики и внутренние комментарии.",
}
COMMON = "Сверить формат, рамку, боковые графы, основную надпись, шрифт, толщины, поля и читаемость при печати. Проверить начало и продолжение отдельно."
LIMIT = "Показатели заполнения ориентировочные. Сравнение не подтверждает соответствие нормам и не заменяет просмотр листа."


class PrintedGrid(Strict):
    """Fixed grid on the print, with expected readings independent of the actual PDF."""

    axis: Literal["x", "y"]
    boundaries: list[float] = Field(min_length=2, max_length=501)
    fields: dict[Key, tuple[float, float]] = Field(min_length=1, max_length=50)
    expected: list[dict[Key, Key]] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def check_grid(self):
        def increasing(seq):
            return seq[0] >= 0 and all(x < y for x, y in zip(seq, seq[1:]))

        if len(self.boundaries) != len(self.expected) + 1 or not increasing(self.boundaries):
            raise ValueError("Укажите N+1 возрастающих границ для N строк или граф")
        if not all(increasing(pair) for pair in self.fields.values()):
            raise ValueError("Проверьте границы полей по поперечной оси")
        ranges = sorted(self.fields.values())
        if any(b > c for (_, b), (c, _) in zip(ranges, ranges[1:])):
            raise ValueError("Поля сетки перекрываются")
        if any(set(row) != self.fields.keys() for row in self.expected):
            raise ValueError("Каждая запись должна содержать все поля сетки")
        return self


def read_grid(page, grid):
    mm = 25.4 / 72
    axis = 0 if grid.axis == "x" else 1
    size = [page.rect.width * mm, page.rect.height * mm]
    if grid.boundaries[-1] > size[axis] or any(end > size[1 - axis] for _, end in grid.fields.values()):
        raise ValueError("Границы сетки выходят за пределы отпечатка")
    cells = [{key: [] for key in grid.fields} for _ in grid.expected]
    for word in page.get_text("words"):
        rect = pdf.Rect(word[:4]) * page.rotation_matrix
        pos = [(rect.x0 + rect.x1) * mm / 2, (rect.y0 + rect.y1) * mm / 2]
        row = bisect_right(grid.boundaries, pos[axis]) - 1
        if not 0 <= row < len(cells):
            continue
        for key, (a, b) in grid.fields.items():
            if a <= pos[1 - axis] < b:
                cells[row][key].append((rect.y0, rect.x0, word[4]))
    findings = []
    total = 0
    for i, expected in enumerate(grid.expected):
        for key, target in expected.items():
            actual = " ".join(word for _, _, word in sorted(cells[i][key]))
            if " ".join(target.split()) != actual:
                total += 1
                if len(findings) < 100:
                    findings.append(dict(band=i + 1, field=key, expected=target, actual=actual[:180]))
    return dict(
        cells=len(grid.fields) * len(cells),
        differences=total,
        findings=findings,
        truncated=total > len(findings),
    )


class PagePair(Strict):
    page: PositiveInt
    kind: Kind
    grid: PrintedGrid | None = None
    sample: str | None = None
    sample_page: PositiveInt | None = None
    match: Literal["direct", "graphic", "none"] = "direct"
    note: Key | None = None

    @model_validator(mode="after")
    def paired(self):
        if self.match == "none":
            if self.sample or self.sample_page or not self.note:
                raise ValueError("Без аналога оставьте только причину в note")
        elif not self.sample or not self.sample_page:
            raise ValueError("Укажите образец и страницу или match=none с причиной")
        return self


class VolumeReview(Strict):
    pdf: str
    detailed: bool = Field(
        False, description="Определить преобладающий шрифт и толщины векторных штрихов в рабочем поле"
    )
    pages: list[PagePair] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def once(self):
        if len(set(p.page for p in self.pages)) != len(self.pages):
            raise ValueError("Каждую страницу комплекта укажите один раз")
        return self


def in_body(page, bbox):
    rect = pdf.Rect(bbox) * page.rotation_matrix
    return rect.x0 > 21 * 72 / 25.4 and rect.y1 < page.rect.height - 61 * 72 / 25.4


def lettering(page, detailed=False):
    labels = ("инв.№подл.", "подп.идата", "взам.инв.№")
    found = {}
    fonts = set()
    styles = Counter()
    for block in page.get_text("dict", flags=0)["blocks"]:
        for line in block.get("lines", []):
            spans = line["spans"]
            fonts.update(s["font"].split("+")[-1] for s in spans)
            text = re.sub(r"\s+", "", "".join(s["text"] for s in spans)).lower()
            if detailed:
                for span in spans:
                    if in_body(page, span["bbox"]):
                        key = (span["font"].split("+")[-1], round(span["size"] * 25.4 / 72, 1))
                        styles[key] += len(span["text"])
            if text in labels:
                r = pdf.Rect(line["bbox"]) * page.rotation_matrix
                d = (
                    pdf.Point(line["dir"]) * page.rotation_matrix
                    - pdf.Point(0, 0) * page.rotation_matrix
                )
                found[labels.index(text)] = [
                    round((r.x0 + r.x1) * 25.4 / 144, 1),
                    round((page.rect.height - (r.y0 + r.y1) / 2) * 25.4 / 72, 1),
                    round(d.y, 2),
                ]
    result = {"side_mm": [found.get(i) for i in range(3)], "fonts": sorted(fonts)[:16]}
    if detailed:
        widths = Counter()
        for path in page.get_cdrawings():
            w = path.get("width")
            if w and 0.015 <= w <= 5 and in_body(page, path["rect"]):
                widths[round(w * 25.4 / 72, 2)] += 1
        result.update(
            body_font_size_mm=list(styles.most_common(1)[0][0]) if styles else None,
            stroke_mm=[w for w, _ in widths.most_common(3)],
        )
    return result


def measure(page, detailed=False):
    """Estimate occupied cells, masking typical SPDS margins and full title area."""
    mm = 25.4 / 72
    w, h = page.rect.width * mm, page.rect.height * mm
    if min(w, h) < 50:
        raise ValueError("Недостаточный формат страницы")
    scale = mm * min(1.5, 1600 / max(w, h))
    pix = page.get_pixmap(
        matrix=pdf.Matrix(scale, scale), colorspace=pdf.csGRAY, alpha=False, annots=False
    )
    buf = pix.samples
    W, H = pix.width, pix.height
    cells = active = 0
    for i in range(16):
        for j in range(12):
            x0, x1 = [round(W * (22 + (w - 29) * u / 16) / w) for u in (i, i + 1)]
            y0, y1 = [round(H * (7 + (h - 14) * u / 12) / h) for u in (j, j + 1)]
            if x1 > W * (1 - 192 / w) and y1 > H * (1 - 62 / h):
                continue
            cells += 1
            if any(min(buf[y * W + x0 : y * W + x1], default=255) < 215 for y in range(y0, y1)):
                active += 1
    text = re.sub(r"\s+", "", page.get_text()).lower()
    return {
        **lettering(page, detailed),
        "index_heading": "ведомостьосновныхкомплектов" in text if text else None,
        "mm": [round(w), round(h)],
        "occupied_pct": round(100 * active / cells, 1),
        "text_layer": bool(text),
        "rooms_heading": "экспликац" in text if text else None,
    }


def compare(kind, sheet, sample=None):
    findings = []
    if not sheet["text_layer"]:
        findings.append("VISUAL_TEXT")
    if kind == "plan" and sheet["rooms_heading"] is False:
        findings.append("CHECK_ROOM_LIST")
    if kind == "general" and sheet.get("index_heading") is False:
        findings.append("CHECK_INDEX")
    if kind != "cover" and sheet["text_layer"]:
        coords = sheet.get("side_mm", [])
        if len(coords) != 3 or not all(coords):
            findings.append("CHECK_SIDE_TEXT")
        elif (
            any(c[0] > 21 or c[2] > -0.9 for c in coords)
            or not coords[0][1] < coords[1][1] < coords[2][1]
        ):
            findings.append("CHECK_SIDE_ORDER")
    delta = round(sheet["occupied_pct"] - sample["occupied_pct"], 1) if sample else None
    if kind not in ("cover", "contents", "note") and (
        sheet["occupied_pct"] < 35 or (delta is not None and delta < -30)
    ):
        findings.append("CHECK_SPACE")
    if kind == "spec" and min(sheet["mm"]) > 300:
        findings.append("CHECK_SPEC_FORMAT")
    return {"delta_pp": delta, "review": findings}


def volume_review(data: VolumeReview | None = None):
    result = {
        "checks": CHECKS,
        "common": COMMON,
        "limit": LIMIT,
        "flags": {
            "CHECK_GRID": "Проверить расхождения в строках или графах по текстовому слою и отпечатку.",
            "VISUAL_TEXT": "Нет текстового слоя. Проверить визуально.",
            "CHECK_ROOM_LIST": "Заголовок экспликации не найден в тексте. Проверить глазами.",
            "CHECK_INDEX": "Сверить ведомость основных комплектов или ссылку в последнем пункте общих указаний по применимой редакции СПДС.",
            "CHECK_SIDE_TEXT": "В текстовом слое распознаны не все три дополнительные графы. Проверить на отпечатке.",
            "CHECK_SIDE_ORDER": "Проверить поля, направление и порядок дополнительных граф.",
            "CHECK_SPACE": "Оценить свободное поле, масштаб и объединение с соседним листом.",
            "CHECK_SPEC_FORMAT": "Сравнить с размещением таблицы на А3 без уменьшения шрифта.",
        },
    }
    if data is None:
        return result
    cache = {}
    docs = {}
    rows = []
    with ExitStack() as stack:

        def opened(path):
            if path not in docs:
                p = storage.source(path, ".pdf")
                doc = stack.enter_context(pdf.open(p))
                if not doc.is_pdf or doc.needs_pass:
                    raise ValueError("Нужен доступный PDF")
                docs[path] = (doc, storage.sha(p))
            return docs[path]

        def metrics(path, num):
            doc, _ = opened(path)
            if num > len(doc):
                raise ValueError(f"Страница {num} вне PDF из {len(doc)} страниц")
            if (path, num) not in cache:
                cache[path, num] = measure(doc[num - 1], data.detailed)
            return cache[path, num]

        doc, digest = opened(data.pdf)
        for p in data.pages:
            sheet = metrics(data.pdf, p.page)
            sample = metrics(p.sample, p.sample_page) if p.sample else None
            rows.append(
                {
                    **p.model_dump(exclude_none=True, exclude={"grid"}),
                    "current": sheet,
                    "reference": sample,
                    **compare(p.kind, sheet, sample),
                }
            )
            if p.grid is not None:
                rows[-1]["grid"] = read_grid(doc[p.page - 1], p.grid)
                if rows[-1]["grid"]["differences"]:
                    rows[-1]["review"].append("CHECK_GRID")
        result.update(
            page_count=len(doc),
            sha256=digest,
            samples={path: h for path, (_, h) in docs.items() if path != data.pdf},
            pages=rows,
            unmapped=sorted(set(range(1, len(doc) + 1)) - {p.page for p in data.pages}),
        )
    return result
