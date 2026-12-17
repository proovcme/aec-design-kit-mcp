import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from aec_design_kit import panels, storage, topology
from aec_design_kit.sheet_review import SheetCheck, review


@pytest.fixture
def register():
    return json.loads((storage.REPO / "examples/panels.json").read_text("utf8"))["data"]


def run(d):
    return panels.check(panels.PanelReview.model_validate(d))


def codes(r):
    return {f["code"] for f in r["findings"]}


def test_modes_and_spares(register):
    r = run(register)
    assert not codes(r)
    assert r["boards"]["A"]["phase_a"] == dict(L1=4, L2=4, L3=4)
    assert r["boards"]["B"]["phase_a"] == dict(L1=0, L2=5, L3=0)
    assert r["boards"]["A"]["spare_pct"] == 50
    assert r["boards"]["A"]["free_pct"] == 33.333333
    assert r["modes"]["I"]["feeds_kw"] == {"F1": 2.07, "F2": 1.8}
    assert r["modes"]["II"]["feeds_kw"] == {"F1": 3.37, "F2": 0.5}
    assert sum(r["quantities"].values()) == 4
    register["feed_spread"] = dict(base="mean", maximum_pct=20)
    r = run(register)
    assert codes(r) == {"FEED_SPREAD"} and r["findings"][0]["mode"] == "II"
    register["modes"][1]["feeds"]["F1"]["boards"].remove("B")
    register["modes"][1]["disconnected"] = ["B"]
    register["modes"][1]["input_kw"] = {}
    assert run(register)["modes"]["II"]["feeds_kw"]["F1"] == 2.07


def test_unknown_load_or_duplicate_does_not_pass(register):
    one, two = register["modes"]
    one["input_kw"] = {}
    one["feeds"]["F1"]["extra_kw"] = None
    two["feeds"]["F2"]["boards"].append("B")
    r = run(register)
    assert codes(r) == {"UNKNOWN_INPUT", "UNKNOWN_EXTERNAL", "FEED_ASSIGNMENT"}
    for m in r["modes"].values():
        assert m["feeds_kw"] == {"F1": None, "F2": None}
        assert m["spread_pct"] is None
    one["input_kw"]["A"] = 0
    two["feeds"]["F2"]["boards"] = ["X"]
    assert "UNEXPECTED_INPUT" in codes(run(register))
    assert any(f.get("board") == "X" for f in run(register)["findings"])


def test_printed_positions_and_quantities(register):
    sheets = register["views"][0]["sheets"]
    sheets[1]["highest_a"] = 0
    sheets[1]["lines"] = deepcopy(sheets[0]["lines"])
    sheets[2]["lines"][0].update(sku="X", phase="L1", kw=9, current_a=8, demand_kw=8)
    sheets[2]["lines"][1]["breaker"] = "Q9"
    register["spec_quantities"]["DEMO-1"] += 1
    r = run(register)
    assert codes(r) == {
        "PRINT_MISMATCH",
        "DUPLICATE_DEVICE",
        "EXTRA_DEVICE",
        "MISSING_DEVICE",
        "SPEC_QUANTITY",
    }
    assert {f.get("field") for f in r["findings"] if "field" in f} == {
        "highest_a",
        "phase",
        "sku",
        "kw",
        "current_a",
        "demand_kw",
    }
    assert r["findings"][0]["source"] == "Лист 2"
    assert r["quantities"]["DEMO-1"] == 3


def test_no_early_rounding_or_zero_silent_pass(register):
    register["views"] = []
    b = register["panels"][0]
    b["limit_a"] = 4
    b["circuits"][0].update(kw=2.76001)
    assert codes(run(register)) == {"CURRENT_LIMIT"}
    b["circuits"][0].update(phase="L1")
    b["din_used"] = 25
    assert codes(run(register)) == {"CURRENT_LIMIT", "ZERO_BASE", "DIN_SPACE"}
    b["circuits"][0].update(demand=0)
    b.pop("din_total")
    b.pop("din_used")
    r = run(register)
    assert codes(r) == {"NO_DIN_DATA", "ZERO_BASE"}
    assert r["boards"]["A"]["highest_a"] == 0 and r["boards"]["A"]["spare"] == 1
    assert r["boards"]["A"]["installed_kw"] == 2.76001


def test_threshold_and_base(register):
    register["views"] = []
    register["spec_quantities"] = None
    register["panels"][0]["circuits"].append(
        dict(phase="L1", group="G", breaker="Q3", kw="0.138", pf=1, demand=1, sku="Z")
    )
    assert not codes(run(register))
    register["phase_spread"]["maximum_pct"] = 14
    assert codes(run(register)) == {"PHASE_SPREAD"}
    register["phase_spread"]["base"] = "max"
    assert not codes(run(register))
    register["min_spare_pct"] = 40
    assert codes(run(register)) == {"SPARE_DEVICES"}


def test_direct_lines_not_whole_board(register):
    b = register["panels"][0]
    b["direct_only"] = True
    with pytest.raises(ValidationError):
        run(register)
    for k in ("limit_a", "din_total", "din_used"):
        b.pop(k)
    b["circuits"].pop()
    register["spec_quantities"]["DEMO-1"] -= 1
    register["views"][0]["sheets"].pop(1)
    register["views"][0]["sheets"][0]["installed_kw"] = None
    assert not codes(run(register))


@pytest.mark.parametrize(
    "changes",
    [
        dict(pf=0),
        dict(pf=True),
        dict(kw=None),
        dict(spare=True),
        dict(demand=-1),
        dict(kw="NaN"),
        dict(unknown="X"),
    ],
)
def test_invalid_register(register, changes):
    register["panels"][0]["circuits"][0].update(changes)
    with pytest.raises(ValidationError):
        run(register)


def test_unique_board_and_device(register):
    b = register["panels"][0]
    register["panels"].append(b)
    with pytest.raises(ValidationError):
        run(register)
    register["panels"].pop()
    b["circuits"].append(b["circuits"][0])
    with pytest.raises(ValidationError):
        run(register)


def test_flow_and_xy():
    d = json.loads((storage.REPO / "examples/networks.json").read_text("utf8"))["data"]

    def go():
        return topology.compare(topology.Comparison.model_validate(d))

    r = go()
    assert not codes(r)
    assert r["views"]["План"]["xy_mm"] == 1200
    assert r["views"]["Схема"]["xy_mm"] is None
    d["views"]["Схема"]["edges"][0] = dict(start="O", end="T")
    assert codes(go()) == {"FLOW_DIRECTION", "REVERSED_LINK"}
    d["direction"] = "either"
    assert not codes(go())
    d["views"]["План"]["edges"][0] = dict(start="O", end="T")
    d["direction"] = "toward"
    assert codes(go()) == {"FLOW_DIRECTION"}
    d["reference"] = "X"
    with pytest.raises(ValidationError):
        go()


def test_independently_valid_networks_with_different_connections():
    def view(pairs):
        return dict(
            kind="tree",
            source="A",
            nodes=dict.fromkeys("ABCD"),
            evidence="drawing",
            edges=[dict(start=a, end=b, cable=c) for a, b, c in pairs],
        )

    plan = view(["AB1", "BC2", "BD3"])
    log = view(["AB1", "BC3", "CD2"])
    diagram = deepcopy(plan)
    d = dict(reference="plan", views=dict(plan=plan, journal=log, diagram=diagram))

    def go():
        return topology.compare(topology.Comparison.model_validate(d))

    assert codes(go()) == {"LINK_MISSING", "LINK_EXTRA", "MARK_MISMATCH"}
    assert {f["view"] for f in go()["findings"]} == {"journal"}
    diagram["source"] = "D"
    diagram["edges"][1].pop("cable")
    assert {"NO_MARK", "NETWORK_MISMATCH"} <= codes(go())
    diagram["nodes"]["Z"] = None
    assert {"DISCONNECTED", "NODE_EXTRA"} <= codes(go())


@pytest.mark.parametrize("axis", ["x", "y"])
def test_drawing_fields(axis):
    bands = [
        dict(ref="F1", lower=0, upper=30, marks=dict(group=5, apparatus=15)),
        dict(ref="F2", lower=30, upper=60, marks=dict(group=35, apparatus=55)),
    ]
    diag = dict(
        kind="schematic",
        text="Питание",
        bbox=[0, 0, 60, 60],
        circuit_refs=["F1", "F2"],
        alignment=dict(axis=axis, required=["group", "apparatus"], bands=bands),
    )
    stamp = dict(text="Основная надпись", bbox=[0, 60, 60, 95])

    def go():
        return review(SheetCheck(sheet="A", diagrams=[diag], protected=[stamp]))

    assert not codes(go())
    stamp["bbox"][1] = 59
    bands[1].update(lower=28, upper=61, marks=dict(group=22), ref="G")
    assert codes(go()) == {
        "BAND_REF",
        "BAND_OVERLAP",
        "BAND_OUTSIDE",
        "BAND_SHIFT",
        "BAND_MISSING",
        "DIAGRAM_PROTECTED",
    }


def test_feed_limit_unknowns_and_zero_base(register):
    register["modes"][0]["feeds"]["F1"]["limit_kw"] = 2.0699999
    register["feed_spread"] = dict(base="min", maximum_pct=500)
    register["modes"][1]["feeds"]["F2"]["extra_kw"] = 0
    assert codes(run(register)) == {"FEED_LIMIT", "ZERO_BASE"}
    register["modes"] = []
    assert codes(run(register)) == {"NO_MODES"}


def test_missing_header_and_unreported_phase(register):
    sheets = register["views"][0]["sheets"]
    sheets[1]["installed_kw"] = None
    sheets[1]["lines"][0]["phase"] = "L1"
    result = run(register)
    assert {f["field"] for f in result["findings"]} == {"installed_kw", "phase"}
    assert all(f["source"] == "Лист 2" for f in result["findings"])


def test_phase_pq_sums_signed_reactive_power_before_taking_magnitudes(register):
    c = dict(phase="L1", kw=0.69, demand=1, sku="Z")
    board = dict(
        id="S",
        supply="L1",
        limit_a=6,
        circuits=[
            dict(c, breaker="Q1", group="G1", demand_kvar=0.92),
            dict(c, breaker="Q2", group="G2", demand_kvar=-0.92),
        ],
    )
    data = dict(evidence="demo", method="phase_pq", panels=[board], line_neutral_v=230)
    result = run(data)
    assert not codes(result)
    b = result["boards"]["S"]
    assert b["current_a"] == {"Q1": 5, "Q2": 5}
    assert b["highest_a"] == 6 and b["margin_a"] == 0 and b["apparent_kva"] == 1.38
    assert b["phase_kvar"]["L1"] == 0
    board["circuits"][1]["demand_kvar"] = 0.92
    assert codes(run(data)) == {"CURRENT_LIMIT"}
    assert run(data)["boards"]["S"]["highest_a"] == 10
    board["circuits"][1]["pf"] = 0.6
    with pytest.raises(ValidationError):
        run(data)
    register["method"] = "phase_pq"
    with pytest.raises(ValidationError):
        run(register)
