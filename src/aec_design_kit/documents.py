"""Physical page checks. A text match is never interpreted as an engineering approval."""

import re
from collections import Counter
from contextlib import ExitStack

import pymupdf as pdf

from .model import SurveyMark
from .storage import sha, source


def flat(s):
    return "".join(s.casefold().split())


def survey_rows(p, sheet, issue):
    """Retain observations even when a PDF cannot be read."""
    rows = {}
    for mark in sheet.existing:
        key = mark.mark.casefold()
        if key in rows:
            issue("SURVEY_REPEAT", sheet.id, "Повтор марки обследования " + mark.mark)
        rows[key] = mark
    for node in p.nodes:
        if node.phase in ("existing", "reuse", "relocate") and sheet.id in node.issue_sheets:
            rows.setdefault(node.id.casefold(), SurveyMark(mark=node.id, evidence=node.evidence))
    for mark in rows.values():
        if not mark.evidence:
            issue("SURVEY_SOURCE", sheet.id, "Нет основания для " + mark.mark, "review")
        if mark.location == "zone":
            issue(
                "SURVEY_ZONE",
                sheet.id,
                mark.mark + " показано по зоне. Точная привязка не подтверждена",
                "review",
            )
    return [{**mark.model_dump(), "on_plan": None} for mark in rows.values()]


def check_plan_marks(sheet, words, existing, markup, issue):
    # All rectangles are in displayed paper space. CAD may use separate text objects for each word.
    points = {}
    for token, pt in words:
        points.setdefault(token.casefold().strip(".,:()"), []).append(pt)
    if not sheet.region_mm:
        return
    for mark in markup:
        if mark.casefold().strip(".,:()") not in points:
            issue("PRINT_MARK", sheet.id, "Марка не найдена в графической части: " + mark, "review")
    for row in existing:
        mark = row["mark"]
        name = mark.casefold().strip(".,:()")
        status = row["label"].casefold().strip(".,:()")
        labels = points.get(status, [])
        positions = points.get(name, [])
        row["on_plan"] = False
        if not positions:
            issue("EXISTING_MARK", sheet.id, "Нет марки существующего оборудования на плане: " + mark)
            continue
        if len(positions) > 1:
            issue(
                "SURVEY_REPEAT", sheet.id, "Марка встречается на плане несколько раз: " + mark, "review"
            )
        for pt in positions:
            # One status label cannot qualify two neighbouring marks.
            nearby = [
                q
                for q in labels
                if abs(q.y - pt.y) <= 3 * 72 / 25.4 and abs(q.x - pt.x) <= 30 * 72 / 25.4
            ]
            if nearby:
                labels.remove(min(nearby, key=lambda q: abs(q.x - pt.x) + abs(q.y - pt.y)))
                row["on_plan"] = True
                break
        if not row["on_plan"]:
            issue(
                "EXISTING_LABEL",
                sheet.id,
                f"Проверить подпись {mark} {row['label']} в графической части",
                "review",
            )


def pages(p, issue, snapshot):
    docs = {}
    result = []
    seen = {}
    identical = {}
    with ExitStack() as stack:
        for s in p.sheets:
            record = {"id": s.id, "page": s.page, "kind": s.kind}
            result.append(record)
            if s.kind == "plan":
                record["existing"] = survey_rows(p, s, issue)
            elif s.existing:
                issue("SURVEY_PLAN", s.id, "Привяжите наблюдения к плану")
            markup = [n.id for n in p.nodes if s.id in n.issue_sheets and n.phase != "remove"]
            if s.drawing_id:
                dw = snapshot(s.drawing_id)
                if dw:
                    layout = next((x for x in dw["data"]["layouts"] if x["name"] == s.layout), None)
                    if not layout:
                        issue("LAYOUT", s.id, "Лист отсутствует в DWG")
                    elif layout["tab"] != s.page:
                        issue(
                            "PAGE_MAPPING",
                            s.id,
                            "Порядок листа в DWG отличается от номера страницы PDF",
                            "review",
                        )
            if not s.pdf or not s.page:
                issue("PDF_MISSING", s.id, "Нужен файл и физический номер страницы", "review")
                continue
            try:
                path = source(s.pdf, ".pdf")
                if path not in docs:
                    docs[path] = (stack.enter_context(pdf.open(path)), sha(path))
                doc, digest = docs[path]
                record.update(pdf_sha256=digest)
                if s.page > len(doc):
                    raise ValueError("Номер страницы за пределами документа")
                page = doc[s.page - 1]
                width, height = page.rect.width * 25.4 / 72, page.rect.height * 25.4 / 72
                record["size_mm"] = [round(width, 2), round(height, 2)]
                if s.size_mm and max(abs(a - b) for a, b in zip(s.size_mm, (width, height))) > 1:
                    issue("PAPER_SIZE", s.id, "Формат страницы отличается от заданного")
                pagekey = (digest, s.page)
                if pagekey in seen:
                    issue("PAGE_TWICE", s.id, "Эта страница уже назначена листу " + seen[pagekey])
                seen[pagekey] = s.id
                text = page.get_text()
                if not text.strip():
                    issue(
                        "NO_TEXT_LAYER",
                        s.id,
                        "Нет текстового слоя. Нужен визуальный просмотр",
                        "review",
                    )
                    continue
                if chr(65533) in text:
                    issue("ENCODING", s.id, "Ошибки извлечения символов", "review")
                plain = flat(text)
                marks = set(re.findall(r"[\w.\-]+", text.casefold()))
                for phrase in s.required_text:
                    if flat(phrase) not in plain:
                        issue("PRINT_TEXT", s.id, "Не найдено на отпечатке: " + phrase)
                for marker in markup:
                    if s.kind == "plan" and s.region_mm:
                        continue
                    if marker.casefold() not in marks:
                        issue("PRINT_MARK", s.id, "Нет марки " + marker, "review")
                if s.kind == "plan":
                    if flat(s.legend_text) not in plain:
                        issue("ROOM_TABLE", s.id, "Не найден заголовок экспликации")
                    if not s.rooms:
                        issue("ROOM_LIST", s.id, "Не задан состав помещений плана", "review")
                    if not s.region_mm:
                        issue(
                            "ROOM_REGION",
                            s.id,
                            "Без области плана номер может быть найден только в таблице",
                            "review",
                        )
                    rect = pdf.Rect(*(a * 72 / 25.4 for a in s.region_mm)) if s.region_mm else page.rect
                    if rect.is_empty or not page.rect.contains(rect):
                        issue("PLAN_BOUNDS", s.id, "Ошибочная область плана")
                        continue
                    exclude = [pdf.Rect(*(a * 72 / 25.4 for a in b)) for b in s.exclude_mm]
                    if any(b.is_empty or not page.rect.contains(b) for b in exclude):
                        issue("PLAN_BOUNDS", s.id, "Ошибочная область исключения")
                        continue
                    words = Counter()
                    graphic = []
                    for w in page.get_text("words"):
                        pt = pdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) * page.rotation_matrix
                        if rect.contains(pt) and not any(b.contains(pt) for b in exclude):
                            words[w[4]] += 1
                            graphic.append((w[4], pt))
                    check_plan_marks(s, graphic, record["existing"], markup, issue)
                    rooms = {r.id: r for r in p.rooms}
                    for key in s.rooms:
                        if key not in rooms:
                            issue("ROOM_UNKNOWN", s.id, "Нет записи " + key)
                            continue
                        r = rooms[key]
                        if r.number not in words:
                            issue("ROOM_NUMBER", s.id, "Номер не найден на плане: " + r.number)
                        if flat(r.name) not in plain:
                            issue("ROOM_NAME", s.id, "Наименование отсутствует: " + r.name, "review")
                if plain in identical:
                    issue("SHEET_REPEAT", s.id, "Текст страницы совпал с " + identical[plain], "review")
                identical[plain] = s.id
                record["text_checked"] = True
            except (OSError, ValueError, RuntimeError) as err:
                issue("PDF_READ", s.id, str(err))
    return result
