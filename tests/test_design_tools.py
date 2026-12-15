from copy import deepcopy

import pytest
from pydantic import ValidationError

from aec_design_kit import storage
from aec_design_kit.audit import run
from aec_design_kit.cables import Cut, pack, plan
from aec_design_kit.capacity import AddressPool, FieldZone, LoadGroup, capacity, coverage
from aec_design_kit.model import Project
from aec_design_kit.paths import Corridor
from aec_design_kit.selection import Alternative, Criterion
from aec_design_kit.server import kit_compare_options, kit_edit_project, kit_record, kit_route_options


def test_pareto():
    criteria = [
        Criterion(id="flow", unit="л/с", minimum=2, prefer="max", evidence="brief"),
        Criterion(id="cost", unit="руб.", prefer="min", evidence="budget"),
        Criterion(id="material", unit="type", allowed=["A", "B"], evidence="spec"),
    ]

    def variant(name, flow, cost, unit="л/с", proof=True, material="A"):
        return Alternative(
            id=name,
            parameters={
                k: dict(value=v, unit=u, evidence="sheet", confirmed=proof)
                for k, v, u in [
                    ("flow", flow, unit),
                    ("cost", cost, "руб."),
                    ("material", material, "type"),
                ]
            },
        )

    options = [
        variant("a", 2, 4),
        variant("b", 3, 6),
        variant("c", 2, 9),
        variant("d", 1, 1),
        variant("e", 8, 1, proof=False),
        variant("f", 8, 2, "м³/ч"),
        variant("g", 8, 1, material="D"),
    ]
    report = kit_compare_options(criteria, options)
    assert report["shortlist"] == ["a", "b"]
    assert [r["status"] for r in report["options"][3:]] == [
        "excluded",
        "unknown",
        "unknown",
        "excluded",
    ]
    with pytest.raises(ValidationError):
        variant("h", True, 1)


def test_corridors():
    def edge(id, a, b, length, **kwargs):
        return Corridor(
            **dict(
                dict(
                    id=id,
                    start=a,
                    end=b,
                    length_m=length,
                    available=True,
                    evidence="plan",
                    remaining=4,
                    phase="retained",
                ),
                **kwargs,
            )
        )

    routes = [
        edge("A", "1", "2", 4),
        edge("B", "2", "3", 4),
        edge("C", "1", "3", 5, phase="new", one_way=True),
        edge("D", "1", "3", 1, available=False),
        edge("E", "1", "3", 2, remaining=None),
        edge("F", "1", "3", 3, remaining=1),
        edge("G", "1", "3", 1, evidence=""),
    ]

    def check(a, b, limit):
        return kit_route_options(routes, a, b, 1, limit, 2, "шт.")

    result = check("1", "3", 9)
    assert [(r["total_m"], r["new_m"]) for r in result["options"]] == [(6, 5), (9, 0)]
    assert result["excluded"] == dict(D="blocked", E="unknown_capacity", F="capacity", G="unverified")
    assert not check("3", "1", 8)["options"]
    assert len(check("1", "3", 8)["options"]) == 1


STOCK = dict(manufacturer="Demo", sku="D", reel_m=50)
REUSE = dict(
    asset="line",
    port="cab/panel/1",
    evidence="record",
    decision="accepted",
    available_m=20,
    measured=True,
    ends_verified=True,
    service_released=True,
    continuous=True,
    test_passed=True,
    protocol="test",
    tested_as="X",
)


def cut(i, length=20, reuse=None, batch=""):
    return Cut(
        id=i,
        target="socket/" + i,
        stock={**STOCK, "batch": batch},
        requirement="X",
        required_m=length,
        cut_m=length,
        reuse=reuse,
    )


def test_cut_scenarios():
    r = plan(
        [
            cut("a", reuse=REUSE),
            cut("b", reuse=dict(REUSE, asset="other", port="2", measured=False)),
            cut("c", batch="x"),
            cut("d"),
        ]
    )
    assert (r["gross_m"], r["confirmed_m"], r["scenario_m"]) == (80, 60, 40)
    assert r["states"] == dict(new=2, candidate=1, accepted=1)
    assert len(r["lots"]) == 2 and all(lot["confirmed"]["count"] == 1 for lot in r["lots"])
    assert plan([cut("a", 51)])["lots"][0]["confirmed"]["count"] is None
    assert plan([cut("a", reuse=dict(REUSE, decision="rejected"))])["confirmed_m"] == 20
    assert len(pack([("a", 6), ("b", 5), ("c", 3), ("d", 2), ("e", 2), ("f", 2)], 10)) == 2


@pytest.mark.parametrize(
    "change",
    [
        {"asset": "other"},
        {"port": "other"},
        {"tested_as": "Y"},
        {"available_m": 17},
        {"test_passed": False},
    ],
)
def test_no_false_deduction(change):
    rows = [cut("a", reuse=dict(REUSE, **change))]
    if set(change) & {"asset", "port"}:
        rows.append(cut("b", reuse=REUSE))
    r = plan(rows)
    assert r["states"] == {"blocked": len(rows)} and r["confirmed_m"] == r["scenario_m"] == r["gross_m"]


def test_capacity():
    a = dict(
        id="bus",
        first=1,
        last=4,
        allocations={"A": [1, 2], "B": [3]},
        extra_required=1,
        evidence="index",
        occupancy_evidence="survey",
    )
    g = dict(
        id="duty",
        unit="kW",
        loads={"A": 0.1, "B": 0.2},
        limits=[dict(value=1, evidence="A"), dict(value=0.3, evidence="B")],
        evidence="plan",
    )
    assert capacity([AddressPool(**a)], [LoadGroup(**g)])["review_required"]
    checked = capacity([AddressPool(**a, occupied=[])], [LoadGroup(**g, retained=0)])
    assert not checked["review_required"] and checked["loads"][0]["headroom"] == 0
    conflict = capacity([AddressPool(**a, occupied=[1, 6])], [LoadGroup(**g, retained=1)])
    assert conflict["addresses"][0]["duplicates"] == [1] and conflict["addresses"][0][
        "out_of_range"
    ] == [6]
    assert conflict["loads"][0]["status"] == "conflict"


def test_circle_geometry():
    def zone(id, points, m=2):
        return FieldZone(
            id=id,
            boundary=[(0, 0), (0, 1000), (1000, 1000), (1000, 0)],
            points=points,
            radius_mm=1000,
            multiplicity=m,
            evidence="calculation",
            holes=[[(20, 20), (20, 120), (120, 120), (120, 20)]],
        )

    r = coverage([zone("z", {"a": (500, 500), "b": (510, 510)})])
    assert not r["review_required"] and r["zones"][0]["area_m2"] == 0.99
    r = coverage([zone("z", {"a": (500, 500), "b": (500, 500), "c": (50, 50)})])["zones"][0]
    assert (
        r["outside"] == ["c"]
        and r["repeated"] == ["b"]
        and r["uncovered_m2"] == 0.99
        and r["check_xy_mm"]
    )
    assert coverage([zone("z", {"a": (500, 500)}, 1), zone("z2", {"a": (500, 500)}, 1)])[
        "review_required"
    ]


def test_existing_tray_and_order(sample):
    e = sample["edges"][0]
    e["phase"] = "existing"
    first = sample["links"][0]
    first.update(target_port="1", stock=STOCK, reuse=REUSE, cable="X")
    second = sample["links"][1]
    second.update(target_port="2", stock=STOCK)

    def audit():
        return run(Project.model_validate(sample))

    assert audit()["routes"][0]["fill_pct"] is None
    e.update(retained_mm2=1590, retained_evidence="survey")
    report = audit()
    assert report["routes"][0]["fill_pct"] > 40
    assert "OVERFILL" in {i["code"] for i in report["findings"]}
    assert [r["cut_m"] for r in report["journal"]] == [0, 6]
    assert sum(r["qty"] for r in report["bom"]["parts"] if r["sku"] == "D") == 6
    first["target_port"] = ""
    assert audit()["journal"][0]["cut_m"] == 6
    first["target_port"] = "2"
    assert all(r["state"] == "blocked" for r in audit()["journal"])


def test_obstacle_and_legacy_record(sample):
    o = dict(
        id="wall",
        boundary=[[2000, 980], [2010, 980], [2010, 1050], [2000, 1050]],
        bottom_mm=40,
        top_mm=900,
        evidence="AR",
    )
    storage.save("project", "old", deepcopy(sample), 0)
    assert kit_record("project", "old", section="obstacles")["total"] == 0
    assert "TRAY_OBSTACLE" in {
        r["code"] for r in kit_edit_project("old", 1, "obstacles", [o])["findings"]
    }
    o["bottom_mm"] = 50
    assert "TRAY_OBSTACLE" not in {
        r["code"] for r in kit_edit_project("old", 1, "obstacles", [o])["findings"]
    }
    sample["nodes"][-1].update(clearance=[1000, 900, 0, 2100, 1400, 800])
    sample["obstacles"] = [o]
    assert "ACCESS_OBSTACLE" in {r["code"] for r in run(Project.model_validate(sample))["findings"]}


def test_non_cable_scope(sample):
    p = Project(
        title="АР",
        coordinate_basis="local",
        network_not_applicable="план мебели",
        purchase_not_applicable="вне объёма",
    )
    assert not any("PARTIAL" in r["code"] for r in run(p)["findings"])
    with pytest.raises(ValidationError):
        Project.model_validate(dict(sample, network_not_applicable="отдельная система"))


def test_find_passport_local(sandbox):
    import pymupdf

    from aec_design_kit.server import kit_find_passport

    path = sandbox / "product.pdf"
    with pymupdf.open() as pdf:
        for text in ["TT-100", "TT-10B", "TT-10", "TT-10-S", ""]:
            pdf.new_page().insert_text((10, 20), text)
        pdf.save(path)
    r = kit_find_passport("Demo", "TT-10", [str(path)], False)
    assert r["documents"][0]["pages"] == [3]
    assert r["documents"][0]["pages_without_text"] == 1
    assert not r["cards"]


def test_assignment_round_trip(sample, sandbox):
    import json
    from pathlib import Path

    from aec_design_kit.server import kit_exchange_assignments, kit_export_project, kit_save_project

    basic = dict(kind="architecture", citation="AR", revision="7", confirmed=True)
    job = dict(
        id="task",
        revision="1",
        sender="ОВ",
        recipient="АР",
        source="AR",
        function="проём",
        required=["D"],
        instruction="Проём",
        status="issued",
        issued_on="2025-02-01",
    )
    sample["basis"].append(basic)
    kit_save_project("a", Project.model_validate(dict(sample, assignments=[job])))
    kit_save_project("b", Project.model_validate(sample))
    path = Path(kit_export_project("a")["directory"]) / "assignments.json"
    assert kit_exchange_assignments("b", 1, str(path))["preview"]
    assert kit_record("project", "b", section="assignments")["total"] == 0
    assert kit_exchange_assignments("b", 1, str(path), False)["revision"] == 2
    received = json.loads(path.read_text("utf8"))[0]
    response = dict(
        job,
        status="fulfilled",
        received_on="2025-02-01",
        response_to=received["signature"],
        response="Принято",
        provided=["D"],
        result_sheets=["01"],
    )
    kit_edit_project("b", 2, "assignments", [response], preview=False)
    reply = Path(kit_export_project("b")["directory"]) / "assignments.json"
    assert kit_exchange_assignments("a", 1, str(reply), False)["revision"] == 2
    assert kit_record("project", "a", section="assignments")["data"][0]["status"] == "fulfilled"
    bad = sandbox / "bad.json"
    packet = json.loads(reply.read_text("utf8"))
    packet[0]["required"] = ["A"]
    bad.write_text(json.dumps(packet))
    with pytest.raises(ValueError):
        kit_exchange_assignments("a", 2, str(bad), False)
    assert kit_record("project", "a")["revision"] == 2
