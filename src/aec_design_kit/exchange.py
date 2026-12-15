"""Locally generated handoff. No external writes or approval claims."""

import csv

from .audit import run
from .model import Project
from .storage import canonical, export_dir


def graph(p: Project):
    # Room IDs are deliberately distinct from equipment IDs.
    rooms = [
        {
            "id": "room:" + r.id,
            "name": r.name,
            "kind": "room",
            "building": r.building,
            "level": r.level,
            "room_number": r.number,
            "sources": [],
        }
        for r in p.rooms
    ]
    entities = rooms[:]
    connections = []
    evidence = {}
    for r in p.rooms:
        evidence["room:" + r.id] = r.evidence
    ids = {n.id: n for n in p.nodes if n.phase != "remove"}
    for n in ids.values():
        key = "node:" + n.id
        confirmed = n.kind == "source" and bool(n.confirmed and n.evidence)
        ports = []
        for link in p.links:
            if link.source == n.id or link.target == n.id:
                outgoing = link.source == n.id
                ports.append(
                    {
                        "id": link.id,
                        "kind": n.system,
                        "direction": "out" if outgoing else "in",
                        "required": not outgoing,
                        "is_source": confirmed and outgoing,
                    }
                )
        evidence[key] = n.evidence
        entities.append(
            dict(
                id=key,
                kind="source" if confirmed else "equipment",
                name=n.id,
                ports=ports,
                sources=[],
                **({"room_id": "room:" + n.room} if n.room else {}),
            )
        )
    for link in p.links:
        connections.append(
            {
                "id": link.id,
                "from": {"entity_id": "node:" + link.source, "port_id": link.id},
                "to": {"entity_id": "node:" + link.target, "port_id": link.id},
            }
        )
    return {
        "status": "draft",
        "instruction": "Проверить идентификаторы помещений и портов, заменить пустые sources ссылками на источники проекта по project_graph_schema. Автоматической записи нет.",
        "entities": entities,
        "connections": connections,
        "local_evidence": evidence,
    }


def write_csv(path, rows):
    def safe(x):
        if isinstance(x, (list, dict)):
            x = canonical(x)
        if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + x
        return x

    fields = list(dict.fromkeys(k for r in rows for k in r))
    if not fields:
        return
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, delimiter=";")
        w.writeheader()
        for row in rows:
            w.writerow({k: safe(v) for k, v in row.items()})


def export(record):
    p = Project.model_validate(record["data"])
    report = run(p)
    d = export_dir()
    for name, value in [("project", record), ("audit", report), ("uvyazka-draft", graph(p))]:
        (d / (name + ".json")).write_text(canonical(value), encoding="utf-8")
    for key in (
        "findings",
        "journal",
        "routes",
        "sheets",
        "requirements",
        "tie_ins",
        "assignments",
        "sources",
        "passports",
    ):
        write_csv(d / (key + ".csv"), report[key])
    (d / "assignments.json").write_text(canonical(report["assignments"]), encoding="utf-8")
    for key in ("parts", "totals", "references"):
        write_csv(d / (key + ".csv"), report["bom"][key])
    write_csv(
        d / "existing.csv",
        [{"sheet": s["id"], **mark} for s in report["sheets"] for mark in s.get("existing", [])],
    )
    return {
        "directory": str(d),
        "files": sorted(q.name for q in d.iterdir()),
        "revision": record["revision"],
        "status": report["status"],
        "counts": report["counts"],
    }


def diff(a, b):
    # Compare older records with defaults for newly introduced optional fields.
    a, b = (
        {**item, "data": Project.model_validate(item["data"]).model_dump(mode="json")}
        for item in (a, b)
    )

    def changed(key):
        left = {r.get("id", r.get("position")): r for r in a["data"][key]}
        right = {r.get("id", r.get("position")): r for r in b["data"][key]}
        return sorted(i for i in set(left) | set(right) if left.get(i) != right.get(i))

    out = {
        k: changed(k)
        for k in (
            "rooms",
            "nodes",
            "edges",
            "links",
            "spec",
            "sheets",
            "obstacles",
            "requirements",
            "tie_ins",
            "assignments",
        )
    }
    room = set(out["rooms"])
    node = set(out["nodes"])
    edge = set(out["edges"])
    for item in (a, b):
        for n in item["data"]["nodes"]:
            if n["room"] in room or n["required_room"] in room:
                node.add(n["id"])
    for item in (a, b):
        for e in item["data"]["edges"]:
            if e["start"] in node or e["end"] in node:
                edge.add(e["id"])
    cables = set(out["links"])
    sheets = set(out["sheets"])
    for item in (a, b):
        for link in item["data"]["links"]:
            if edge.intersection(link["via_edges"]) or {link["source"], link["target"]} & node:
                cables.add(link["id"])
        for n in item["data"]["nodes"]:
            if n["id"] in node:
                sheets.update(n["issue_sheets"])
        for sh in item["data"]["sheets"]:
            if room.intersection(sh["rooms"]) or (
                edge and sh["kind"] in ("plan", "schedule", "diagram")
            ):
                sheets.add(sh["id"])
    if cables:
        for item in (a, b):
            sheets.update(
                s["id"] for s in item["data"]["sheets"] if s["kind"] in ("plan", "diagram", "schedule")
            )
    full = any(out[k] for k in ("obstacles", "requirements", "tie_ins", "assignments")) or any(
        a["data"][k] != b["data"][k]
        for k in (
            "basis",
            "coordinate_basis",
            "tolerance_mm",
            "compare_purchase",
            "network_not_applicable",
            "purchase_not_applicable",
            "architecture_not_applicable",
            "tie_ins_not_applicable",
        )
    )
    if full:
        for item in (a, b):
            for dest, k in [(node, "nodes"), (edge, "edges"), (cables, "links"), (sheets, "sheets")]:
                dest.update(i["id"] for i in item["data"][k])
    return {
        "before": a["revision"],
        "after": b["revision"],
        "changed": out,
        "full_review": full,
        "review_nodes": sorted(node),
        "review_edges": sorted(edge),
        "review_links": sorted(cables),
        "review_sheets": sorted(sheets),
        "review_bom": bool(full or edge or node or cables or out["spec"]),
    }
