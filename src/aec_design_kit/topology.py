"""Discipline-based design templates. Connectivity comes only from named nodes."""

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    StrictBool,
    StringConstraints,
    model_validator,
)
from shapely import LineString, Point, STRtree

from . import cad
from .process import Discipline
from .storage import REPO, fingerprint, home, listing, source

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
XY = tuple[FiniteFloat, FiniteFloat]
Kind = Literal["path", "ring", "star", "tree"]
CATALOG = json.loads(Path(__file__).with_name("topologies.json").read_text("utf8"))


def catalogue(discipline: str = "", query: str = "") -> dict:
    """Group packaged symbols, local collections and saved networks by discipline."""
    out = {}
    local = defaultdict(list)
    for f in sorted((home() / "library").glob("*.json")):
        pack = json.loads(source(f, ".json").read_text("utf-8-sig"))
        section = pack["label"].partition(" · ")[0].strip().upper()
        for key in dict.fromkeys([section, *pack.get("disciplines", [])]):
            if key in get_args(Discipline):
                local[key].append(f)
    keys = list(dict.fromkeys([*CATALOG, *get_args(Discipline)]))
    tokens = query.casefold().replace("ё", "е").split()

    def match(v):
        text = json.dumps(v, ensure_ascii=False).casefold().replace("ё", "е")
        return all(x in text for x in tokens)

    for section in keys:
        if discipline and section != discipline.strip().upper():
            continue
        group = CATALOG.get(section, {})
        symbols = []
        lib_names = ([group["library"]] if group.get("library") else []) + group.get("related", [])
        paths = [REPO / "library" / (name + ".json") for name in lib_names]
        seen = set()
        for lib in paths + local[section]:
            pack = json.loads(lib.read_text("utf-8-sig"))
            prefix = fingerprint(["library", pack["sha256"], pack["label"]])[:20] + "-"
            records = cad.search("", pack["label"], 500)["items"]
            ids = {r["name"]: r["id"] for r in records if r["id"].startswith(prefix)}
            for name in pack["blocks"]:
                if (pack["sha256"], name) in seen:
                    continue
                seen.add((pack["sha256"], name))
                item = dict(
                    name=name,
                    aliases=cad.ALIASES.get(name, []),
                    block_id=ids.get(name),
                    drawing=lib.with_suffix(".dwg").name,
                    collection=pack["label"],
                    basis=group.get("basis", {}).get(
                        name, "Проектное обозначение. Привести расшифровку на листе."
                    ),
                )
                if match(item):
                    symbols.append(item)
        options = [x for x in group.get("profiles", []) if match(x)]
        saved = [x for x in listing("network:" + section) if match(x["name"])]
        if symbols or options or saved:
            out[section] = dict(symbols=symbols, profiles=options, saved=saved)
    return dict(sections=out, disciplines=keys)


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cable: Name | None = None
    start: Name
    end: Name
    via: list[XY] = Field(default_factory=list, max_length=500)


class Network(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    source: Name
    nodes: dict[Name, XY | None] = Field(min_length=2, max_length=2000)
    edges: list[Segment] = Field(min_length=1, max_length=2200)
    order: list[Name] = Field(default_factory=list, max_length=2000)
    profile: Name | None = None
    evidence: Name | None = None


def check(net: Network) -> dict:
    """Single circuit in one projection. Distinct level crossings require independent review."""
    issues = []

    def add(code, **kw):
        if len(issues) < 250:
            issues.append(dict(code=code, **kw))

    if net.profile:
        profile = next(
            (x for group in CATALOG.values() for x in group["profiles"] if x["id"] == net.profile), None
        )
        if not profile or net.kind != profile["kind"]:
            add("PROFILE_MISMATCH", profile=net.profile)
    if not net.evidence:
        add("NO_BASIS")
    coords = net.nodes
    if net.source not in coords:
        add("NO_SOURCE")
    geometry = all(p is not None for p in coords.values())
    if not geometry and (any(p is not None for p in coords.values()) or any(e.via for e in net.edges)):
        add("PARTIAL_GEOMETRY")
    if geometry and len(set(coords.values())) != len(coords):
        add("COINCIDENT_NODES")
    graph = defaultdict(set)
    lines = []
    ends = []
    seen = set()
    ids = []
    for i, e in enumerate(net.edges):
        u, v = e.start, e.end
        if u not in coords or v not in coords:
            add("UNKNOWN_NODE", edge=i)
            continue
        pair = frozenset((u, v))
        if u == v:
            add("SELF_LOOP", edge=i)
        if pair in seen:
            add("DUPLICATE_EDGE", edge=i)
        seen.add(pair)
        graph[u].add(v)
        graph[v].add(u)
        if not geometry:
            continue
        points = [coords[u], *e.via, coords[v]]
        line = LineString(points)
        if not line.is_simple or any(a == b for a, b in zip(points, points[1:])):
            add("BACKTRACK_OR_CROSSING", edge=i)
        lines.append(line)
        ends.append(pair)
        ids.append(i)
    reached = set()
    stack = [net.source] if net.source in coords else []
    while stack:
        u = stack.pop()
        if u not in reached:
            reached.add(u)
            stack.extend(graph[u] - reached)
    if len(reached) != len(coords):
        add("DISCONNECTED", nodes=sorted(set(coords) - reached))
    if len(net.edges) != len(coords) - (net.kind != "ring"):
        add("EDGE_COUNT")
    for n in coords:
        deg = len(graph[n])
        if net.kind == "ring" and deg != 2:
            add("OPEN_RING" if deg < 2 else "BRANCH", node=n)
        if net.kind == "path" and (deg > 2 or (n == net.source and deg != 1)):
            add("BRANCH", node=n)
        if net.kind == "star" and n != net.source and graph[n] != {net.source}:
            add("NOT_RADIAL", node=n)
    if net.order:
        expected = list(zip(net.order, net.order[1:]))
        if net.kind == "ring":
            expected.append((net.order[-1], net.order[0]))
        if (
            net.kind not in ("path", "ring")
            or net.order[0] != net.source
            or set(net.order) != set(coords)
            or len(net.order) != len(coords)
            or any(b not in graph[a] for a, b in expected)
        ):
            add("ORDER_MISMATCH")
    index = STRtree(lines)
    for i, line in enumerate(lines):
        if len(issues) >= 250:
            break
        for j in index.query(line, predicate="intersects"):
            if j <= i:
                continue
            cross = line.intersection(lines[j])
            if cross.length > 1e-7:
                add("OVERLAP", edges=[ids[i], ids[j]], length_mm=round(cross.length, 4))
            elif not any(cross.equals(Point(coords[n])) for n in ends[i] & ends[j]):
                add("UNJOINED_CROSSING", edges=[ids[i], ids[j]])
            if len(issues) >= 250:
                break
    for name, p in coords.items():
        if not geometry:
            break
        if len(issues) >= 250:
            break
        for i in index.query(Point(p), predicate="intersects"):
            if name not in ends[i]:
                add("NODE_ON_EDGE", node=name, edge=ids[i])
    return dict(
        status="review" if issues else "ok",
        findings=issues,
        limit_reached=len(issues) >= 250,
        length_mm=round(sum(x.length for x in lines), 4)
        if geometry and len(lines) == len(net.edges)
        else None,
        geometry_checked=geometry and len(lines) == len(net.edges),
        reachable=len(reached),
        scope="Один контур в проекции XY. Отметки, проходки, совместимость и нормативные ограничения проверяются отдельно."
        if geometry
        else "Связность по узлам. Длина, трасса и пересечения не проверялись.",
    )


class Comparison(BaseModel):
    """Compare separately transcribed views of a single physical circuit."""

    model_config = ConfigDict(extra="forbid")
    reference: Name
    views: dict[Name, Network] = Field(min_length=2, max_length=12)
    direction: Literal["either", "exact", "toward", "away"] = "either"
    compare_marks: StrictBool = True

    @model_validator(mode="after")
    def check_reference(self):
        if self.reference not in self.views:
            raise ValueError("Укажите опорное представление из views")
        return self


def compare(data: Comparison) -> dict:
    findings = []
    summary = {}
    count = 0

    def flag(view, code, **detail):
        nonlocal count
        count += 1
        if len(findings) < 250:
            findings.append(dict(view=view, code=code, **detail))

    def links(net):
        return {tuple(sorted((e.start, e.end))): e for e in net.edges}

    ref = data.views[data.reference]
    expected = links(ref)
    for name, net in data.views.items():
        result = check(net)
        for finding in result["findings"]:
            flag(name, **finding)
        if result["limit_reached"]:
            flag(name, "TOPOLOGY_LIMIT")
        summary[name] = dict(
            evidence=net.evidence,
            nodes=len(net.nodes),
            edges=len(net.edges),
            geometry_checked=result["geometry_checked"],
            xy_mm=result["length_mm"] if result["status"] == "ok" else None,
        )
        for field in ("kind", "source"):
            if getattr(net, field) != getattr(ref, field):
                flag(
                    name,
                    "NETWORK_MISMATCH",
                    field=field,
                    expected=getattr(ref, field),
                    actual=getattr(net, field),
                )
        if net.profile and ref.profile and net.profile != ref.profile:
            flag(name, "PROFILE_CONFLICT", expected=ref.profile, actual=net.profile)
        for n in sorted(ref.nodes.keys() - net.nodes.keys()):
            flag(name, "NODE_MISSING", node=n)
        for n in sorted(net.nodes.keys() - ref.nodes.keys()):
            flag(name, "NODE_EXTRA", node=n)
        actual = links(net)
        for key in sorted(expected.keys() - actual.keys()):
            flag(name, "LINK_MISSING", pair=list(key), mark=expected[key].cable)
        for key in sorted(actual.keys() - expected.keys()):
            flag(name, "LINK_EXTRA", pair=list(key), mark=actual[key].cable)
        if data.compare_marks:
            for i, e in enumerate(net.edges):
                if not e.cable:
                    flag(name, "NO_MARK", edge=i, pair=[e.start, e.end])
        for key in sorted(expected.keys() & actual.keys()):
            e, r = actual[key], expected[key]
            if data.compare_marks and e.cable != r.cable:
                flag(name, "MARK_MISMATCH", pair=list(key), expected=r.cable, actual=e.cable)
            if data.direction != "either" and e.start != r.start:
                flag(name, "REVERSED_LINK", expected=[r.start, r.end], actual=[e.start, e.end])
        # On a connected tree a unique parent on every non-root node fixes all directions.
        if data.direction in ("toward", "away"):
            if net.kind == "ring":
                flag(name, "RING_HAS_NO_ROOT_FLOW")
            else:
                parent_count = Counter(
                    e.start if data.direction == "toward" else e.end for e in net.edges
                )
                for n in net.nodes:
                    if parent_count[n] != int(n != net.source):
                        flag(name, "FLOW_DIRECTION", node=n, parents=parent_count[n])
    return dict(
        status="review" if findings else "ok",
        reference=data.reference,
        direction=data.direction,
        marks_checked=data.compare_marks,
        views=summary,
        findings=findings,
        count=count,
        truncated=count > len(findings),
        scope="Сопоставлены названные узлы и участки одного контура. Длины XY приведены по каждому виду отдельно. Отметки, уклоны, клеммы и монтажную длину проверить по исходным документам.",
    )
