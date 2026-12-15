from pathlib import Path
from typing import get_args

import pymupdf
import pytest
from pydantic import ValidationError

from aec_design_kit import storage
from aec_design_kit.model import Assembly, Project
from aec_design_kit.process import Coordination, Decision, Discipline, Stage
from aec_design_kit.server import (
    kit_check,
    kit_design_process,
    kit_design_review,
    kit_design_update,
    kit_inventory,
    kit_record,
    kit_save_assembly,
    kit_save_project,
)


def entry(key, **overrides):
    args = dict(
        stage=key,
        solution="Учебный случай " + key,
        evidence=["Модель. Вариант 1"],
        check="Контрольный пример " + key,
    )
    return Decision(**{**args, **overrides})


def save(data, rev=0):
    return kit_save_project("test", Project.model_validate(data), rev)


def print_sheet(path, suffix=""):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((100, 100), "101  T1 " + suffix)
        page.insert_text((450, 200), "Rooms 101 Office")
        pdf.save(path)


def connections(provided):
    return Coordination(
        interfaces=[
            dict(
                name="Точки",
                required_by="СОТ",
                provided_by="СКС",
                required=["T1"],
                provided=provided,
                capacity=1,
            )
        ]
    )


def sign(sample):
    rows = kit_check(project=Project.model_validate(sample), section="requirements")["items"]
    for r, check in zip(sample["requirements"], rows, strict=True):
        assert check["actual"] == 2
        r.update(reviewed_for=check["signature"], decision="verified")


@pytest.fixture
def complete(sample, sandbox):
    path = sandbox / "test.pdf"
    print_sheet(path)
    sample["sheets"][0].update(pdf=str(path), page=1, size_mm=[210, 297])
    example = storage.read("assembly", "outlet-demo")["data"]
    for row in example["parts"] + sample["spec"]:
        row["manufacturer"] = "Demo"
    kit_save_assembly("outlet-demo", Assembly.model_validate(example), 1)
    sample["nodes"][-1]["assembly"]["revision"] = 2
    sample["basis"].extend(
        [
            dict(
                kind="standard",
                citation="Учебное условие",
                revision="Тест 1",
                confirmed=True,
                as_of="2025-01-01",
                status_as_of="confirmed",
                status_evidence="Учебная карточка",
                applicability="Пример",
                snapshot_id="demo",
                clauses={"1": ["Том"]},
            ),
            dict(kind="architecture", citation="План", revision="1", confirmed=True),
            dict(
                kind="brief", citation="Задание", revision="2", confirmed=True, clauses={"2": ["Том"]}
            ),
            dict(
                kind="manufacturer",
                citation="Паспорт",
                revision="1",
                confirmed=True,
                url="https://example.invalid/demo",
                locator="стр. 1, комплект",
                products=[["Demo", "DEMO-M"], ["Demo", "DEMO-F"]],
            ),
        ]
    )
    sample["tie_ins_not_applicable"] = "Отдельная учебная система"
    sample["requirements"] = [
        dict(
            id=k,
            source=b,
            clause=k,
            volume="Том",
            criterion="Две линии",
            solution="L1, L2",
            sheets=["01"],
            evidence="План, гнёзда",
            metric=dict(kind="link_count", refs=["L1", "L2"], unit="шт.", minimum=2),
        )
        for k, b in [("1", "Учебное условие"), ("2", "Задание")]
    ]
    sign(sample)
    save(sample)
    result = kit_design_update(
        "test", 1, 0, [entry(k) for k in get_args(Stage)], connections(["T1"]), False
    )
    assert result["status"] == "ready_for_human_review"
    assert result["next"] == []
    return sample


def stale(result):
    return [k for k, v in result["stages"].items() if v["status"] == "recheck"]


def test_method():
    method = kit_design_process()
    assert tuple(method["profiles"]) == get_args(Discipline)
    assert tuple(x["stage"] for x in method["stages"]) == get_args(Stage)
    seen = set()
    for row in method["stages"]:
        assert all(row[k] for k in ("inputs", "actions", "output", "acceptance", "return_to"))
        assert set(row["depends_on"]) <= seen
        seen.add(row["stage"])
    one = kit_design_process("СКС", "equipment")
    assert len(one["stages"]) == 1
    assert list(one["profiles"]) == ["СКС"] and "лючков" in one["profiles"]["СКС"]


def test_start_and_preview(sample):
    save(sample)
    result = kit_design_review("test")
    assert result["next"] == ["inputs"]
    assert result["design_revision"] == 0 and not kit_inventory()["designs"]
    preview = kit_design_update("test", 1, 0, [entry("inputs")])
    assert preview["next"] == ["scope"] and not kit_inventory()["designs"]
    info = kit_design_update(
        "test", 1, 0, [entry("inputs", open_items=["Уточнить версию АР"])], preview=False
    )
    assert info["next"] == ["inputs"] and info["stages"]["inputs"]["status"] == "open"
    assert kit_record("design", "test")["data"]["decisions"]["inputs"]["decision"]["open_items"]
    assert kit_record("project", "test")["revision"] == 1
    assert kit_inventory()["designs"][0]["revision"] == 1


def test_validations(sample):
    save(sample)
    with pytest.raises(ValidationError):
        entry("inputs", check="   ")
    with pytest.raises(ValidationError):
        entry("inputs", evidence=[])
    with pytest.raises(ValidationError):
        Coordination(interfaces=[])
    with pytest.raises(ValueError, match="Повтор"):
        kit_design_update("test", 1, 0, [entry("inputs")] * 2)
    with pytest.raises(ValueError, match="Передайте"):
        kit_design_update("test", 1, 0)
    with pytest.raises(ValueError, match="Проект изменился"):
        kit_design_update("test", 2, 0, [entry("inputs")])
    with pytest.raises(ValueError, match="Решения изменились"):
        kit_design_update("test", 1, 5, [entry("inputs")])
    with pytest.raises(ValueError, match="Проект изменился"):
        storage.save("design", "test", {}, 0, project_revision=2)


def test_partial_is_not_ready(sample):
    save(sample)
    res = kit_design_update("test", 1, 0, [entry(k) for k in get_args(Stage)], preview=False)
    assert res["status"] == "needs_work"
    for key, code in (
        ("documents", "PDF_MISSING"),
        ("review", "STANDARD_REQUIRED"),
        ("coordination", "INTERFACES_REQUIRED"),
    ):
        assert code in {i["code"] for i in res["stages"][key]["findings"]}
    res = kit_design_update(
        "test",
        1,
        1,
        [entry("coordination")],
        Coordination(not_applicable="В учебном примере одна система"),
    )
    assert res["next"] == ["documents"]


def test_geometry_and_partial_recheck(complete):
    complete["nodes"][0]["point"][0] += 100
    save(complete, 1)
    res = kit_design_review("test")
    assert res["status"] == "needs_work"
    assert res["next"] == ["sizing", "routes"]
    assert res["impact"]["review_links"] == ["L1", "L2"]
    assert res["impact"]["review_sheets"] == ["01"]
    assert res["stages"]["equipment"]["status"] == "recorded"
    rep = kit_design_update("test", 2, 1, [entry("sizing"), entry("routes")], preview=False)
    assert rep["next"] == ["details"]
    assert kit_design_review("test")["impact"]["before"] == 1
    assert kit_record("design", "test", 1)["data"]["decisions"]["routes"]["project_revision"] == 1
    assert kit_record("design", "test", 2)["data"]["decisions"]["routes"]["project_revision"] == 2


def test_change_document_in_place(complete):
    path = Path(complete["sheets"][0]["pdf"])
    print_sheet(path, "Rev2")
    res = kit_design_review("test")
    assert res["changed_pdfs"] == ["01"]
    assert res["project_revision"] == 1 and res["design_revision"] == 1
    assert stale(res) == ["documents", "review"]
    assert res["audit"] == "review" and res["status"] == "needs_work"
    assert "recheck" in kit_check(name="test", section="requirements")["items"][0]["flags"]
    sign(complete)
    save(complete, 1)
    res = kit_design_update("test", 2, 1, [entry("documents"), entry("review")], preview=False)
    assert res["status"] == "ready_for_human_review" and not res["changed_pdfs"]


def test_spec_and_basis_changes(complete):
    complete["spec"][0]["quantity"] = 3
    save(complete, 1)
    res = kit_design_review("test")
    assert stale(res) == ["schedule", "coordination", "documents", "review"]
    res = kit_design_update("test", 2, 1, [entry("schedule")])
    assert res["stages"]["schedule"]["status"] == "open"
    complete["basis"][0]["revision"] = "Изменилось задание"
    save(complete, 2)
    assert len(stale(kit_design_review("test"))) == 11


def test_design_decision_propagates(complete):
    change = entry("equipment", solution="Пересмотрено исполнение сборки")
    res = kit_design_update("test", 1, 1, [change], preview=False)
    assert res["next"] == ["sizing", "routes"]
    assert kit_design_review("test")["status"] == "needs_work"
    assert (
        kit_record("design", "test", 1)["data"]["decisions"]["equipment"]["decision"]["solution"]
        != change.solution
    )


def test_missing_assignment(complete):
    res = kit_design_update("test", 1, 1, [entry("coordination")], connections([]), False)
    assert res["next"] == ["coordination"]
    assert res["stages"]["coordination"]["findings"][0]["code"] == "INTERFACE_MISSING"
    assert kit_design_review("test")["status"] == "needs_work"


def test_excess_length_blocks_check(complete):
    complete["links"][0]["max_length_m"] = 4.5
    save(complete, 1)
    res = kit_design_update("test", 2, 1, [entry(k) for k in get_args(Stage)])
    assert res["next"] == ["sizing"]
    assert res["status"] == "needs_work"
    assert res["stages"]["sizing"]["findings"][0]["code"] == "LENGTH_LIMIT"


def test_brief_across_volumes_and_missing_index(complete):
    complete["basis"][3]["clauses"]["2"].append("Дополнение")

    def report():
        return kit_check(project=Project.model_validate(complete), section="requirements")["items"]

    assert report()[0]["status"] == "missing" and report()[0]["volume"] == "Дополнение"
    r = complete["requirements"][0]
    r.update(metric=dict(kind="room_area_m2", minimum=25, refs=["A"], unit="м²"))
    assert report()[1]["actual"] == 24 and "outside" in report()[1]["flags"]
    r["metric"] = dict(kind="purchase_qty", minimum=1, refs=["1"], unit="м")
    assert report()[1]["actual"] is None
    r["metric"]["unit"] = "шт."
    assert report()[1]["actual"] == 2
    complete["requirements"].append(dict(r, id="another"))
    assert "duplicate" in report()[1]["flags"]


def test_input_replacement_and_product_variant(complete, sandbox):
    from aec_design_kit.storage import sha

    path = sandbox / "brief.txt"
    path.write_text("version 1")
    complete["basis"][3].update(file=str(path), sha256=sha(path))
    sign(complete)
    save(complete, 1)
    assert not kit_check(name="test", section="sources")["items"][3]["flags"]
    path.write_text("version 2")
    assert "changed" in kit_check(name="test", section="sources")["items"][3]["flags"]
    assert "source" in kit_check(name="test", section="requirements")["items"][1]["flags"]
    assert kit_design_review("test")["stages"]["inputs"]["finding_count"]
    complete["basis"][-1]["products"][0][1] = "DEMO-M2"
    docs = kit_check(project=Project.model_validate(complete), section="passports")["items"]
    assert [r["sku"] for r in docs if not r["documents"]] == ["DEMO-M"]


def test_tie_ins_shared_capacity_and_location(complete):
    complete.pop("tie_ins_not_applicable")
    complete["basis"].append(dict(kind="survey", citation="Field", revision="1", confirmed=True))
    a = dict(
        id="A",
        system="ОВ",
        asset="duct",
        network_source="Field",
        architecture_source="План",
        room="A",
        sheet="01",
        observed=[2000, 3000, 3500],
        proposed=[2000, 3000, 3500],
        evidence="drawing",
        unit="л/с",
        capacity=9,
        occupied=2,
        demand=4,
        compatible=True,
    )
    complete["tie_ins"] = [a]

    def report():
        return kit_check(project=Project.model_validate(complete), section="tie_ins")["items"]

    assert report()[0]["remaining"] == 3 and not report()[0]["flags"]
    complete["tie_ins"].append(dict(a, id="B", proposed=[7000, 3000, 3500]))
    assert report()[0]["remaining"] == -1
    assert {"position", "outside", "shortage"} <= set(report()[1]["flags"])


def test_assignments_exchange(complete):
    import json

    from aec_design_kit.server import kit_export_project

    a = dict(
        id="A",
        revision="1",
        sender="ОВ",
        recipient="АР",
        source="План",
        function="отверстие",
        required=["D"],
        instruction="Проём",
        status="issued",
        issued_on="2025-02-01",
    )
    complete["assignments"] = [a]
    save(complete, 1)
    folder = Path(kit_export_project("test")["directory"])
    sent = json.loads((folder / "assignments.json").read_text("utf8"))
    a.update(
        status="checked",
        received_on="2025-02-02",
        response_to=sent[0]["signature"],
        provided=["D"],
        result_sheets=["01"],
        response="Принято",
        check="Проверено по плану",
    )

    def checks():
        return kit_check(project=Project.model_validate(complete), section="assignments")["items"]

    assert not checks()[0]["flags"]
    a.update(revision="2", instruction="Больше", required=["E"])
    assert "revision" in checks()[0]["flags"] and checks()[0]["missing"] == ["E"]
    complete["assignments"].append(dict(a, id="B", sender="ВК"))
    assert all("duplicate" in r["flags"] for r in checks())


@pytest.mark.parametrize("status", ["unknown", "not_in_force", "conflict"])
def test_standard_status_blocks_review(complete, status):
    complete["basis"][1]["status_as_of"] = status
    save(complete, 1)
    report = kit_design_review("test")
    assert report["status"] == "needs_work"
    assert report["stages"]["inputs"]["findings"][0]["code"] == "INPUT_CHECK"
    assert "source" in kit_check(name="test", section="requirements")["items"][0]["flags"]
