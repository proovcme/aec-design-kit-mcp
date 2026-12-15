"""Filter design alternatives by mandatory criteria before comparing objectives."""

from decimal import Decimal
from typing import Literal, Self

from pydantic import Field, FiniteFloat, StrictFloat, model_validator

from .bom import norm
from .capacity import unique_marks
from .model import Key, Strict


class Criterion(Strict):
    id: Key
    unit: Key
    evidence: Key
    minimum: FiniteFloat | None = None
    maximum: FiniteFloat | None = None
    allowed: list[Key] = Field(
        default_factory=list, description="Перечень допустимых текстовых значений"
    )
    prefer: Literal["min", "max"] | None = None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        numeric = any(v is not None for v in (self.minimum, self.maximum, self.prefer))
        if bool(self.allowed) == numeric:
            raise ValueError(
                "Для критерия нужен перечень или числовая граница либо направление сравнения"
            )
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Противоречивые границы")
        return self


class Parameter(Strict):
    value: Key | StrictFloat = Field(union_mode="left_to_right")
    unit: Key
    evidence: str = ""
    confirmed: bool = False


class Alternative(Strict):
    id: Key
    parameters: dict[Key, Parameter]


def compare(criteria, options):
    if not criteria or not options:
        raise ValueError("Задайте критерии и варианты")
    unique_marks([r.id for r in criteria])
    unique_marks([r.id for r in options])
    results = []
    feasible = {}
    for candidate in options:
        failed = []
        unknown = []
        vector = []
        checks = []
        for c in criteria:
            p = candidate.parameters.get(c.id)
            row = {"criterion": c.id, "source": c.evidence, "unit": c.unit}
            reason = None
            if p is None:
                reason = "missing"
            else:
                row.update(value=p.value, actual_unit=p.unit, evidence=p.evidence)
                if c.unit != p.unit:
                    reason = "units"
                elif not p.confirmed or not p.evidence:
                    reason = "unconfirmed"
                elif c.allowed:
                    if not isinstance(p.value, str):
                        reason = "type"
                    elif norm(p.value) not in map(norm, c.allowed):
                        reason = "outside"
                elif isinstance(p.value, str):
                    reason = "type"
                else:
                    v = Decimal(str(p.value))
                    if c.minimum is not None:
                        row["above_min"] = float(v - Decimal(str(c.minimum)))
                    if c.maximum is not None:
                        row["below_max"] = float(Decimal(str(c.maximum)) - v)
                    if min(row.get("above_min", 0), row.get("below_max", 0)) < 0:
                        reason = "outside"
                    if c.prefer:
                        vector.append(p.value if c.prefer == "min" else -p.value)
            if reason == "outside":
                failed.append(c.id)
            elif reason:
                unknown.append(c.id)
            checks.append({**row, "status": reason or "checked"})
        status = "excluded" if failed else "unknown" if unknown else "feasible"
        if status == "feasible":
            feasible[candidate.id] = vector
        results.append(
            {
                "id": candidate.id,
                "status": status,
                "failed": failed,
                "unknown": unknown,
                "checks": checks,
            }
        )

    def dominates(a, b):
        return all(x <= y for x, y in zip(a, b, strict=True)) and a != b

    return {
        "options": results,
        "shortlist": [
            k for k, v in feasible.items() if not any(dominates(w, v) for w in feasible.values())
        ],
        "scope": "По переданным критериям и источникам. В shortlist остаются допустимые варианты, для которых нет лучшего хотя бы по одному при равенстве или улучшении остальных целей. Не заданные критерии не проверены. Единицы автоматически не преобразуются.",
    }
