"""Bi-objective paths on a user-supplied graph of permissible corridors."""

import heapq
from collections import defaultdict
from typing import Literal, Self

from pydantic import NonNegativeFloat, PositiveFloat, model_validator

from .capacity import unique_marks
from .model import Key, Strict


class Corridor(Strict):
    id: Key
    start: Key
    end: Key
    length_m: PositiveFloat
    phase: Literal["new", "retained"]
    available: bool | None = None
    evidence: str = ""
    one_way: bool = False
    remaining: NonNegativeFloat | None = None

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if self.start == self.end:
            raise ValueError("У участка совпали концы")
        return self


def paths(corridors, source, target, allowance_m, limit_m, demand, unit):
    if not corridors or source == target:
        raise ValueError("Требуются участки и разные конечные точки")
    if demand is not None and not unit:
        raise ValueError("Укажите общую единицу потребности и остатка")
    unique_marks([e.id for e in corridors])
    graph = defaultdict(list)
    excluded = {}
    for e in corridors:
        if e.available is False:
            excluded[e.id] = "blocked"
        elif not e.available or not e.evidence:
            excluded[e.id] = "unverified"
        elif demand is not None and e.remaining is None:
            excluded[e.id] = "unknown_capacity"
        elif demand is not None and e.remaining < demand:
            excluded[e.id] = "capacity"
        else:
            graph[e.start].append((e.end, e))
            if not e.one_way:
                graph[e.end].append((e.start, e))
    # Keep only nondominated (length, new construction) pairs per node.
    costs = defaultdict(list)
    todo = [(0.0, 0.0, source, ())]
    options = []
    processed = 0
    truncated = False
    while todo:
        length, new, node, edges = heapq.heappop(todo)
        if any(a <= length and b <= new for a, b in costs[node]):
            continue
        if limit_m is not None and round(length + allowance_m, 9) > limit_m:
            continue
        costs[node].append((length, new))
        if node == target:
            options.append(
                dict(
                    via_edges=list(edges),
                    length_m=round(length, 9),
                    total_m=round(length + allowance_m, 9),
                    new_m=round(new, 9),
                    retained_m=round(length - new, 9),
                )
            )
            continue
        for nxt, e in graph[node]:
            processed += 1
            if processed > 100000:
                truncated = True
                break
            heapq.heappush(
                todo,
                (
                    length + e.length_m,
                    new + (e.length_m if e.phase == "new" else 0),
                    nxt,
                    (*edges, e.id),
                ),
            )
        if truncated:
            break
    return {
        "options": options,
        "excluded": excluded,
        "truncated": truncated,
        "unit": unit,
        "capacity_checked": demand is not None,
        "scope": "Альтернативы по полной длине и длине нового строительства для одного пути по переданным коридорам. Геометрия проходок, перепады, топология сети и допустимость участков проверяются отдельно. После распределения потребителей пересчитайте общие участки.",
    }
