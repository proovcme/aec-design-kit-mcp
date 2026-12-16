from aec_design_kit.server import kit_design_process, kit_review_sheet
from aec_design_kit.sheet_review import SheetCheck


def codes(**kw):
    return {f["code"] for f in kit_review_sheet(SheetCheck(sheet="A", **kw))["findings"]}


def test_presentation():
    line = dict(start=(50, 14), end=(0, 14))
    h = [dict(text="План", bbox=[2, 8, 19, 12])]
    assert codes(headings=h, strokes=[line]) == {"HEADING_RULE"}
    assert not codes(headings=h, strokes=[dict(line, role="table"), dict(line, role="leader")])
    assert codes(notes=["На данном листе показан план.", "на данном листе  показан план"]) == {
        "REPEAT",
        "WORDING",
    }
    assert codes() == {"NO_INPUT"}


def test_symbol():
    s = dict(function="Кнопка", used="B")
    assert codes(symbols=[s]) == {"LEGEND", "SYMBOL_BASIS"}
    assert codes(symbols=[dict(s, legend="B", reference="табл. 1", expected="A")]) == {
        "SYMBOL_MISMATCH"
    }


def test_wiring():
    assert codes(connection_sheet=True) == {"NO_WIRING"}
    pin = dict(tag="P", model="A", pin="1", manual="РЭ изд. 2", locator="рис. 3", allowed=["1", "2"])
    w = dict(
        id="K",
        source=pin,
        target=dict(pin, tag="Q"),
        signal="data",
        core="1",
        rationale="выбран порт передачи",
        basis="задание 3",
        check="марки совпали",
    )
    assert not codes(wires=[w])
    assert codes(wires=[w, w]) == {"CORE_REPEAT"}
    assert codes(
        wires=[
            dict(
                w,
                source=dict(pin, pin="3"),
                target=dict(tag="Q", reserved=True),
                check=None,
                unresolved=["нет схемы"],
            )
        ]
    ) == {"RESERVED", "PIN_MISMATCH", "PIN_EVIDENCE", "DECISION", "OPEN"}
    assert "АК" in kit_design_process("АК", "details")["profiles"]


def test_wiring_vs_cable_and_permitted_conductors():
    endpoint = dict(tag="A", model="M", pin="P", manual="D", locator="1", allowed=["P"])
    wire = dict(
        id="L",
        source=endpoint,
        target=dict(endpoint, tag="B"),
        core="3",
        signal="COM",
        basis="D",
        rationale="common",
        check="pins",
        permitted_cores=["3"],
    )
    journal = {"L": ["1", "2", "shield"]}
    assert codes(wires=[wire], cable_cores=journal) == {"MISSING_CORE"}
    assert codes(wires=[dict(wire, core="shield")], cable_cores=journal) == {"CORE_ROLE"}
    assert codes(wires=[wire], cable_cores={"B": ["3"]}) == {"CABLE_ABSENT"}
    assert not codes(wires=[wire], cable_cores={"L": ["1", "2", "3", "4"]})


def test_drawn_connections_against_manual():
    a = dict(
        tag="P1",
        model="M",
        pin="XT2:1",
        manual="РЭ изд. 2",
        locator="рис. 3",
        allowed=["XT2:1", "XT2:2"],
    )
    b = dict(a, tag="P2", pin="A", allowed=["A", "B"])
    w = dict(
        id="L",
        core="1",
        source=a,
        target=b,
        signal="A",
        basis="Задание",
        rationale="Интерфейс",
        check="Лист 2",
    )
    assert codes(connection_sheet=True, wires=[w]) == {"NO_PIN_LABEL", "NO_TERMINAL"}
    a.update(manual_label="D+", drawn=dict(pin="XT2:1", label="D+", connected=True, destination="P2"))
    b.update(manual_label="A", drawn=dict(pin="A", label="A", connected=True, destination="P1"))
    assert not codes(connection_sheet=True, wires=[w])
    a["drawn"].update(pin="XT2:2", label="D-", connected=False, destination="P3")
    assert codes(connection_sheet=True, wires=[w]) == {
        "DRAWN_PIN",
        "DRAWN_LABEL",
        "WIRE_GAP",
        "DESTINATION",
    }


def test_independent_drawing_fields():
    graph = dict(text="Структурная схема", kind="structure", bbox=(0, 0, 90, 40))
    assert codes(diagrams=[graph]) == {"NO_STRUCTURE"}
    graph["links"] = [dict(source="A", target="B", function="CAN")]
    assert not codes(diagrams=[graph])
    conn = dict(text="Схема подключения", kind="connection", bbox=(0, 40, 90, 90))
    assert codes(diagrams=[graph, conn]) == {"NO_WIRING"}
    assert codes(diagrams=[dict(graph, text=conn["text"])]) == {"DIAGRAM_TITLE"}
    assert codes(diagrams=[graph, dict(conn, bbox=(0, 35, 40, 80))]) == {"DIAGRAM_OVERLAP", "NO_WIRING"}
    panel = dict(text="Схема принципиальная", kind="schematic", bbox=(91, 0, 170, 90))
    assert codes(diagrams=[graph, panel]) == {"NO_CIRCUITS"}
    panel["circuit_refs"] = ["DC1"]
    pin = dict(model="M", pin="P", manual="РЭ", locator="рис. 3", allowed=["P"], manual_label="+")
    wire = dict(
        id="1",
        signal="DC",
        basis="ТУ",
        rationale="Питание",
        check="РЭ",
        core="1",
        source=dict(pin, tag="A"),
        target=dict(pin, tag="B"),
    )
    assert codes(diagrams=[dict(graph, wires=[wire]), conn]) == {"TERMINALS_IN_STRUCTURE", "NO_WIRING"}
    conn["wires"] = [wire]
    assert codes(diagrams=[graph, conn, panel]) == {"NO_TERMINAL"}
    for side, dest in [("source", "B"), ("target", "A")]:
        wire[side].update(drawn=dict(pin="P", label="+", connected=True, destination=dest))
    assert not codes(diagrams=[graph, conn, panel], connection_sheet=True)
