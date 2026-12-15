"""Arithmetic of declared constraints and planar checks. No embedded project or code thresholds."""

import math
from collections import Counter
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, NonNegativeFloat, PositiveFloat, model_validator
from shapely import Point, Polygon

from .bom import norm
from .model import XY, Key, Strict

Address = Annotated[int, Field(strict=True, ge=0)]


class AddressPool(Strict):
    id: Key
    first: Address
    last: Address
    allocations: dict[Key, list[Address]] = Field(
        description="Марка прибора или выхода со всеми его адресами. Один диапазон ТУ передавать один раз."
    )
    occupied: list[Address] | None = Field(
        default=None,
        description="Уже занятые и зарезервированные адреса вне allocations. null при отсутствии выгрузки.",
    )
    evidence: str = ""
    occupancy_evidence: str = ""
    extra_required: Address = 0

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.last < self.first or any(not v for v in self.allocations.values()):
            raise ValueError("Проверьте границы и списки адресов")
        return self


class ResourceLimit(Strict):
    value: PositiveFloat
    evidence: Key


class LoadGroup(Strict):
    id: Key
    unit: Key
    loads: dict[Key, NonNegativeFloat] = Field(
        min_length=1, description="Марки и одновременные нагрузки одного режима в единицах unit"
    )
    limits: list[ResourceLimit] = Field(
        min_length=1, description="Только применимые ограничения одной величины и одного режима"
    )
    retained: NonNegativeFloat | None = None
    evidence: str = ""


def unique_marks(items):
    if len(set(map(norm, items))) != len(items):
        raise ValueError("Повтор марки в одной группе")


def capacity(pools, groups):
    if not pools and not groups:
        raise ValueError("Передайте адресные диапазоны или группы нагрузок")
    unique_marks([a.id for a in pools])
    unique_marks([a.id for a in groups])
    addresses = []
    loads = []
    for a in pools:
        unique_marks(a.allocations)
        requested = [k for values in a.allocations.values() for k in values]
        used = Counter(requested + (a.occupied or []))
        duplicates = sorted(k for k, n in used.items() if n > 1)
        outside = sorted(k for k in used if not a.first <= k <= a.last)
        demand = len(requested) + len(a.occupied or []) + a.extra_required
        room = a.last - a.first + 1
        verified = bool(a.occupied is not None and a.evidence and a.occupancy_evidence)
        status = (
            "conflict"
            if outside or duplicates or demand > room
            else "calculated"
            if verified
            else "unknown"
        )
        addresses.append(
            dict(
                id=a.id,
                capacity=room,
                assigned=len(requested),
                extra_required=a.extra_required,
                occupied=None if a.occupied is None else len(a.occupied),
                duplicates=duplicates,
                out_of_range=outside,
                headroom=room - demand if verified and not duplicates and not outside else None,
                minimum_shortage=max(0, demand - room),
                status=status,
            )
        )
    for g in groups:
        unique_marks(g.loads)
        load = sum((Decimal(str(v)) for v in g.loads.values()), Decimal(0))
        cap = min(g.limits, key=lambda z: z.value)
        limit = Decimal(str(cap.value))
        known = g.retained is not None
        total = load + Decimal(str(g.retained or 0))
        status = "conflict" if total > limit else "calculated" if known and g.evidence else "unknown"
        loads.append(
            dict(
                id=g.id,
                unit=g.unit,
                load=float(load),
                retained=g.retained,
                total=float(total) if known else None,
                governing=cap.model_dump(),
                headroom=float(limit - total) if known else None,
                status=status,
            )
        )
    return {
        "addresses": addresses,
        "loads": loads,
        "review_required": any(r["status"] != "calculated" for r in addresses + loads),
        "scope": "Проверены заявленные общие диапазоны и суммы нагрузок в одном режиме. Свободные адреса, пригодность оборудования, применимость ограничений и полнота исходных данных требуют сверки.",
    }


class FieldZone(Strict):
    id: Key = Field(description="Уникальная комбинация помещения, уровня и зоны контроля")
    boundary: list[XY] = Field(min_length=3)
    holes: list[list[XY]] = []
    points: dict[Key, XY] = Field(
        max_length=1000, description="Уникальные марки приборов этого уровня с координатами XY в мм"
    )
    radius_mm: PositiveFloat
    multiplicity: Literal[1, 2]
    evidence: str = ""

    @model_validator(mode="after")
    def geometry(self) -> Self:
        if any(len(r) < 3 for r in self.holes) or not Polygon(self.boundary, self.holes).is_valid:
            raise ValueError("Некорректная геометрия зоны")
        unique_marks(self.points)
        return self


def coverage(zones):
    if not zones:
        raise ValueError("Передайте помещения по уровням")
    unique_marks([z.id for z in zones])
    marks = Counter(norm(k) for z in zones for k in z.points)
    rows = []
    for z in zones:
        area = Polygon(z.boundary, z.holes)
        once = Polygon()
        twice = Polygon()
        outside = []
        repeated = []
        seen = set()
        for mark, xy in z.points.items():
            centre = Point(*xy)
            if marks[norm(mark)] > 1 or xy in seen:
                repeated.append(mark)
                continue
            if not area.covers(centre):
                outside.append(mark)
                continue
            seen.add(xy)
            disk = centre.buffer(z.radius_mm, quad_segs=96).intersection(area)
            if z.multiplicity == 2:
                twice = twice.union(once.intersection(disk))
            once = once.union(disk)
        gap = area.difference(twice if z.multiplicity == 2 else once)
        missed = gap.area > 0
        sample = gap.representative_point() if missed else None
        rows.append(
            dict(
                id=z.id,
                multiplicity=z.multiplicity,
                used=len(seen),
                outside=outside,
                repeated=repeated,
                area_m2=area.area / 1e6,
                uncovered_m2=gap.area / 1e6,
                check_xy_mm=list(sample.coords[0]) if sample is not None else None,
                status="review" if outside or repeated or missed or not z.evidence else "calculated",
                radius_tolerance_mm=z.radius_mm * (1 - math.cos(math.pi / 384)),
            )
        )
    return {
        "zones": rows,
        "review_required": any(r["status"] == "review" for r in rows),
        "scope": "Плоская модель с вписанными многоугольниками. Отверстия вычитаются из площади, тени и пути распространения дыма не моделируются. Углы, препятствия, отметки, алгоритм и применимость радиуса проверить отдельно. Не является акустическим расчётом.",
    }
