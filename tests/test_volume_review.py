from typing import get_args

import pymupdf as pdf
import pytest
from pydantic import ValidationError

from aec_design_kit.layout import CHECKS, Kind, PagePair, VolumeReview, volume_review
from aec_design_kit.schedule_review import FORMS, PORT_HEADERS, Schedule
from aec_design_kit.sheet_review import SheetCheck, review


def test_volume(sandbox):
    assert set(CHECKS) == set(get_args(Kind))
    path = sandbox / "exports" / "plans.pdf"
    path.parent.mkdir(exist_ok=True)
    with pdf.open() as d:
        d.new_page(width=1200, height=800).insert_text((90, 100), "Plan")
        d.new_page(width=1200, height=800).set_rotation(90)
        d.new_page()
        d.save(path)
    pair = PagePair(page=1, kind="plan", sample=str(path), sample_page=2)
    extra = PagePair(page=2, kind="detail", match="none", note="Нет узла")
    x = VolumeReview(pdf=str(path), pages=[pair, extra], detailed=True)
    r = volume_review(x)
    assert r["unmapped"] == [3]
    assert r["pages"][0]["current"]["body_font_size_mm"] == ["Helvetica", 3.9]
    assert r["pages"][0]["current"]["fonts"] == ["Helvetica"]
    assert "CHECK_SIDE_TEXT" in r["pages"][0]["review"]
    assert r["pages"][0]["reference"]["mm"] == [282, 423]
    assert "CHECK_ROOM_LIST" in r["pages"][0]["review"]
    assert "VISUAL_TEXT" in r["pages"][1]["review"]
    assert r["pages"][1]["delta_pp"] is None
    with pytest.raises(ValidationError):
        VolumeReview(pdf=str(path), pages=[pair, pair])
    with pytest.raises(ValidationError):
        PagePair(page=1, kind="spec", match="none")
    with pytest.raises(ValueError, match="вне PDF"):
        volume_review(
            VolumeReview(
                pdf=str(path), pages=[PagePair(page=1, kind="spec", sample=str(path), sample_page=4)]
            )
        )
    outside = sandbox.parent / "other.pdf"
    outside.write_bytes(path.read_bytes())
    pair.sample = str(outside)
    with pytest.raises(ValueError, match="вне каталогов"):
        volume_review(x)


def test_project_address_form_and_route_totals():
    a = Schedule(
        standard="Проектная форма",
        form=14,
        title="КЖ (РД)",
        basis="ТЗ",
        method="routes",
        headers=PORT_HEADERS,
        rows=[["1", "L1", "—", "A", "P1", "1", "1", "—", "R1", "2", "U/UTP", "1", "10,5", ""]],
    )
    b = Schedule(
        standard="ГОСТ Р 70444-2022",
        form=3,
        title="Линии (РД)",
        basis="5.3",
        method="routes",
        headers=FORMS["Р 70444-2022", 3],
        rows=[
            ["L1", "A", "R", "K1", "U/UTP", "4x2", "5.5"],
            ["L1", "A", "R", "K2", "U/UTP", "4x2", "5"],
        ],
    )

    def codes(*tables):
        return {f["code"] for f in review(SheetCheck(sheet="A", schedules=list(tables)))["findings"]}

    assert codes(a) == {"PORT_AGREEMENT", "PORT_COMPANION"}
    a.agreement = "ТЗ, приложение 2"
    assert codes(a, b) == set()
    b.rows[1][-1] = "6"
    assert codes(a, b) == {"PORT_LINK"}
    a.rows.append(a.rows[0].copy())
    a.rows[1][12] = "0"
    assert {"PORT_QUANTITY", "PORT_DUPLICATE"} <= codes(a, b)
    a.standard = b.standard
    assert "FORM_MANUAL" in codes(a)
    a.form = 1
    assert "FORM_WIDTH" in codes(a)


def test_index_and_margin_order():
    from aec_design_kit.layout import compare

    m = {
        "mm": [594, 420],
        "text_layer": True,
        "index_heading": False,
        "occupied_pct": 23,
        "side_mm": [[10, 78, -1], [10, 47, -1], [10, 17, -1]],
    }
    assert set(compare("general", m)["review"]) == {"CHECK_INDEX", "CHECK_SIDE_ORDER", "CHECK_SPACE"}
    assert "CHECK_SPEC_FORMAT" in compare("spec", m)["review"]
    m["side_mm"].reverse()
    assert "CHECK_SIDE_ORDER" not in compare("general", m)["review"]


def test_totals_compare_independent_counts_with_printed_caption():
    total = dict(
        location="Ведомость шнуров", unit="шт.", quantities={"P1": 3, "P2": 5, "P3": 1}, displayed=7
    )
    r = review(SheetCheck(sheet="A", totals=[total]))
    assert [f["code"] for f in r["findings"]] == ["PRINTED_TOTAL"]
    assert "9 шт." in r["findings"][0]["detail"]
    assert not review(SheetCheck(sheet="A", totals=[dict(total, displayed=9)]))["review_required"]


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_printed_cells(sandbox, rotation):
    from aec_design_kit.layout import PrintedGrid

    path = sandbox / "grid.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=400, height=400)
        for i, words in enumerate((("Q1", "L1"), ("Q2", "L2"))):
            for j, word in enumerate(words):
                page.insert_text((60 + 200 * j, 75 + 200 * i), word)
        page.set_rotation(rotation)
        doc.save(path)
    order = [["Q1", "L1"], ["Q2", "L2"]]
    for _ in range(rotation // 90):
        order = [list(row) for row in zip(*order[::-1])]
    grid = PrintedGrid(
        axis="y",
        boundaries=[0, 70, 140],
        fields=dict(a=(0, 70), b=(70, 140)),
        expected=[dict(a=a, b=b) for a, b in order],
    )
    pair = PagePair(page=1, kind="schematic", match="none", note="demo", grid=grid)

    def read():
        return volume_review(VolumeReview(pdf=str(path), pages=[pair]))["pages"][0]

    assert read()["grid"]["differences"] == 0
    grid.expected.reverse()
    data = read()
    assert data["grid"]["differences"] == 4 and "CHECK_GRID" in data["review"]
    grid.expected[0]["a"] = "Q9"
    assert read()["grid"]["findings"][0]["expected"] == "Q9"
    with pytest.raises(ValidationError):
        PrintedGrid(
            axis="x", boundaries=[0, 1, 1], fields=dict(a=(0, 1)), expected=[dict(a="Q"), dict(a="R")]
        )
