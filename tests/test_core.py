import copy
import json
from pathlib import Path

import pymupdf
import pytest

from aec_design_kit import cad, storage
from aec_design_kit.audit import run
from aec_design_kit.model import Assembly, Placement, Project, Spec
from aec_design_kit.server import (
    kit_check,
    kit_check_spec,
    kit_compare,
    kit_edit_project,
    kit_export_project,
    kit_record,
    kit_save_assembly,
    kit_save_project,
)


def report(d):
    return run(Project.model_validate(d))


def codes(d):
    return {i["code"] for i in report(d)["findings"]}


def test_basic(sample):
    r = report(sample)
    assert r["status"] == "review"
    assert codes(sample) == {"PDF_MISSING"}
    assert r["journal"][0]["route_m"] == 4
    assert r["journal"][0]["length_m"] == 5
    assert r["journal"][0]["cut_m"] == 6
    assert r["routes"][0]["fill_pct"] == 1.414
    assert len(r["bom"]["parts"]) == 3
    assert {t["code_or_name"]: t["quantity"] for t in r["bom"]["totals"]} == {"demo-f": 1, "demo-m": 2}
    assert "MODEL_PARTIAL" in codes({"title": "A", "coordinate_basis": "mm"})


@pytest.mark.parametrize(
    "section,index,changes,expected",
    [
        ("links", 0, {"via_edges": ["E2", "E1"]}, "BROKEN_LINK"),
        ("links", 0, {"via_edges": ["E1", "E1", "E1", "E2"]}, "BROKEN_LINK"),
        ("links", 0, {"diameter_mm": None}, "FILL_UNKNOWN"),
        ("links", 0, {"max_length_m": 4.5}, "LENGTH_LIMIT"),
        ("links", 1, {"source_port": "pp/1"}, "PORT_TWICE"),
        ("nodes", 0, {"connection_limit": 1}, "PORT_CAPACITY"),
        ("nodes", 0, {"required_room": "B"}, "ROOM_MISMATCH"),
        ("nodes", 0, {"confirmed": False}, "SOURCE_UNVERIFIED"),
        ("nodes", 0, {"phase": "remove"}, "ORPHAN_ROUTE"),
        ("nodes", 2, {"point": [7000, 1000, 0]}, "ROOM_OUTSIDE"),
        ("nodes", 2, {"bbox": [900, 1250, 0, 1050, 1500, 300]}, "ACCESS_CLASH"),
        ("nodes", 2, {"bbox": [900, 1000, 0, 1050, 1500, 300]}, "EQUIPMENT_CLASH"),
        ("nodes", 2, {"assembly": {"name": "absent", "revision": 1}}, "KIT_MISSING"),
        ("nodes", 2, {"phase": "reuse"}, "BOM_MISMATCH"),
        ("rooms", 0, {"scope": "out"}, "OUT_OF_SCOPE"),
        ("edges", 0, {"headroom_mm": 59}, "HEADROOM"),
        ("edges", 0, {"system": "ЭОМ"}, "SYSTEM_MISMATCH"),
        ("edges", 0, {"max_fill_pct": 1}, "OVERFILL"),
        ("edges", 0, {"measured_ends": [[1005, 1000, 0], [3000, 1000, 0]]}, "GEOMETRY_GAP"),
        ("edges", 0, {"end": "J2"}, "NO_SOURCE"),
        ("edges", 0, {"via": [[2000, 1000, 500]]}, "VERTICAL_REVIEW"),
        ("spec", 0, {"quantity": 3}, "BOM_MISMATCH"),
    ],
)
def test_checks(sample, section, index, changes, expected):
    sample[section][index].update(changes)
    assert expected in codes(sample)


def test_tray_crossing(sample):
    for i, y in enumerate([500, 1500]):
        sample["nodes"].append(
            {"id": "W" + str(i), "kind": "junction", "system": "ЭОМ", "point": [2000, y, 0]}
        )
    sample["edges"].append(dict(sample["edges"][0], id="E3", system="ЭОМ", start="W0", end="W1"))
    assert "TRAY_CLASH" in codes(sample)
    for n in sample["nodes"][-2:]:
        n["point"][-1] = 50
    assert "TRAY_CLASH" not in codes(sample)


def test_kit_role(sample):
    a = kit_record("assembly", "outlet-demo")["data"]
    a["parts"].append(copy.deepcopy(a["parts"][1]))
    with pytest.raises(ValueError):
        kit_save_assembly("outlet-demo", Assembly.model_validate(a), 1)
    a["parts"][-1].update(identity="other", supply="in_kit")
    kit_save_assembly("outlet-demo", Assembly.model_validate(a), 1)
    assert "KIT_DUPLICATE" not in codes(sample)
    sample["nodes"][2]["assembly"]["revision"] = 2
    assert "KIT_DUPLICATE" in codes(sample)


def test_duplicate_ownership():
    first = Spec(position="27", name="Рамка", sku="SKU", quantity=1, asset="T1-frame")
    other = first.model_copy(update={"position": "90", "asset": "T2-frame"})

    def check():
        return {r["code"]: r["severity"] for r in kit_check_spec([first, other])["findings"]}

    assert check() == {"SPEC_REPEAT": "review"}
    other.asset = "t1-FRAME"
    assert check()["ASSET_TWICE"] == "error"
    other.delivery = "in_kit"
    assert check() == {"ASSET_TWICE": "error"}
    other.delivery = "purchase"
    other.asset = ""
    first.sku = other.sku = ""
    first.key = "конструкция А"
    other.key = "конструкция Б"
    assert check() == {"SPEC_SIMILAR": "review"}
    first.key = other.key = "конструкция"
    other.unit = "уп."
    assert "UNIT_CONFLICT" in check()


def test_revision(sample):
    p = Project.model_validate(sample)
    assert kit_save_project("p", p)["revision"] == 1
    assert kit_save_project("p", p)["unchanged"]
    src = dict(sample["nodes"][0], point=[1100, 1000, 0])
    assert kit_edit_project("p", 1, "nodes", [src])["preview"]
    assert kit_record("project", "p")["revision"] == 1
    assert kit_edit_project("p", 1, "nodes", [src], preview=False)["revision"] == 2
    with pytest.raises(ValueError):
        kit_save_project("p", p, 1)
    d = kit_compare("p", 1)
    assert d["review_links"] == ["L1", "L2"] and d["review_sheets"] == ["01"] and d["review_bom"]
    assert kit_check("p", 1, section="journal")["items"][0]["length_m"] == 5
    assert kit_check("p", 2, section="journal")["items"][0]["length_m"] == 4.9
    path = Path(kit_export_project("p")["directory"])
    assert json.loads((path / "uvyazka-draft.json").read_text("utf8"))["status"] == "draft"
    assert (path / "journal.csv").exists()
    assert kit_record("project", "p", section="nodes", limit=1)["total"] == 3


def test_paper(sample, sandbox):
    path = sandbox / "a.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((100, 100), "101  T1")
        page.insert_text((450, 200), "Rooms 101 Office")
        pdf.save(path)
    sheet = sample["sheets"][0]
    sheet.update(pdf=str(path), page=1, size_mm=[210, 297])
    assert report(sample)["status"] == "checks_passed"
    sheet.update(exclude_mm=[[30, 25, 60, 45]], size_mm=[297, 210], required_text=["MARK"])
    assert {"ROOM_NUMBER", "PAPER_SIZE", "PRINT_TEXT"} <= codes(sample)
    sheet.update(page=2)
    assert "PDF_READ" in codes(sample)


def test_library():
    m = cad.load_library()
    assert m["blocks"] >= 163
    rows = cad.search("", limit=m["blocks"])["items"]
    assert len({b["id"] for b in rows}) == len(rows)
    assert sum(r["dynamic"] for r in rows) >= 26
    sks = cad.search("розетка СКС")["items"][0]
    test = Placement(block_id=sks["id"], point=(0, 0, 0), attributes={"ПОМЕЩЕНИЕ1": "1"})
    assert cad.place([test])["preview"]
    with pytest.raises(ValueError):
        cad.place([test.model_copy(update={"attributes": {"BAD": "1"}})])
    inch = next(b for b in rows if b["units"] == "Inches")
    with pytest.raises(ValueError):
        cad.place([Placement(block_id=inch["id"], point=(0, 0, 0))])
    assert cad.load_library()["blocks"] == len(rows)


def test_protected_inputs(tmp_path, sandbox):
    outside = tmp_path / "example.json"
    outside.write_text("{}")
    with pytest.raises(ValueError):
        storage.source(outside, ".json")
    f = sandbox / "file.dwg"
    f.write_bytes(b"1")
    r = cad.register(f, storage.sha(f), "test", {"blocks": [], "layouts": []})
    f.write_bytes(b"2")
    with pytest.raises(ValueError):
        cad.drawing(r["drawing_id"], True)


def test_invalid_model(sample):
    sample["rooms"][0]["boundary"] = [[0, 0], [1, 1], [0, 1], [1, 0]]
    with pytest.raises(ValueError):
        Project.model_validate(sample)
