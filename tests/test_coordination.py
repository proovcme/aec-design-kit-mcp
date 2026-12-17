import os
import subprocess
import sys
from pathlib import Path

import pymupdf

from aec_design_kit import cad, storage
from aec_design_kit.audit import run
from aec_design_kit.model import Interface, Project, Spec
from aec_design_kit.server import (
    kit_check_interfaces,
    kit_check_spec,
    kit_dwg_spec,
    kit_export_project,
    kit_save_project,
)


def codes(report):
    return {entry["code"] for entry in report["findings"]}


def test_supply():
    order = Spec(position="ЭОМ:11", name="Коробка", quantity=2, asset="B", sku="K")
    ref = Spec(
        position="СКС:R1",
        name="Коробка",
        asset="b",
        delivery="other",
        accounted_in="ЭОМ:11",
        note="Т. 2, ЭОМ.СО, поз. 11",
    )
    assert not codes(kit_check_spec([order, ref]))
    assert codes(kit_check_spec([ref])) == {"VOLUME_UNVERIFIED"}
    ref.note = ""
    ref.quantity = 2
    assert {"VOLUME_NOTE", "REFERENCE_QTY"} == codes(kit_check_spec([order, ref]))
    ref.sku = "D"
    assert "VOLUME_MISMATCH" in codes(kit_check_spec([order, ref]))
    ref.accounted_in = ref.position
    assert "VOLUME_OWNER" in codes(kit_check_spec([order, ref]))
    ref.delivery = "purchase"
    assert {"ASSET_TWICE", "DELIVERY_CONFLICT"} <= codes(kit_check_spec([order, ref]))


def test_native_reference_rows(monkeypatch):
    header = ["Поз.", "Наименование"] + [""] * 7
    rows = [
        header,
        ["1", "Камера", "", "", "", "шт.", "", "", ""],
        ["", r"{\LУчтено в других томах. Справочно\l}"] + [""] * 7,
        ["", "Панель", "Тип", "", "", "", "—", "", "СКС.СО, поз. 5"],
        ["", "Расходные материалы"] + [""] * 7,
        ["2", "Кабель", "", "", "", "м", "1,5", "", ""],
        ["", "Без номера", "", "", "", "м", "1", "", ""],
    ]
    monkeypatch.setattr(
        cad,
        "drawing",
        lambda *a: {
            "data": {"layouts": [dict(tab=1, name="СО_01", tables=[dict(rows=rows, handle="A")])]}
        },
    )
    result = kit_dwg_spec("book", position_prefix="СОТ:")
    assert len(result["skipped"]) == 1
    items = [Spec.model_validate(x) for x in result["rows"]]
    assert [r.delivery for r in items] == ["purchase", "other", "purchase"]
    assert items[1].position == "СОТ:@СО_01-A-4"
    assert items[1].quantity is None and items[1].note == "СКС.СО, поз. 5"
    assert items[2].quantity == 1.5
    assert codes(kit_check_spec(items)) == {"VOLUME_UNVERIFIED", "QTY_UNKNOWN"}


def test_interfaces():
    x = Interface(name="ports", required_by="A", provided_by="B", required=["A1", "A2"], capacity=1)
    result = kit_check_interfaces([x])
    assert result["interfaces"][0]["missing"] is None
    assert codes(result) == {"INTERFACE_UNVERIFIED", "INTERFACE_CAPACITY"}
    x.provided = ["a1", "A1", "A3"]
    result = kit_check_interfaces([x])
    assert result["interfaces"][0]["missing"] == ["A2"]
    assert result["interfaces"][0]["extra"] == ["A3"]
    assert "INTERFACE_REPEAT" in codes(result)
    x.capacity = 2
    x.provided = ["A2", "a1"]
    assert not codes(kit_check_interfaces([x]))


def test_plan_region_and_export(sandbox):
    f = sandbox / "page.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((100, 100), "X1 old")
        page.insert_text((100, 160), "X2")
        page.insert_text((100, 400), "old")
        page.insert_text((350, 100), "X3 old")
        page.insert_text((350, 150), "Rooms X4 old")
        pdf.save(f)
    sheet = dict(
        id="p",
        kind="plan",
        pdf=str(f),
        page=1,
        legend_text="Rooms",
        region_mm=[0, 0, 180, 120],
        exclude_mm=[[114, 0, 180, 120]],
        existing=[dict(mark="X" + str(i), label="old", evidence="photo") for i in [1, 2, 3]],
    )
    model = Project(
        title="Demo",
        coordinate_basis="local",
        sheets=[sheet],
        nodes=[
            dict(
                id="X4",
                point=[1, 2, 3],
                system="A",
                kind="equipment",
                phase="existing",
                issue_sheets=["p"],
            )
        ],
        spec=[dict(position="1", name="reader", delivery="existing")],
    )
    report = run(model)
    assert [m["on_plan"] for m in report["sheets"][0]["existing"]] == [True, False, False, False]
    assert {"SURVEY_ZONE", "SURVEY_SOURCE", "EXISTING_LABEL", "EXISTING_MARK", "PRINT_MARK"} <= codes(
        report
    )
    kit_save_project("demo", model)
    result = kit_export_project("demo")
    assert {"references.csv", "existing.csv"} <= set(result["files"])
    assert "X2" in (Path(result["directory"]) / "existing.csv").read_text("utf-8-sig")
    model.sheets[0].region_mm = None
    assert run(model)["sheets"][0]["existing"][0]["on_plan"] is None


def test_installer(sandbox):
    cmd = [sys.executable, str(storage.REPO / "scripts/connect.py")]
    env = dict(os.environ, CODEX_HOME=str(sandbox))
    subprocess.run(cmd, env=env, check=True)
    skill = sandbox / "skills/aec-design-security-systems/SKILL.md"
    assert (
        skill.read_bytes()
        == (storage.REPO / "skills/aec-design-security-systems/SKILL.md").read_bytes()
    )
    for part in ["SKILL.md", "agents/openai.yaml", "references/process.md"]:
        relative = "skills/aec-engineering-design-process/" + part
        assert (sandbox / relative).read_bytes() == (storage.REPO / relative).read_bytes()
    cfg = (sandbox / "config.toml").read_bytes()
    subprocess.run(cmd, env=env, check=True)
    windows = b"\xef\xbb\xbf" + skill.read_bytes().replace(b"\n", b"\r\n")
    skill.write_bytes(windows)
    subprocess.run(cmd, env=env, check=True)
    assert skill.read_bytes() == windows
    skill.write_bytes(b"custom")
    assert subprocess.run(cmd, env=env).returncode
    assert skill.read_bytes() == b"custom" and (sandbox / "config.toml").read_bytes() == cfg


def test_legacy_numbered_reference(monkeypatch):
    rows = [
        ["3.1", "Рамка", "", "", "", "шт.", "", "", "ЭОМ.СО, поз. 8"],
        ["3.2", "Кабель", "", "", "", "м", "1", "", "ЭОМ.СО, поз. 8"],
        ["", "Учтено в других томах"] + [""] * 7,
        ["", "Шкаф", "", "", "", "", "—", "", "Т. 4, СКС.СО, поз. 12   1 шт."],
        ["", "Шнуры", "", "", "", "", "—", "", "Т. 4, СКС.СО, поз. 1, 2"],
    ]
    monkeypatch.setattr(
        cad,
        "drawing",
        lambda *a: {
            "data": {"layouts": [dict(tab=1, name="СО_01", tables=[dict(rows=rows, handle="A")])]}
        },
    )
    result = kit_dwg_spec("book", position_prefix="СОТ:")["rows"]
    assert [r["accounted_in"] for r in result] == ["ЭОМ:8", "", "СКС:12", ["СКС:1", "СКС:2"]]
    assert [r["delivery"] for r in result] == ["other", "purchase", "other", "other"]


def test_multi_position_owners():
    owners = [
        Spec(name="Крепление", position="СКС:1", quantity=3),
        Spec(name="Труба", position="СКС:2", quantity=5),
    ]
    row = Spec(
        name="Спуск",
        position="СОТ:1",
        delivery="other",
        accounted_in=["СКС:1", "СКС:2"],
        note="Т. 1, СКС.СО, поз. 1, 2   общие",
    )
    assert not codes(kit_check_spec(owners + [row]))
    assert codes(kit_check_spec([owners[1], row])) == {"VOLUME_UNVERIFIED"}
    row.accounted_in = ["СКС:2", "СКС:2"]
    assert codes(kit_check_spec(owners + [row])) == {"VOLUME_REPEAT", "VOLUME_NOTE_MISMATCH"}
