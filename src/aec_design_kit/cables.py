"""One continuous cut per line. Modelled paths remain loaded in both procurement scenarios."""

import math
from collections import Counter, defaultdict
from typing import Annotated, Self

from pydantic import Field, PositiveFloat, model_validator

from .bom import norm
from .model import Key, Reuse, Stock, Strict


class Demand(Strict):
    id: Key
    target: Key = Field(description="Уникальная проектная точка с номером гнезда")
    required_m: PositiveFloat = Field(description="Длина пути с опусками, запасами и концами")
    cut_m: Annotated[int, Field(gt=0, strict=True)] = Field(
        description="Рез полного нового кабеля с запасами, целые м"
    )
    requirement: str = Field(default="", description="Класс или категория, с которыми сверить протокол")
    reuse: Reuse | None = None

    @model_validator(mode="after")
    def check_cut(self) -> Self:
        if self.cut_m < self.required_m:
            raise ValueError(f"{self.id}: рез меньше требуемой длины")
        return self


class Cut(Demand):
    stock: Stock


def assess(lines):
    active = [r.reuse for r in lines if r.reuse and r.reuse.decision != "rejected"]
    assets = Counter(norm(x.asset) for x in active)
    ports = Counter(norm(x.port) for x in active)
    targets = Counter(norm(r.target) for r in lines)
    for r in lines:
        x = r.reuse
        reasons = []
        if targets[norm(r.target)] > 1:
            reasons.append("TARGET_TWICE")
        state = "new"
        if x and x.decision == "rejected":
            state = "rejected"
        elif x:
            if ports[norm(x.port)] > 1 or assets[norm(x.asset)] > 1:
                reasons.append("REUSE_TWICE")
            if x.available_m < r.required_m:
                reasons.append("TOO_SHORT")
            if x.test_passed is False:
                reasons.append("TEST_FAILED")
            if x.tested_as and norm(x.tested_as) != norm(r.requirement):
                reasons.append("CLASS_MISMATCH")
            if reasons:
                state = "blocked"
            else:
                checks = {
                    "MEASUREMENT": x.measured,
                    "ENDS": x.ends_verified,
                    "SERVICE": x.service_released,
                    "CONTINUITY": x.continuous,
                    "PROTOCOL": x.protocol and x.test_passed and r.requirement and x.tested_as,
                    "DECISION": x.decision == "accepted",
                }
                reasons.extend(key for key, ok in checks.items() if not ok)
                state = "candidate" if reasons else "accepted"
        if "TARGET_TWICE" in reasons:
            state = "blocked"
        yield {
            "id": r.id,
            "target": r.target,
            "state": state,
            "reasons": reasons,
            "asset": x.asset if x else "",
            "old_port": x.port if x else "",
            "evidence": x.evidence if x else "",
            "protocol": x.protocol if x else "",
            "required_m": r.required_m,
            "replacement_m": r.cut_m,
            "confirmed_cut_m": 0 if state == "accepted" else r.cut_m,
            "scenario_cut_m": 0 if state in ("accepted", "candidate") else r.cut_m,
        }


def pack(cuts, capacity):
    """Best fit first. Try bounded subset packing if the length lower bound is missed."""
    material = sorted(cuts, key=lambda x: (-x[1], x[0]))
    reels = []
    free = []
    for mark, length in material:
        idx = min((i for i, v in enumerate(free) if v >= length), key=free.__getitem__, default=None)
        if idx is None:
            idx = len(reels)
            free.append(capacity)
            reels.append([])
        reels[idx].append((mark, length))
        free[idx] -= length
    lower = math.ceil(sum(v for _, v in cuts) / capacity)
    if len(reels) > lower and len(cuts) <= 300 and capacity <= 2000:
        trial = []
        while material and len(trial) < len(reels) - 1:
            sums = {0: ()}
            for item in material:
                for s in sorted(sums, reverse=True):
                    t = s + item[1]
                    if t <= capacity and t not in sums:
                        sums[t] = sums[s] + (item,)
                if capacity in sums:
                    break
            chosen = sums[max(sums)]
            trial.append(chosen)
            used = set(chosen)
            material = [item for item in material if item not in used]
        if not material:
            reels = trial
    return [
        {
            "reel": i,
            "cuts": [{"id": k, "m": v} for k, v in a],
            "left_m": capacity - sum(v for _, v in a),
        }
        for i, a in enumerate(reels, 1)
    ]


def plan(lines):
    if not lines or len({norm(r.id) for r in lines}) != len(lines):
        raise ValueError("Нужны линии с уникальными марками по всем томам")
    states = list(assess(lines))
    groups = defaultdict(list)
    for r, entry in zip(lines, states, strict=True):
        s = r.stock
        groups[(norm(s.manufacturer), norm(s.sku), s.reel_m, norm(s.batch))].append(entry)
    lots = []
    for (vendor, sku, reel, batch), rows in sorted(groups.items()):
        lot = {"manufacturer": vendor, "sku": sku, "reel_m": reel, "batch": batch}
        for mode in ("confirmed", "scenario"):
            cuts = [(r["id"], r[mode + "_cut_m"]) for r in rows if r[mode + "_cut_m"]]
            over = [k for k, v in cuts if v > reel]
            length = sum(v for _, v in cuts)
            reels = None if over else pack(cuts, reel)
            lot[mode] = {
                "length_m": length,
                "oversize": over,
                "reels": reels,
                "count": None if over else len(reels),
                "lower_bound": math.ceil(length / reel),
                "stock_m": None if over else len(reels) * reel,
            }
        lots.append(lot)
    return {
        "states": dict(Counter(r["state"] for r in states)),
        "gross_m": sum(r.cut_m for r in lines),
        "confirmed_m": sum(r["confirmed_cut_m"] for r in states),
        "scenario_m": sum(r["scenario_cut_m"] for r in states),
        "review_required": any(r["reasons"] for r in states)
        or any(t["confirmed"]["oversize"] for t in lots),
        "lines": states,
        "lots": lots,
        "scope": "confirmed вычитает только принятые линии с заполненными подтверждениями. scenario также вычитает кандидатов. Проверка содержания протоколов и исходных трасс остаётся за специалистом. Раскрой без сращивания, оптимум доказан только при достижении нижней границы.",
    }
