"""Only the human-authored decisions and their inputs are persisted. Recompute status on read."""

import re
from collections import defaultdict
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import Field, model_validator

from . import storage as store
from .audit import run
from .exchange import diff
from .interfaces import compare_interfaces
from .model import Interface, Project, Strict

Stage = Literal[
    "inputs",
    "scope",
    "concept",
    "equipment",
    "sizing",
    "routes",
    "details",
    "schedule",
    "coordination",
    "documents",
    "review",
]
Discipline = Literal[
    "ЭОМ", "СКС", "СОТ", "СКУД", "СПС", "СОУЭ", "СПЗ", "АК", "АР", "ОВ", "ВК", "ОС", "ДМ"
]
Text = Annotated[str, Field(min_length=1, max_length=1500)]
# Sizing uses actual route geometry. Avoid a dependency cycle with routing.
DEPS = {
    "inputs": [],
    "scope": ["inputs"],
    "concept": ["scope"],
    "equipment": ["concept"],
    "sizing": ["equipment"],
    "routes": ["equipment"],
    "details": ["sizing", "routes"],
    "schedule": ["details"],
    "coordination": ["details", "schedule"],
    "documents": ["coordination"],
    "review": ["documents"],
}


def process(discipline=None, stage=None):
    """The skill and the MCP read the same engineering instructions."""
    path = store.REPO / "skills/aec-engineering-design-process/references/process.md"
    if not path.is_file():
        path = Path(__file__).with_name("process.md")
    sections = re.split(r"^## (.+)\n", path.read_text("utf8"), flags=re.M)
    blocks = dict(zip(sections[1::2], sections[2::2], strict=True))
    stages = []
    profiles = {}
    for number, (key, heading) in enumerate(zip(get_args(Stage), blocks, strict=False), 1):
        if not heading.startswith(f"{number}. "):
            raise ValueError(f"Проверьте заголовок этапа {number}")
        if stage and key != stage:
            continue
        parts = re.split(
            r"^\*\*(?:Вход|Действия|Результат|Проверка|Возврат)\*\* ",
            blocks[heading].split("\n# ")[0],
            flags=re.M,
        )
        fields = dict(
            zip(
                ("inputs", "actions", "output", "acceptance", "return_to"),
                (s.strip() for s in parts[1:]),
                strict=True,
            )
        )
        stages.append({"stage": key, "title": heading, "depends_on": DEPS[key], **fields})
    for key in get_args(Discipline):
        if not discipline or discipline == key:
            profiles[key] = blocks[key].strip()
    return {"stages": stages, "profiles": profiles}


class Decision(Strict):
    stage: Stage
    solution: Text = Field(description="Принятое решение с марками и обоснованием выбора")
    evidence: list[Text] = Field(min_length=1, description="Документ, редакция, пункт, лист или расчёт")
    check: Text = Field(
        description="Проверенный результат, критерий и фактическое значение либо причина, мешающая проверке"
    )
    open_items: list[Text] = []


class Coordination(Strict):
    interfaces: list[Interface] = []
    not_applicable: Text | None = None

    @model_validator(mode="after")
    def consistent(self):
        if bool(self.interfaces) == bool(self.not_applicable):
            raise ValueError("Передайте связи или обоснуйте отсутствие смежных подключений")
        return self


def _inputs(data, coordination, pdf):
    def pick(group, fields, include=lambda row: True):
        return {r["id"]: [r[f] for f in fields.split()] for r in data[group] if include(r)}

    def non_joint(r):
        return r["kind"] != "junction"

    geometry = {
        "points": pick("nodes", "point"),
        "edges": data["edges"],
        "links": data["links"],
    }
    return {
        "inputs": [
            data[k]
            for k in (
                "title",
                "coordinate_basis",
                "tolerance_mm",
                "basis",
                "network_not_applicable",
                "purchase_not_applicable",
                "architecture_not_applicable",
                "tie_ins_not_applicable",
            )
        ],
        "scope": [
            data["rooms"],
            pick("nodes", "phase asset room required_room confirmed evidence", non_joint),
            pick("edges", "phase", lambda r: r["phase"] != "new"),
        ],
        "concept": [pick("nodes", "kind system", non_joint), pick("links", "source target")],
        "equipment": [
            pick("nodes", "assembly connection_limit", non_joint),
            pick("edges", "assembly", lambda r: r["assembly"] is not None),
            pick("links", "cable diameter_mm"),
        ],
        "sizing": geometry,
        "routes": [geometry, data["obstacles"], pick("nodes", "kind system phase room bbox clearance")],
        "details": pick("nodes", "bbox clearance"),
        "schedule": [data["spec"], data["compare_purchase"]],
        "coordination": [coordination, data["tie_ins"], data["assignments"]],
        "documents": [
            data["sheets"],
            pdf,
            pick("nodes", "issue_sheets drawing_id handle attribute_tag"),
        ],
        "review": data,
    }


def _owner(code):
    if code in ("BASIS", "INPUT_CHECK"):
        return "inputs"
    if code.startswith("REQUIREMENT_"):
        return "review"
    if code in ("TASK_CHECK", "TIE_CHECK"):
        return "coordination"
    if code == "PASSPORT_MISSING":
        return "equipment"
    if code in {"ROOM_CONFLICT", "ROOM_SCOPE", "SOURCE_UNVERIFIED", "OUT_OF_SCOPE"}:
        return "scope"
    if code in {"KIT_MISSING", "KIT_DUPLICATE", "PART_CODE"}:
        return "equipment"
    if code in {
        "LENGTH_BASIS",
        "LENGTH_LIMIT",
        "OVERFILL",
        "FILL_UNKNOWN",
        "FILL_BASIS",
        "FILL_RETAINED",
        "PORT_CAPACITY",
    }:
        return "sizing"
    if code in {
        "ROOM_MISMATCH",
        "ROOM_UNKNOWN",
        "ROOM_SHAPE",
        "ROOM_OUTSIDE",
        "EQUIPMENT_CLASH",
        "ACCESS_CLASH",
        "EDGE_END",
        "SYSTEM_MISMATCH",
        "GEOMETRY_GAP",
        "ZERO_EDGE",
        "TRAY_SIZE",
        "HEADROOM",
        "FIXING",
        "VERTICAL_REVIEW",
        "TRAY_CLASH",
        "TRAY_OBSTACLE",
        "EQUIPMENT_OBSTACLE",
        "ACCESS_OBSTACLE",
        "ROUTE_OBSTACLE",
        "ROUTE_ENVELOPE",
        "NO_SOURCE",
        "ORPHAN_ROUTE",
        "LINK_ENDPOINT",
        "PORT_TWICE",
        "BROKEN_LINK",
        "NO_LINK",
        "MODEL_PARTIAL",
    }:
        return "routes"
    if code.startswith(("SPEC_", "VOLUME_")) or code in {
        "DELIVERY_CONFLICT",
        "REFERENCE_QTY",
        "POSITION_TWICE",
        "QTY_UNKNOWN",
        "ASSET_TWICE",
        "UNIT_CONFLICT",
        "STOCK_UNKNOWN",
        "CABLE_STOCK",
        "REUSE_CHECK",
        "BOM_MISMATCH",
    }:
        return "schedule"
    if code.startswith("INTERFACE_"):
        return "coordination"
    return "documents"


def evaluate(
    name, *, updates=(), coordination=None, project_revision=None, expected_revision=None, preview=True
):
    project = store.read("project", name)
    previous = store.read("design", name, optional=True)
    revision = previous["revision"] if previous else 0
    if project_revision is not None and project["revision"] != project_revision:
        raise ValueError(f"Проект изменился. Текущая редакция {project['revision']}")
    if expected_revision is not None and expected_revision != revision:
        raise ValueError(f"Решения изменились. Текущая редакция {revision}")
    edited = {row.stage: row.model_dump(mode="json") for row in updates}
    if len(edited) != len(updates):
        raise ValueError("Повтор этапа")
    body = previous["data"] if previous else {"decisions": {}, "coordination": None}
    records = body["decisions"]
    if coordination is not None:
        body["coordination"] = coordination.model_dump(mode="json")
    model = Project.model_validate(project["data"])
    audit = run(model)
    pdf = {s["id"]: s.get("pdf_sha256") for s in audit["sheets"]}
    basis = _inputs(model.model_dump(mode="json"), body["coordination"], pdf)
    findings = defaultdict(list)
    for row in audit["findings"]:
        findings[_owner(row["code"])].append(row)
    if body["coordination"]:
        checked = compare_interfaces(Coordination.model_validate(body["coordination"]).interfaces)
        findings["coordination"].extend(checked["findings"])
    else:
        findings["coordination"].append(
            {
                "code": "INTERFACES_REQUIRED",
                "message": "Нужны назначения смежников или обоснование отсутствия связей.",
            }
        )
    if not any(b.kind == "standard" and b.confirmed and b.revision for b in model.basis):
        findings["review"].append(
            {
                "code": "STANDARD_REQUIRED",
                "message": "Укажите применимые нормативные основания с проверенной редакцией.",
            }
        )
    checks = [
        (
            not any(b.kind == "brief" and b.confirmed and b.clauses for b in model.basis),
            "BRIEF_REQUIRED",
            "Зарегистрируйте ТЗ и распределение пунктов по томам.",
        ),
        (
            not model.architecture_not_applicable
            and not any(b.kind in ("architecture", "model") and b.confirmed for b in model.basis),
            "ARCH_REQUIRED",
            "Проверьте архитектурную основу или обоснуйте её неприменимость.",
        ),
        (
            not model.tie_ins and not model.tie_ins_not_applicable,
            "TIE_REQUIRED",
            "Укажите существующие подключения или обоснуйте их отсутствие.",
        ),
        (
            any(not r["documents"] for r in audit["passports"]),
            "PASSPORT_REQUIRED",
            "Не все изделия с артикулами сверены с документами изготовителя.",
        ),
    ]
    for missing, code, message in checks:
        if missing:
            findings["review"].append({"code": code, "message": message})
    stages = {}
    signatures = {}
    changed_pdfs = []
    recheck_from = project["revision"]
    for card in process()["stages"]:
        key = card["stage"]
        parents = card["depends_on"]
        issues = sorted(findings[key], key=store.canonical)
        stamp = store.fingerprint([basis[key], issues, [signatures[k] for k in parents]])
        if key in edited:
            records[key] = {
                "project_revision": project["revision"],
                "signature": stamp,
                "decision": edited[key],
            }
            if key == "documents":
                records[key]["pdf"] = pdf
        item = records.get(key, {})
        decision = item.get("decision")
        own_questions = decision["open_items"] if decision else []
        signatures[key] = store.fingerprint([stamp, decision])
        stale = bool(item and item["signature"] != stamp)
        if stale:
            recheck_from = min(recheck_from, item["project_revision"])
            if key == "documents":
                old = item["pdf"]
                changed_pdfs = sorted(s for s in set(old) | set(pdf) if old.get(s) != pdf.get(s))
        waiting = [k for k in parents if stages[k]["status"] != "recorded"]
        if stale:
            status = "recheck"
        elif issues or own_questions:
            status = "open"
        elif waiting:
            status = "waiting"
        elif not decision:
            status = "needed"
        else:
            status = "recorded"
        stages[key] = {
            "title": card["title"],
            "status": status,
            "waiting_for": waiting,
            "project_revision": item.get("project_revision"),
            "questions": own_questions,
            "finding_count": len(issues),
            "findings": issues[:5],
        }
    impact = None
    if recheck_from < project["revision"]:
        impact = diff(store.read("project", name, recheck_from), project)
        impact["review_sheets"] = sorted(set(impact["review_sheets"]) | set(changed_pdfs))
    if not preview:
        saved = store.save("design", name, body, revision, project_revision=project["revision"])
        revision = saved["revision"]
    return {
        "name": name,
        "project_revision": project["revision"],
        "design_revision": revision,
        "preview": preview,
        "audit": audit["status"],
        "registers": {
            k: len(audit[k]) for k in ("sources", "requirements", "passports", "tie_ins", "assignments")
        },
        "stages": stages,
        "next": [k for k, r in stages.items() if not r["waiting_for"] and r["status"] != "recorded"],
        "changed_pdfs": changed_pdfs,
        "impact": impact,
        "status": "ready_for_human_review"
        if all(r["status"] == "recorded" for r in stages.values())
        else "needs_work",
        "scope": "Проверены зависимости записей и доступные проверки модели. Содержание обоснований, полноту требований и выпуск проверяет специалист.",
    }
