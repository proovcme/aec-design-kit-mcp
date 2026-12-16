import pytest

from aec_design_kit.schedule_review import FORMS
from aec_design_kit.sheet_review import SheetCheck, review


def codes(std="Р 70444-2022", num=3, **kw):
    d = dict(
        standard="ГОСТ " + std,
        form=num,
        title="Кабельный журнал (РД)",
        method="routes",
        basis="п. 5.3",
        headers=FORMS.get((std, num), []),
        rows=[["С1", "А1", "B1", "T1", "К", "4×2", "35"]],
    )
    d.update(kw)
    f = review(SheetCheck(sheet="1", schedules=[d]))["findings"]
    return {i["code"] for i in f}


@pytest.mark.parametrize(
    "std,num,width",
    [
        ("21.110-2013", 1, 9),
        ("Р 70444-2022", 1, 9),
        ("Р 70444-2022", 2, 6),
        ("Р 70444-2022", 3, 7),
        ("21.613-2014", 6, 13),
        ("21.613-2014", 7, 10),
    ],
)
def test_formats(std, num, width):
    assert len(FORMS[std, num]) == width
    assert not codes(std, num, rows=[["1"] * width], method="other")
    assert "FORM_HEADER" in codes(std, num, headers=["Код"] * width)


def test_rejections():
    assert not codes()
    assert codes(title="Кабельный журнал", basis=None, rows=[["1"] * 14], headers=["индекс"] * 14) == {
        "FORM_BASIS",
        "JOURNAL_STAGE",
        "ROW_WIDTH",
        "FORM_HEADER",
        "FORM_WIDTH",
    }
    assert "ROUTE_FORM" in codes(num=1)
    assert "PIPE_FORM" in codes("21.613-2014", 7, method="pipes")
    assert codes("21.110-2027", 1) == {"FORM_MANUAL"}
    assert "RENDITION" in codes(row_hashes={"PDF": "a", "DWG": "b"})
    assert codes(rows=[["1", "2", "3", "", "К", "4×2", ""]]) == {"LENGTH", "ROUTE_ID"}
    assert codes("21.110-2013", 1, rows=[["1", "Изделие", "", "", "", "шт.", "*", "", ""]]) == {
        "QUANTITY"
    }
