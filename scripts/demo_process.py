"""Exercise redesign in an isolated database. All figures are hypothetical."""

import json
import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aec_design_kit import storage
from aec_design_kit.model import Assembly, Project
from aec_design_kit.process import Decision
from aec_design_kit.server import (
    kit_check,
    kit_design_review,
    kit_design_update,
    kit_save_assembly,
    kit_save_project,
)


def simulate():
    def read(file):
        return json.loads((storage.REPO / "examples" / file).read_text("utf8"))

    kit_save_assembly("outlet-demo", Assembly.model_validate(read("outlet.json")))
    model = Project.model_validate(read("office.json"))
    for link in model.links:
        link.max_length_m = 5.5
        link.evidence = "Условный предел учебного задания"
    kit_save_project("demo", model)

    def note(stage, solution, check, source="office.json"):
        return Decision(stage=stage, solution=solution, check=check, evidence=[source])

    def design(length, route):
        return [
            note(
                "sizing",
                f"Линии L1 и L2 по {length} м с запасом на подключение",
                f"{length} м ≤ 5,5 м, запас на подключение 1 м на линию",
            ),
            note("routes", route, "Обе линии идут от S1 через J1 к T1 по E1 и E2"),
        ]

    initial = [
        note("inputs", "Подоснова в мм, условный предел 5,5 м", "Контрольный размер 6000 мм"),
        note("scope", "Работы только в помещении 101", "S1 и T1 внутри контура"),
        note(
            "concept",
            "От S1 к T1 идут две независимые линии",
            "Назначены PP/1 и PP/2, занято 2 из 2 портов",
        ),
        note(
            "equipment",
            "Сборка T1 на два порта",
            "Два модуля, одна рамка, коробка в комплекте",
            "outlet.json",
        ),
        *design(5, "Прямая трасса через J1"),
    ]
    first = kit_design_update("demo", 1, 0, initial, preview=False)
    assert first["next"] == ["details"]
    print("Учебный пример. Предельная длина 5,5 м. Исходная длина с запасом 5 м.")
    for i, offset in enumerate((500, 200), start=1):
        # Two hypothetical alternatives for the same detour.
        model.edges[0].via = [(1000, 1000 - offset, 0), (3000, 1000 - offset, 0)]
        kit_save_project("demo", model, i)
        change = kit_design_review("demo")
        assert change["next"] == ["sizing", "routes"]
        lengths = [x["length_m"] for x in kit_check("demo", section="journal")["items"]]
        print(
            f"Обход {offset} мм. Линии {change['impact']['review_links']}, длины {lengths} м. Перепроверить листы {change['impact']['review_sheets']}."
        )
        issues = change["stages"]["sizing"]["findings"]
        if offset == 500:
            assert [x["code"] for x in issues] == ["LENGTH_LIMIT"] * 2
            print("Превышение на каждой линии 0,5 м. Пересматриваем путь.")
        else:
            assert not issues and lengths == [5.4, 5.4]
    new = kit_design_update(
        "demo", 3, 1, design(5.4, "Принят второй обход E1, отступ 200 мм"), preview=False
    )
    assert new["next"] == ["details"] and new["status"] == "needs_work"
    print("Остаток 0,1 м. Далее нужны узлы. Комплект остаётся в работе.")


if __name__ == "__main__":
    with (
        TemporaryDirectory(prefix="aec-process-") as directory,
        patch.dict(os.environ, AEC_KIT_HOME=directory),
    ):
        simulate()
