"""Traceable project inputs, per-volume acceptance, tie-ins and local task exchange."""

import math
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from shapely import Point, Polygon

from . import storage
from .bom import norm


def sources(p, issue):
    rows = []
    cache = {}
    names = Counter(norm(b.citation) for b in p.basis)
    for b in p.basis:
        flags = []
        digest = None
        if names[norm(b.citation)] != 1:
            flags.append("duplicate")
        if not b.confirmed or b.kind == "assumption":
            flags.append("unconfirmed")
        if not b.revision and b.kind not in ("internal", "assumption"):
            flags.append("revision")
        if b.file:
            try:
                suffix = Path(b.file).suffix.lower()
                if suffix not in {
                    ".pdf",
                    ".dwg",
                    ".dxf",
                    ".rvt",
                    ".ifc",
                    ".docx",
                    ".xlsx",
                    ".csv",
                    ".txt",
                    ".json",
                    ".jpg",
                    ".png",
                    ".doc",
                    ".xls",
                    ".jpeg",
                    ".ods",
                    ".odt",
                }:
                    raise ValueError("type")
                path = storage.source(b.file, suffix)
                if path not in cache:
                    cache[path] = storage.sha(path)
                digest = cache[path]
                if digest != b.sha256:
                    flags.append("changed" if b.sha256 else "baseline_missing")
            except (OSError, ValueError, RuntimeError):
                flags.append("unavailable")
        elif b.sha256:
            flags.append("file_missing")
        if b.kind == "standard" and not (
            b.as_of
            and b.status_as_of == "confirmed"
            and b.status_evidence
            and b.applicability
            and (b.snapshot_id or b.url or digest)
        ):
            flags.append("status_or_applicability")
        if b.kind in ("brief", "standard") and not b.clauses:
            flags.append("clause_index")
        if flags and not set(flags) <= {"unconfirmed"}:
            issue(
                "INPUT_CHECK", b.citation, "Проверить исходный документ. " + ", ".join(flags), "review"
            )
        rows.append({**b.model_dump(mode="json"), "actual_sha256": digest, "flags": flags})
    return rows


def metric_value(m, indexes):
    if m.kind == "reported":
        return m.value
    records = indexes[m.kind]
    if any(k not in records for k in m.refs):
        return None
    selected = [records[k] for k in m.refs]
    if m.kind == "purchase_qty":
        if any(s.unit != m.unit or s.quantity is None or s.delivery != "purchase" for s in selected):
            return None
        return float(sum(Decimal(str(s.quantity)) for s in selected))
    if m.kind == "room_area_m2":
        if m.unit != "м²" or any(not r.boundary or r.scope != "in" for r in selected):
            return None
        return math.fsum(Polygon(r.boundary).area for r in selected) / 1e6
    return len(selected) if m.unit == "шт." else None


def requirements(p, inputs, pages, issue):
    index = {r["citation"]: r for r in inputs}
    expected = {
        (b.citation, k, v) for b in p.basis for k, volumes in b.clauses.items() for v in volumes
    }
    key_counts = Counter((r.source, r.clause, r.volume) for r in p.requirements)
    rows = []
    for src, k, v in sorted(expected - set(key_counts)):
        issue("REQUIREMENT_MISSING", f"{src} / {k} / {v}", "Пункт не разобран в томе", "review")
        rows.append(dict(source=src, clause=k, volume=v, status="missing"))
    indexes = {
        "room_area_m2": {r.id: r for r in p.rooms},
        "link_count": {r.id: r for r in p.links},
        "node_count": {r.id: r for r in p.nodes if r.phase != "remove"},
        "purchase_qty": {r.position: r for r in p.spec},
    }
    # Exclude review records to avoid circular and order-dependent signatures.
    base = storage.fingerprint([p.model_dump(mode="json", exclude={"requirements", "sheets"}), inputs])
    sheets = {s.id: [s.model_dump(mode="json"), pages.get(s.id)] for s in p.sheets}
    for r in p.requirements:
        ref = r.source, r.clause, r.volume
        flags = []
        if ref not in expected or index[r.source]["flags"]:
            flags.append("source")
        if key_counts[ref] > 1:
            flags.append("duplicate")
        stamp = storage.fingerprint(
            [
                base,
                r.model_dump(mode="json", exclude={"decision", "reviewed_for"}),
                [sheets.get(k) for k in r.sheets],
            ]
        )
        if r.decision == "open" or not r.evidence:
            flags.append("open")
        elif r.reviewed_for != stamp:
            flags.append("recheck")
        if r.decision != "not_applicable":
            if not r.solution or not r.sheets or any(not pages.get(k) for k in r.sheets):
                flags.append("deliverable")
        elif not r.solution or r.metric:
            flags.append("exclusion")
        val = None
        if m := r.metric:
            val = metric_value(m, indexes)
            if val is None:
                flags.append("measurement")
            elif (m.minimum is not None and val < m.minimum) or (
                m.maximum is not None and val > m.maximum
            ):
                flags.append("outside")
        if flags:
            issue(
                "REQUIREMENT_CHECK",
                r.id,
                f"{r.volume}, {r.source}, п. {r.clause}. " + ", ".join(flags),
                "error" if "outside" in flags or "duplicate" in flags else "review",
            )
        rows.append(
            {
                **r.model_dump(),
                "revision": index.get(r.source, {}).get("revision"),
                "actual": val,
                "signature": stamp,
                "flags": flags,
                "status": "review" if flags else r.decision,
            }
        )
    return rows


def tie_ins(p, inputs, pages, issue):
    nodes = {r.id: r for r in p.nodes if r.phase != "remove"}
    rooms = {r.id: r for r in p.rooms}
    sheets = {r.id: r for r in p.sheets}
    index = {r["citation"]: r for r in inputs if not r["flags"]}
    rows = []
    groups = defaultdict(list)
    for a in p.tie_ins:
        groups[(norm(a.system), norm(a.asset))].append(a)
    for a in p.tie_ins:
        flags = []
        src = index.get(a.network_source, {})
        if src.get("kind") not in ("as_built", "survey", "conditions", "model"):
            flags.append("network")
        if index.get(a.architecture_source, {}).get("kind") not in ("architecture", "model"):
            flags.append("architecture")
        n = nodes.get(a.node)
        point = n.point if n else a.proposed
        if a.node and (
            not n
            or norm(n.system) != norm(a.system)
            or n.room != a.room
            or a.sheet not in n.issue_sheets
        ):
            flags.append("node")
        if (
            n
            and n.phase in ("existing", "reuse", "relocate")
            and (not n.confirmed or not n.evidence or norm(n.asset) != norm(a.asset))
        ):
            flags.append("asset")
        if (
            not pages.get(a.sheet)
            or sheets[a.sheet].kind != "plan"
            or a.room not in sheets[a.sheet].rooms
        ):
            flags.append("plan")
        room = rooms.get(a.room)
        if not room or not room.boundary or not room.evidence or room.scope not in ("in", "interface"):
            flags.append("room")
        elif point and not Polygon(room.boundary).covers(Point(*point[:2])):
            flags.append("outside")
        delta = math.dist(point, a.observed) if point and a.observed else None
        if delta is None or delta > p.tolerance_mm:
            flags.append("position")
        if not a.compatible or not a.evidence:
            flags.append("compatibility")
        remaining = None
        members = groups[norm(a.system), norm(a.asset)]
        if (
            len(
                {
                    (r.unit, r.capacity, r.occupied, r.network_source, bool(r.resource_not_applicable))
                    for r in members
                }
            )
            > 1
        ):
            flags.append("inconsistent_pool")
        elif not a.resource_not_applicable:
            if (
                not a.unit
                or a.capacity is None
                or a.occupied is None
                or any(r.demand is None for r in members)
            ):
                flags.append("resource")
            else:
                remaining = float(
                    Decimal(str(a.capacity))
                    - Decimal(str(a.occupied))
                    - sum(Decimal(str(r.demand)) for r in members)
                )
                if remaining < 0:
                    flags.append("shortage")
        if flags:
            issue(
                "TIE_CHECK",
                a.id,
                "Сверить точку подключения. " + ", ".join(flags),
                "error"
                if "shortage" in flags or "outside" in flags or a.compatible is False
                else "review",
            )
        rows.append(
            {
                **a.model_dump(),
                "point": point,
                "difference_mm": delta,
                "remaining": remaining,
                "flags": flags,
            }
        )
    return rows


def task_signature(a, origin):
    payload = a.model_dump(
        mode="json",
        include={
            "id",
            "revision",
            "sender",
            "recipient",
            "function",
            "required",
            "instruction",
            "source",
            "due",
            "issued_on",
        },
    )
    source = (
        {k: origin[k] for k in ("kind", "citation", "revision", "sha256", "snapshot_id")}
        if origin
        else None
    )
    return storage.fingerprint([payload, source])


def assignments(p, inputs, pages, issue):
    sources = {r["citation"]: r for r in inputs}
    rows = []

    def keys(a):
        return [(norm(a.recipient), norm(a.function), norm(mark)) for mark in a.required]

    counts = Counter(k for a in p.assignments for k in keys(a))
    for a in p.assignments:
        flags = []
        origin = sources.get(a.source)
        stamp = task_signature(a, origin)
        if not origin or origin["flags"]:
            flags.append("source")
        if norm(a.sender) == norm(a.recipient):
            flags.append("recipient")
        if not a.issued_on or not a.received_on or a.issued_on > a.received_on:
            flags.append("receipt")
        if a.response_to != stamp:
            flags.append("revision")
        if any(counts[k] > 1 for k in keys(a)):
            flags.append("duplicate")
        required = set(map(norm, a.required))
        provided = set(map(norm, a.provided or []))
        missing = [v for v in a.required if norm(v) not in provided]
        extra = [v for v in (a.provided or []) if norm(v) not in required]
        if missing or extra or len(provided) != len(a.provided or []):
            flags.append("marks")
        if not a.result_sheets or any(not pages.get(k) for k in a.result_sheets):
            flags.append("result")
        if a.status != "checked" or not a.response or not a.check:
            flags.append("open")
        if flags:
            issue(
                "TASK_CHECK",
                a.id,
                f"{a.sender} → {a.recipient}. " + ", ".join(flags),
                "error" if "duplicate" in flags else "review",
            )
        rows.append(
            {
                **a.model_dump(mode="json"),
                "signature": stamp,
                "missing": missing,
                "extra": extra,
                "flags": flags,
            }
        )
    return rows


def passports(p, inputs, bom, issue):
    rows = []
    wanted = defaultdict(set)
    labels = {}
    for r in p.spec:
        if r.delivery == "purchase" and (r.manufacturer or r.sku):
            k = norm(r.manufacturer), norm(r.sku)
            labels[k] = r.manufacturer, r.sku
            wanted[k].add(r.position)
    for r in bom["parts"]:
        if r["supply"] == "purchase" and (r["manufacturer"] or r["sku"]):
            k = norm(r["manufacturer"]), norm(r["sku"])
            labels[k] = r["manufacturer"], r["sku"]
            wanted[k].add(r["owner"])
    for (vendor, sku), owners in sorted(wanted.items()):
        docs = [
            {
                "document": b["citation"],
                "revision": b["revision"],
                "url": b["url"],
                "locator": b["locator"],
            }
            for b in inputs
            if b["kind"] == "manufacturer"
            and not b["flags"]
            and b["locator"]
            and (b["actual_sha256"] or b["url"])
            and (vendor, sku) in [(norm(v), norm(s)) for v, s in b["products"]]
        ]
        rows.append(
            dict(
                manufacturer=labels[vendor, sku][0],
                sku=labels[vendor, sku][1],
                owners=sorted(owners),
                documents=docs,
                status="recorded" if docs else "missing",
            )
        )
        if not docs and any(b.kind == "manufacturer" for b in p.basis):
            issue(
                "PASSPORT_MISSING",
                vendor + " / " + sku,
                "Сверить исполнение и страницы документа изготовителя",
                "review",
            )
    return rows


def trace(p, checked, bom, issue):
    files = sources(p, issue)
    pages = {s["id"]: s.get("pdf_sha256") for s in checked}
    return dict(
        sources=files,
        requirements=requirements(p, files, pages, issue),
        tie_ins=tie_ins(p, files, pages, issue),
        assignments=assignments(p, files, pages, issue),
        passports=passports(p, files, bom, issue),
    )


def incoming(p, packet):
    from .model import Assignment

    if not isinstance(packet, list) or not packet:
        raise ValueError("Ожидается непустой список заданий")
    inputs = {r["citation"]: r for r in sources(p, lambda *args: None)}
    local = {r.id: r for r in p.assignments}
    accepted = {}
    for raw in packet:
        if not isinstance(raw, dict):
            raise ValueError("Проверьте поля задания")
        record = Assignment.model_validate(
            {k: v for k, v in raw.items() if k not in ("signature", "flags", "missing", "extra")}
        )
        origin = inputs.get(record.source)
        if not origin or origin["flags"] or record.id in accepted:
            raise ValueError(f"{record.id}. Повтор либо отсутствует подтверждённое основание")
        stamp = task_signature(record, origin)
        if raw.get("signature") != stamp:
            raise ValueError(f"{record.id}. Задание или исходный документ изменились")
        previous = local.get(record.id)
        if not record.issued_on:
            raise ValueError("Задание не выдано")
        if not previous:
            if (
                record.status != "issued"
                or record.received_on
                or record.provided is not None
                or record.response_to
                or record.result_sheets
                or record.response
                or record.check
            ):
                raise ValueError("Для первого получения нужна исходная выдача")
        else:
            if stamp != task_signature(previous, origin) or record.response_to != stamp:
                raise ValueError(f"{record.id}. Ответ относится к другой редакции")
            if (
                previous.status in ("draft", "checked")
                or record.status not in ("received", "returned", "fulfilled")
                or record.check
            ):
                raise ValueError("Недопустимый статус ответа. Проверку выполняет получатель ответа.")
            if (
                not record.received_on
                or record.received_on < record.issued_on
                or (previous.received_on and record.received_on < previous.received_on)
            ):
                raise ValueError("Проверьте дату получения задания")
            if previous.status in ("fulfilled", "returned") and record.status == "received":
                raise ValueError("Регистрация получения не должна заменять результат")
        accepted[record.id] = record.model_dump(mode="json")
    return list(accepted.values())
