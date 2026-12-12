"""Compare assignments by mark. A spare capacity does not identify a connected endpoint."""

from collections import Counter

from .bom import norm


def compare_interfaces(interfaces):
    results = []
    issues = []
    for item in interfaces:
        required = {norm(x): x for x in item.required}
        provided = {norm(x): x for x in item.provided or []}
        missing = (
            [v for k, v in required.items() if k not in provided] if item.provided is not None else None
        )
        extra = [v for k, v in provided.items() if k not in required]
        shortage = None if item.capacity is None else max(0, len(required) - item.capacity)
        results.append(
            {
                **item.model_dump(),
                "missing": missing,
                "extra": extra,
                "shortage": shortage,
            }
        )

        def report(code, message, severity="error"):
            issues.append(dict(element=item.name, code=code, message=message, severity=severity))

        for section, marks in (
            (item.required_by, item.required),
            (item.provided_by, item.provided or []),
        ):
            for mark, count in Counter(map(norm, marks)).items():
                if count > 1:
                    report("INTERFACE_REPEAT", f"{section}. Повтор марки {mark}")
        if missing is None:
            report(
                "INTERFACE_UNVERIFIED", "Отсутствует поимённый список в " + item.provided_by, "review"
            )
        elif missing:
            report("INTERFACE_MISSING", item.provided_by + ". Не учтены " + ", ".join(missing))
        if extra:
            report("INTERFACE_EXTRA", item.provided_by + ". Проверить " + ", ".join(extra), "review")
        if shortage:
            report("INTERFACE_CAPACITY", f"{item.provided_by}. Не хватает {shortage} подключений")
        if item.capacity is not None and len(provided) > item.capacity:
            report(
                "INTERFACE_OVERBOOKED",
                "Число назначений превышает доступную ёмкость в " + item.provided_by,
            )
    return {"checked": len(results), "interfaces": results, "findings": issues}
