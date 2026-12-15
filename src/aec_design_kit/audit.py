"""Deterministic checks with explicit coverage. These are engineering review findings, never certification."""

import math
from collections import Counter, defaultdict, deque
from itertools import combinations, pairwise

from shapely import LineString, Point, Polygon, STRtree, box

from . import cad
from .bom import bom, norm, p_lengths
from .cables import Demand, assess
from .documents import pages
from .trace import trace


def overlap(a, b):
    return a and b and all(min(a[i + 3], b[i + 3]) > max(a[i], b[i]) for i in range(3))


def run(p):
    issues = []

    def issue(code, element, text, severity="error"):
        issues.append({"code": code, "element": element, "message": text, "severity": severity})

    inputs = {}

    def snapshot(key):
        if key not in inputs:
            try:
                inputs[key] = cad.drawing(key, True)
            except (OSError, ValueError) as exc:
                issue("DWG_CHANGED", key, str(exc))
                inputs[key] = None
        return inputs[key]

    if not p.basis:
        issue("BASIS", p.title, "Не указаны основания проекта", "review")
    for b in p.basis:
        if not b.confirmed or b.kind == "assumption":
            issue("BASIS", b.citation, "Требуется подтверждение исходных данных", "review")
    rooms = {r.id: r for r in p.rooms}
    ids = Counter((norm(r.building), norm(r.level), norm(r.number)) for r in p.rooms)
    for r in p.rooms:
        if ids[norm(r.building), norm(r.level), norm(r.number)] > 1:
            issue("ROOM_CONFLICT", r.id, "Один номер у нескольких помещений на одном этаже")
    nodes = {n.id: n for n in p.nodes if n.phase != "remove"}
    sheets = {s.id for s in p.sheets}
    plan_ids = {s.id for s in p.sheets if s.kind == "plan"}
    for n in nodes.values():
        if (
            n.phase in ("existing", "reuse", "relocate")
            and n.kind != "junction"
            and not plan_ids.intersection(n.issue_sheets)
        ):
            issue("EXISTING_PLAN", n.id, "Для существующего оборудования не указан план", "review")
        if n.kind == "source" and not (n.confirmed and n.evidence):
            issue("SOURCE_UNVERIFIED", n.id, "Место или назначение источника не подтверждено", "review")
        if n.required_room and n.required_room != n.room:
            issue(
                "ROOM_MISMATCH",
                n.id,
                f"По основанию {n.required_room}, на плане {n.room or 'не задано'}",
            )
        if n.room or n.kind != "junction":
            r = rooms.get(n.room)
            if not r:
                issue("ROOM_UNKNOWN", n.id, "Нет помещения в реестре", "review")
            else:
                if r.scope == "out" and n.phase != "existing":
                    issue("OUT_OF_SCOPE", n.id, "Оборудование вне объёма работ")
                elif r.scope in ("interface", "unknown") or not r.evidence:
                    issue("ROOM_SCOPE", n.id, "Сверить границу работ в " + r.id, "review")
                if not r.boundary:
                    issue("ROOM_SHAPE", n.id, "Нет контура помещения для проверки размещения", "review")
                else:
                    outline = Polygon(r.boundary)
                    occupied = Point(*n.point[:2]) if not n.bbox else box(*n.bbox[:2], *n.bbox[3:5])
                    if not outline.covers(occupied):
                        issue("ROOM_OUTSIDE", n.id, "Положение не соответствует границе " + r.id)
        if n.drawing_id or n.handle:
            dw = snapshot(n.drawing_id)
            if dw:
                ref = next(
                    (
                        x
                        for drawing_layout in dw["data"]["layouts"]
                        for x in drawing_layout["references"]
                        if x["handle"].upper() == n.handle.upper()
                    ),
                    None,
                )
                if not ref:
                    issue("DWG_REF", n.id, "Нет указанного вхождения в DWG")
                else:
                    if ref["attributes"].get(n.attribute_tag) != n.id:
                        issue("DWG_MARK", n.id, "Марка блока расходится с моделью")
                    if dw["data"]["units"] != "Millimeters":
                        issue("DWG_UNITS", n.id, "Проверить единицы и регистрацию DWG", "review")
                    elif math.dist(n.point[:2], ref["position"][:2]) > p.tolerance_mm:
                        issue("DWG_POINT", n.id, "Плановые координаты марки расходятся с моделью")
        for s in set(n.issue_sheets) - sheets:
            issue("SHEET_MISSING", n.id, "Нет листа " + s)
    for a, b in combinations([n for n in nodes.values() if n.bbox or n.clearance], 2):
        if overlap(a.bbox, b.bbox):
            issue("EQUIPMENT_CLASH", a.id + " / " + b.id, "Пересечение габаритов")
        elif overlap(a.clearance, b.bbox) or overlap(a.bbox, b.clearance):
            issue("ACCESS_CLASH", a.id + " / " + b.id, "Зона обслуживания занята")
    lengths = p_lengths(p)
    adj = defaultdict(set)
    edges = {}
    segments = []
    intervals = []
    for e in p.edges:
        if e.phase == "remove":
            continue
        if e.id not in lengths:
            issue("EDGE_END", e.id, "Конец отсутствует или демонтирован")
            continue
        a, b = nodes[e.start], nodes[e.end]
        if a.system != e.system or b.system != e.system:
            issue("SYSTEM_MISMATCH", e.id, "Соединены разные сети")
            continue
        if (
            e.measured_ends
            and max(math.dist(x, y) for x, y in zip(e.measured_ends, (a.point, b.point)))
            > p.tolerance_mm
        ):
            issue("GEOMETRY_GAP", e.id, "Измеренный конец не совпадает с узлом")
            continue
        if lengths[e.id] <= 0 or a.id == b.id:
            issue("ZERO_EDGE", e.id, "Нулевая длина или петля")
            continue
        edges[e.id] = e
        adj[a.id].add(b.id)
        adj[b.id].add(a.id)
        if e.kind != "tray":
            continue
        if not e.width_mm or not e.height_mm:
            issue("TRAY_SIZE", e.id, "Отсутствуют габариты лотка", "review")
            continue
        if e.headroom_mm is not None:
            if e.height_mm + (e.hardware_mm or 0) > e.headroom_mm:
                issue("HEADROOM", e.id, "Лоток с крепежом не проходит по высоте")
            if e.hardware_mm is None:
                issue("FIXING", e.id, "Не задан выступ крепежа", "review")
        if not e.basis or e.usable_mm2 is None or e.max_fill_pct is None:
            issue("FILL_BASIS", e.id, "Нужны полезное сечение, предел и основание", "review")
        pts = [a.point, *e.via, b.point]
        for x, y in pairwise(pts):
            if x[2] != y[2]:
                issue(
                    "VERTICAL_REVIEW",
                    e.id,
                    "Вертикальный или наклонный фрагмент вне проверки пересечений",
                    "review",
                )
                continue
            if x[:2] == y[:2]:
                continue
            shape = LineString([x[:2], y[:2]]).buffer(e.width_mm / 2, cap_style=2)
            segments.append(shape)
            intervals.append((e, x[2], x[2] + e.height_mm))
    tree = STRtree(segments)
    barriers = [Polygon(o.boundary) for o in p.obstacles]
    barrier_tree = STRtree(barriers)
    reported = set()
    for n in nodes.values():
        for bounds, code in [(n.bbox, "EQUIPMENT_OBSTACLE"), (n.clearance, "ACCESS_OBSTACLE")]:
            if not bounds:
                continue
            footprint = box(*bounds[:2], *bounds[3:5])
            for idx in barrier_tree.query(footprint, predicate="intersects"):
                o = p.obstacles[idx]
                if (
                    max(bounds[2], o.bottom_mm) < min(bounds[5], o.top_mm)
                    and footprint.intersection(barriers[idx]).area > 1e-4
                ):
                    issue(
                        code,
                        n.id + " / " + o.id,
                        "Пересечение габарита или зоны обслуживания с архитектурой или смежной сетью",
                    )
    for e in edges.values():
        if e.kind == "tray" or not barriers:
            continue
        if not e.width_mm or not e.height_mm:
            issue(
                "ROUTE_ENVELOPE",
                e.id,
                "Для проверки задана только ось участка, без полного габарита",
                "review",
            )
        for a, b in pairwise([nodes[e.start].point, *e.via, nodes[e.end].point]):
            vertical = a[:2] == b[:2]
            curve = Point(*a[:2]) if vertical else LineString([a[:2], b[:2]])
            footprint = (
                curve.buffer(e.width_mm / 2, cap_style=1 if vertical else 2) if e.width_mm else curve
            )
            for idx in barrier_tree.query(footprint, predicate="intersects"):
                o = p.obstacles[idx]
                if min(a[2], b[2]) >= o.top_mm or max(a[2], b[2]) + (e.height_mm or 0) < o.bottom_mm:
                    continue
                if ("path", e.id, o.id) not in reported:
                    reported.add(("path", e.id, o.id))
                    issue(
                        "ROUTE_OBSTACLE",
                        e.id + " / " + o.id,
                        "Проверить пересечение с препятствием и высоты по разрезу",
                        "review",
                    )
    for i, area in enumerate(segments):
        e, z, h = intervals[i]
        for idx in barrier_tree.query(area, predicate="intersects"):
            o = p.obstacles[idx]
            if max(z, o.bottom_mm) >= min(h, o.top_mm) or ("tray", e.id, o.id) in reported:
                continue
            if area.intersection(barriers[idx]).area > 1e-4:
                issue(
                    "TRAY_OBSTACLE",
                    e.id + " / " + o.id,
                    "Пересечение лотка с препятствием на этой отметке. Проверить обход или согласованный проём.",
                )
                reported.add(("tray", e.id, o.id))
        for j in tree.query(area, predicate="intersects"):
            if j <= i:
                continue
            f, z2, h2 = intervals[j]
            pair = tuple(sorted([e.id, f.id]))
            if e.id == f.id or pair in reported or max(z, z2) >= min(h, h2):
                continue
            common = {e.start, e.end} & {f.start, f.end}
            intersection = area.intersection(segments[j])
            for key in common:
                intersection = intersection.difference(
                    Point(*nodes[key].point[:2]).buffer(max(e.width_mm, f.width_mm))
                )
            if intersection.area > 1e-4:
                reported.add(pair)
                issue(
                    "TRAY_CLASH",
                    " / ".join(pair),
                    "Пересечение габаритов на одной высоте вне общего узла",
                )
    reach = {}
    for source in [n for n in nodes.values() if n.kind == "source"]:
        discovered = {source.id}
        todo = deque(discovered)
        while todo:
            for nxt in sorted(adj[todo.popleft()]):
                if nxt not in discovered:
                    discovered.add(nxt)
                    todo.append(nxt)
        reach[source.id] = discovered
    for n in nodes.values():
        if n.kind in ("terminal", "junction") and not any(n.id in r for r in reach.values()):
            issue("NO_SOURCE", n.id, "Путь к источнику отсутствует")
    srcs = {}
    for k, e in edges.items():
        srcs[k] = [s for s, g in reach.items() if e.start in g]
        if not srcs[k]:
            issue("ORPHAN_ROUTE", k, "Участок изолирован от всех источников своей сети")
    seen_ports = set()
    count = Counter()
    fill = defaultdict(list)
    journal = []
    demands = []
    for cable in p.links:
        src = nodes.get(cable.source)
        target = nodes.get(cable.target)
        if not src or src.kind != "source" or not target or target.id == src.id:
            issue("LINK_ENDPOINT", cable.id, "Не найдены источник и приёмник")
            continue
        count[src.id] += 1
        if cable.source_port:
            mark = (src.id, norm(cable.source_port))
            if mark in seen_ports:
                issue("PORT_TWICE", cable.id, "Повтор порта " + str(mark))
            seen_ports.add(mark)
        current = src.id
        visited = {current}
        for k in cable.via_edges:
            e = edges.get(k)
            if not e or current not in (e.start, e.end):
                break
            current = e.start if e.end == current else e.end
            if current in visited:
                break
            visited.add(current)
        else:
            if current == target.id:
                route = math.fsum(lengths[k] for k in cable.via_edges) / 1000
                total = route + cable.allowance_m
                for k in cable.via_edges:
                    fill[k].append(cable)
                if cable.max_length_m is not None:
                    if not cable.evidence:
                        issue("LENGTH_BASIS", cable.id, "Нет основания предельной длины", "review")
                    if total > cable.max_length_m:
                        issue("LENGTH_LIMIT", cable.id, "Превышена заданная длина")
                planned_cut = max(1, math.ceil(round(total * (1 + cable.cut_extra_pct / 100), 8)))
                demands.append(
                    Demand(
                        id=cable.id,
                        target=(
                            f"{cable.target}/{cable.target_port}"
                            if cable.target_port
                            else "link:" + cable.id
                        ),
                        required_m=min(planned_cut, round(total, 8) or max(total, 1e-8)),
                        cut_m=planned_cut,
                        requirement=cable.cable,
                        reuse=cable.reuse,
                    )
                )
                journal.append(
                    {
                        "id": cable.id,
                        "source": src.id,
                        "target": target.id,
                        "route_m": round(route, 4),
                        "length_m": round(total, 4),
                        "cut_m": planned_cut,
                        "source_port": cable.source_port,
                        "target_port": cable.target_port,
                        "source_confirmed": bool(src.confirmed and src.evidence),
                        "route": cable.via_edges,
                        "cable": cable.cable,
                    }
                )
                continue
        issue("BROKEN_LINK", cable.id, "Цепочка от источника до приёмника разорвана или закольцована")
    index = {r.id: r for r in p.links}
    for entry, result in zip(journal, assess(demands), strict=True):
        link = index[entry["id"]]
        if (
            link.reuse
            and link.reuse.decision != "rejected"
            and (not entry["source_confirmed"] or not link.target_port or not link.source_port)
        ):
            result["state"] = "blocked"
            result["reasons"].append(
                "SOURCE_UNVERIFIED" if not entry["source_confirmed"] else "PORT_UNKNOWN"
            )
            result["confirmed_cut_m"] = result["scenario_cut_m"] = entry["cut_m"]
        entry.update({k: v for k, v in result.items() if k not in ("id", "target")})
        entry["cut_m"] = entry["confirmed_cut_m"]
        if result["reasons"]:
            issue(
                "REUSE_CHECK",
                link.id,
                "Сверить линию и гнездо. " + ", ".join(result["reasons"]),
                "review" if result["state"] == "candidate" else "error",
            )
        if link.stock and entry["cut_m"] > link.stock.reel_m:
            issue("CABLE_STOCK", link.id, "Рез длиннее одной заготовки. Пересмотреть длину поставки.")
    for n in nodes.values():
        if n.connection_limit and count[n.id] > n.connection_limit:
            issue("PORT_CAPACITY", n.id, "Превышено число присоединений")
        if n.kind == "terminal" and not any(link["target"] == n.id for link in journal):
            issue("NO_LINK", n.id, "Оконечная точка отсутствует в журнале", "review")
    routes = []
    for k, e in edges.items():
        arr = fill[k]
        pct = None
        if e.kind == "tray":
            retained = e.retained_mm2
            if e.phase in ("existing", "reuse", "relocate") and retained is None:
                issue(
                    "FILL_RETAINED",
                    k,
                    "Неизвестно сечение остальных сохраняемых кабелей. Не принимать его равным нулю.",
                    "review",
                )
            elif (not arr and not retained) or any(c.diameter_mm is None for c in arr):
                issue(
                    "FILL_UNKNOWN", k, "Нет полного состава проходящих кабелей или диаметров", "review"
                )
            elif e.usable_mm2:
                if retained is not None and not e.retained_evidence:
                    issue("FILL_RETAINED", k, "Нет основания остаточного заполнения.", "review")
                pct = (
                    100
                    * ((retained or 0) + sum(math.pi * c.diameter_mm**2 / 4 for c in arr))
                    / e.usable_mm2
                )
                if e.max_fill_pct is not None and pct > e.max_fill_pct:
                    issue(
                        "OVERFILL",
                        k,
                        f"Заполнение {pct:.2f} % превышает заданный предел {e.max_fill_pct:g} %",
                    )
        routes.append(
            {
                "id": k,
                "source_candidates": srcs[k],
                "length_m": round(lengths[k] / 1000, 4),
                "links": len(arr),
                "phase": e.phase,
                "retained_mm2": e.retained_mm2,
                "fill_pct": None if pct is None else round(pct, 3),
            }
        )
    if not p.network_not_applicable and (not nodes or not edges or not p.links):
        issue("MODEL_PARTIAL", p.title, "Не все разделы сети представлены", "review")
    if not p.purchase_not_applicable and (not p.spec or not p.compare_purchase):
        issue("SPEC_PARTIAL", p.title, "Полная сверка состава и СО не включена", "review")
    if not p.sheets:
        issue("NO_SHEETS", p.title, "Листы не переданы", "review")
    supplies = bom(p, issue, journal)
    checked = pages(p, issue, snapshot)
    registers = trace(p, checked, supplies, issue)
    counts = Counter(r["severity"] for r in issues)
    return {
        "status": "errors" if counts["error"] else "review" if issues else "checks_passed",
        "scope": "Только переданные данные и реализованные проверки. Не подтверждает соответствие нормам или допуск к монтажу.",
        "counts": dict(counts),
        "findings": issues,
        "routes": routes,
        "journal": journal,
        "bom": supplies,
        "sheets": checked,
        **registers,
        "coverage": {
            **{k: len(v) for k, v in registers.items()},
            "network_not_applicable": p.network_not_applicable,
            "purchase_not_applicable": p.purchase_not_applicable,
            "nodes": len(nodes),
            "edges": len(edges),
            "links": len(journal),
            "spec": len(p.spec),
            "sheets": len(checked),
        },
    }
