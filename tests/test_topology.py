from aec_design_kit.topology import Network, catalogue, check


def codes(kind="path", edges=(("a", "b"), ("b", "c")), **extra):
    nodes = extra.pop("nodes", {"a": (0, 0), "b": (10, 0), "c": (10, 10)})
    return {
        f["code"]
        for f in check(
            Network(
                kind=kind,
                source="a",
                nodes=nodes,
                edges=[dict(start=a, end=b) for a, b in edges],
                evidence="РЭ",
                **extra,
            )
        )["findings"]
    }


def test_topology():
    assert not codes(order=["a", "b", "c"], profile="rs485")
    assert not codes("ring", (("a", "b"), ("b", "c"), ("c", "a")))
    assert not codes("star", (("a", "b"), ("a", "c")))
    assert "NOT_RADIAL" in codes("star")
    assert "OPEN_RING" in codes("ring")
    assert "DISCONNECTED" in codes(edges=(("a", "b"),))
    assert "ORDER_MISMATCH" in codes(order=["a", "c", "b"])
    assert "OVERLAP" in codes(nodes=dict(a=(0, 0), b=(10, 0), c=(6, 0)))
    assert "UNJOINED_CROSSING" in codes(
        "tree",
        (("a", "b"), ("a", "c"), ("c", "d")),
        nodes=dict(a=(0, 0), b=(10, 0), c=(5, 2), d=(5, -2)),
    )
    assert "BRANCH" in codes(
        "path",
        (("a", "b"), ("b", "c"), ("b", "d")),
        nodes=dict(a=(0, 0), b=(10, 0), c=(10, 2), d=(10, -2)),
    )
    assert "PROFILE_MISMATCH" in codes(profile="dpls-ring")
    assert "UNKNOWN_NODE" in codes(edges=(("a", "d"),))


def test_catalogue():
    out = catalogue()
    assert len(out["sections"]) == 10
    for section, g in out["sections"].items():
        assert g["profiles"]
        if section != "ВК":
            assert g["symbols"]
    assert catalogue("ВК", "самотёчная")["sections"]["ВК"]["profiles"][0]["id"] == "gravity-drain"
    assert catalogue("СПС", "дымовой")["sections"]["СПС"]["symbols"]


def test_save_and_read_topology():
    import pytest

    from aec_design_kit.server import kit_get_topology, kit_save_topology

    net = Network(
        kind="path",
        profile="rs485",
        source="a",
        nodes={"a": (0, 0), "b": (0, 100)},
        edges=[dict(start="a", end="b")],
        evidence="Тест",
        order=["a", "b"],
    )
    assert kit_save_topology("АК", "line", net)["saved"] is None
    assert kit_save_topology("СКС", "line", net, preview=False)["saved"] is None
    assert not catalogue("АК")["sections"]["АК"]["saved"]
    assert kit_save_topology("АК", "line", net, preview=False)["saved"]["revision"] == 1
    assert kit_save_topology("АК", "line", net, preview=False)["saved"]["unchanged"]
    net.nodes["b"] = (20, 100)
    with pytest.raises(ValueError):
        kit_save_topology("АК", "line", net, preview=False)
    kit_save_topology("АК", "line", net, expected_revision=1, preview=False)
    assert kit_get_topology("АК", "line", 1)["check"]["length_mm"] == 100
    assert kit_get_topology("АК", "line")["check"]["length_mm"] > 100
    assert catalogue("АК", "line")["sections"]["АК"]["saved"][0]["revision"] == 2
    assert not catalogue("СКС")["sections"]["СКС"]["saved"]
    net.evidence = None
    assert kit_save_topology("АК", "other", net, preview=False)["saved"] is None


def test_local_symbols(sandbox):
    import json
    import shutil

    from aec_design_kit import cad, storage

    p = sandbox / "library"
    p.mkdir()
    src = storage.REPO / "library" / "symbols-sps.json"
    d = json.loads(src.read_text("utf8"))
    d["label"] = "СПЗ · План"
    d["disciplines"] = ["ОВ", "СПЗ"]
    (p / "sample.json").write_text(json.dumps(d), "utf8")
    shutil.copyfile(src.with_suffix(".dwg"), p / "sample.dwg")
    cad.load_library()
    data = catalogue("СПЗ", "дымовой")["sections"]["СПЗ"]["symbols"]
    assert data[0]["collection"] == "СПЗ · План" and data[0]["block_id"]
    assert len(catalogue("ОВ")["sections"]["ОВ"]["symbols"]) == len(d["blocks"])
    assert not catalogue("АР")["sections"]
    assert all(r["block_id"] for g in catalogue()["sections"].values() for r in g["symbols"])


def test_logical_only():
    n = Network(
        kind="tree",
        source="p",
        evidence="КЖ",
        nodes={"p": None, "q": None},
        edges=[dict(cable="01", start="p", end="q")],
    )
    result = check(n)
    assert not result["geometry_checked"] and result["length_mm"] is None
    assert result["status"] == "ok"
    n.nodes["p"] = (1, 2)
    assert check(n)["status"] == "review"
    n.nodes["p"] = None
    n.edges[0].via = [(5, 2)]
    assert check(n)["status"] == "review"
