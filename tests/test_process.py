from pathlib import Path
from typing import get_args

import pymupdf
import pytest
from pydantic import ValidationError

from aec_design_kit import storage
from aec_design_kit.model import Project
from aec_design_kit.process import Coordination, Decision, Discipline, Stage
from aec_design_kit.server import (
    kit_design_process,
    kit_design_review,
    kit_design_update,
    kit_inventory,
    kit_record,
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


@pytest.fixture
def complete(sample, sandbox):
    path = sandbox / "test.pdf"
    print_sheet(path)
    sample["sheets"][0].update(pdf=str(path), page=1, size_mm=[210, 297])
    sample["basis"].append(
        dict(kind="standard", citation="Учебное условие", revision="Тест 1", confirmed=True)
    )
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
    assert res["audit"] == "checks_passed" and res["status"] == "needs_work"
    res = kit_design_update("test", 1, 1, [entry("documents"), entry("review")], preview=False)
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
