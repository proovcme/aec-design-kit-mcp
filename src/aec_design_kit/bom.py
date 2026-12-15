"""Procurement by physical instance and by SKU. Display marks never identify a purchase."""

import itertools
import math
import re
import unicodedata
from collections import Counter, defaultdict

from . import cad
from .model import Assembly
from .storage import read


def norm(s):
    return " ".join(unicodedata.normalize("NFKC", s).casefold().replace("ё", "е").split())


def partkey(r):
    if r.sku:
        return (norm(r.manufacturer), norm(r.sku))
    return ("", norm(getattr(r, "key", "") or r.name))


def duplicates(rows, issue):
    by_asset = defaultdict(list)
    by_part = defaultdict(list)
    family = defaultdict(list)
    positions = Counter(norm(r.position) for r in rows)
    by_position = {norm(r.position): r for r in rows}
    linked = set()
    for r in rows:
        if r.delivery != "other":
            if r.accounted_in:
                issue(
                    "DELIVERY_CONFLICT", r.position, "Ссылка на поставку другого тома при ином статусе"
                )
            continue
        if not r.note:
            issue("VOLUME_NOTE", r.position, "Укажите в примечании том и позицию или лист поставки")
        if r.quantity:
            issue("REFERENCE_QTY", r.position, "Перенесите справочное количество в примечание")
        refs = r.accounted_in if isinstance(r.accounted_in, list) else [r.accounted_in]
        keys = [norm(v) for v in refs if v]
        printed = owner_keys(r.note)
        if not keys:
            issue(
                "VOLUME_UNVERIFIED",
                r.position,
                "Нет ключа позиции. Проверить по документу " + r.note,
                "review",
            )
            continue
        if printed and set(keys) != {norm(v) for v in printed}:
            issue(
                "VOLUME_NOTE_MISMATCH",
                r.position,
                "Сверить напечатанные позиции и ключи в реестре",
                "review",
            )
        if len(set(keys)) != len(keys):
            issue("VOLUME_REPEAT", r.position, "Повтор позиции в перечне ссылок")
        if len(keys) > 1 and r.asset:
            issue("VOLUME_ASSET", r.position, "Один экземпляр отнесён к нескольким позициям")
        for key in dict.fromkeys(keys):
            target = by_position.get(key)
            if not target:
                issue(
                    "VOLUME_UNVERIFIED",
                    r.position,
                    "Строка поставки не представлена для сверки " + key,
                    "review",
                )
            elif positions[key] != 1 or target.delivery != "purchase" or target.quantity == 0:
                issue("VOLUME_OWNER", r.position, "Требуется единственная позиция закупки " + key)
            elif (r.asset and target.asset and norm(r.asset) != norm(target.asset)) or (
                r.sku and target.sku and norm(r.sku) != norm(target.sku)
            ):
                issue(
                    "VOLUME_MISMATCH",
                    r.position,
                    "Экземпляр или артикул расходится с " + target.position,
                )
            elif r.asset and norm(target.asset) == norm(r.asset) and len(keys) == 1:
                linked.add(id(r))
    for key, count in positions.items():
        if count > 1:
            issue("POSITION_TWICE", key, "Повтор номера позиции")
    for r in rows:
        if r.asset and id(r) not in linked:
            by_asset[norm(r.asset)].append(r)
        if r.delivery != "purchase" or r.quantity == 0:
            continue
        if r.quantity is None:
            issue("QTY_UNKNOWN", r.position, "Количество к заказу не установлено", "review")
        by_part[partkey(r)].append(r)
        if not r.sku:
            family[norm(r.name)].append(r)
    for group in family.values():
        if len({partkey(r) for r in group}) > 1:
            issue(
                "SPEC_SIMILAR",
                ", ".join(r.position for r in group),
                "Одинаковые наименования без артикула, различаются описания. Сверить типы и комплектность",
                "review",
            )
    for asset, group in by_asset.items():
        if sum(r.delivery == "purchase" and r.quantity != 0 for r in group) > 1 or (
            len(group) > 1
            and any(r.delivery == "purchase" and r.quantity != 0 for r in group)
            and any(r.delivery != "purchase" for r in group)
        ):
            issue(
                "ASSET_TWICE",
                asset,
                "Повторный заказ или деталь в комплекте. Позиции "
                + ", ".join(r.position for r in group),
            )
    for group in by_part.values():
        refs = ", ".join(r.position for r in group)
        if len({norm(r.unit) for r in group}) > 1:
            issue(
                "UNIT_CONFLICT",
                refs,
                "Разные единицы для одного типа. Требуется коэффициент пересчёта",
                "review",
            )
        if len(group) > 1:
            issue(
                "SPEC_REPEAT",
                refs,
                "Совпадает артикул или наименование. Проверить распределение и комплектность. Строки не удалены",
                "review",
            )


def assembly_checks(a):
    roles = Counter(norm(r.identity) for r in a.parts if r.identity)
    if any(n > 1 for n in roles.values()):
        raise ValueError("Одна физическая деталь комплекта учтена дважды")
    if a.block_id:
        meta = cad.block(a.block_id)
        cad.drawing(meta["drawing_id"], True)
        missing = set(a.attributes) - set(meta["attributes"])
        if missing:
            raise ValueError(f"Отсутствуют атрибуты блока {sorted(missing)}")
    return a


def bom(p, issue, journal=()):
    duplicates(p.spec, issue)
    lengths = p_lengths(p)
    purchase = defaultdict(float)
    parts = []
    seen = {}
    kits = {}
    for owner in [*p.nodes, *p.edges]:
        if owner.phase == "remove":
            continue
        is_node = hasattr(owner, "point")
        if is_node and owner.asset:
            if norm(owner.asset) in seen:
                issue(
                    "ASSET_TWICE",
                    owner.id,
                    "Физический экземпляр уже задан в " + seen[norm(owner.asset)],
                )
                continue
            seen[norm(owner.asset)] = owner.id
        if not owner.assembly:
            continue
        ver = owner.assembly
        key = (ver.name, ver.revision)
        if key not in kits:
            try:
                kits[key] = assembly_checks(Assembly.model_validate(read("assembly", *key)["data"]))
            except (ValueError, OSError) as exc:
                issue("KIT_MISSING", owner.id, str(exc))
                continue
        a = kits[key]
        m = 1
        if not is_node:
            if not owner.stock_length_mm or owner.id not in lengths:
                issue(
                    "STOCK_UNKNOWN",
                    owner.id,
                    "Для раскроя секций нужна длина заготовки и геометрия",
                    "review",
                )
                continue
            m = math.ceil(lengths[owner.id] / owner.stock_length_mm)
        included = {partkey(r) for r in a.parts if r.supply == "in_kit"}
        for r in a.parts:
            delivery = r.supply
            if owner.phase in ("existing", "reuse", "relocate") and delivery == "purchase":
                delivery = "existing"
            if delivery == "purchase":
                if partkey(r) in included:
                    issue("KIT_DUPLICATE", owner.id, f"{r.name} входит в поставку и заказан отдельно")
                purchase[(*partkey(r), norm(r.unit))] += m * r.qty
                if not r.sku:
                    issue("PART_CODE", owner.id, "Нет артикула для " + r.name, "review")
            parts.append(
                {
                    "owner": owner.id,
                    "assembly": ver.name,
                    "revision": ver.revision,
                    "part": r.name,
                    "sku": r.sku,
                    "unit": r.unit,
                    "manufacturer": r.manufacturer,
                    "qty": m * r.qty,
                    "supply": delivery,
                    "evidence": r.evidence or a.evidence,
                }
            )
    links = {r.id: r for r in p.links}
    for line in journal:
        stock = links[line["id"]].stock
        if not stock or not line["cut_m"]:
            continue
        key = (norm(stock.manufacturer), norm(stock.sku), "м")
        purchase[key] += line["cut_m"]
        parts.append(
            {
                "owner": line["id"],
                "assembly": "",
                "revision": None,
                "part": line["cable"],
                "sku": stock.sku,
                "unit": "м",
                "manufacturer": stock.manufacturer,
                "qty": line["cut_m"],
                "supply": "purchase",
                "evidence": links[line["id"]].evidence,
            }
        )
    if p.compare_purchase:
        spec = defaultdict(float)
        for r in p.spec:
            key = (*partkey(r), norm(r.unit))
            if r.delivery == "purchase" and r.quantity is not None:
                spec[key] += r.quantity
        for key in sorted(set(spec) | set(purchase)):
            if abs(spec[key] - purchase[key]) > 1e-6:
                issue(
                    "BOM_MISMATCH",
                    " / ".join(key),
                    f"По комплектам {purchase[key]:g}, в спецификации {spec[key]:g}",
                )
    return {
        "references": [r.model_dump() for r in p.spec if r.delivery != "purchase"],
        "parts": parts,
        "totals": [
            {"manufacturer": m, "code_or_name": k, "unit": u, "quantity": round(v, 6)}
            for (m, k, u), v in sorted(purchase.items())
            if v > 0
        ],
    }


def p_lengths(p):
    nodes = {n.id: n.point for n in p.nodes if n.phase != "remove"}
    return {
        e.id: math.fsum(math.dist(a, b) for a, b in itertools.pairwise(pts))
        for e in p.edges
        if e.phase != "remove" and e.start in nodes and e.end in nodes
        for pts in [[nodes[e.start], *e.via, nodes[e.end]]]
    }


def owner_keys(note):
    """Only explicit СО position lists. Ranges, caveats and sheet links need human review."""
    pos = r"\d+(?:\.\d+)*"
    qty = r"\d+(?:[.,]\d+)?"
    match = re.fullmatch(
        r"(?:(?:т\.|том)\s*\d+\s*,\s*)?([\w-]+)\.СО\s*,\s*поз\.\s*"
        rf"({pos}(?:\s*,\s*{pos})*)"
        rf"(?:\s+(?:{qty}(?:\s+и\s+{qty})*\s*(?:шт|м|компл)|общ(?:ие|ая|ий)))?\.?",
        note,
        flags=re.IGNORECASE,
    )
    return [f"{match[1]}:{n.strip()}" for n in match[2].split(",")] if match else []


def import_spec(ref, pattern="СО_", prefix=""):
    """Read the nine-column native schedule, including unknown quantities."""
    from .model import Spec

    data = cad.drawing(ref, True)["data"]
    items = []
    skipped = []
    for layout in sorted(data["layouts"], key=lambda x: x["tab"]):
        if not layout["name"].casefold().startswith(pattern.casefold()):
            continue
        for tab in layout["tables"]:
            rows = tab["rows"]
            if not rows or len(rows[0]) != 9:
                continue
            mode = "purchase"
            for i, raw in enumerate(rows):
                r = [(v or "").replace(chr(92) + "P", " ").strip() for v in raw]
                if len(r) != 9 or r[0].lower().startswith("поз") or r[:3] == ["1", "2", "3"]:
                    continue
                refrow = f"{ref}/{layout['name']}/{tab['handle']}/{i + 1}"
                if not r[0] and not any(r[2:]):
                    title = norm(r[1].replace("\\L", "").replace("\\l", "").strip("{}"))
                    if title.startswith(("учтено в друг", "учтено в смеж", "поставка по друг")):
                        mode = "other"
                    elif title.startswith(("существующее оборудование", "повторное использование")):
                        mode = "existing"
                    elif title:
                        mode = "purchase"
                    continue
                links = owner_keys(r[8])
                link = links[0] if len(links) == 1 else links or ""
                delivery = mode
                if mode == "purchase" and norm(r[8]).strip(".") == "повторное использование":
                    delivery = "existing"
                if mode == "purchase" and link and r[6] in ("", "—", "–", "-"):
                    delivery = "other"
                if not r[1] or (not r[0] and delivery == "purchase"):
                    skipped.append(refrow)
                    continue
                index = r[0] or f"@{layout['name']}-{tab['handle']}-{i + 1}"
                qty = r[6].replace(",", ".").replace(" ", "")
                items.append(
                    Spec(
                        position=prefix + index,
                        delivery=delivery,
                        accounted_in=link if delivery == "other" else "",
                        name=r[1],
                        key=r[1] + " " + r[2] if not r[3] else "",
                        manufacturer=r[4],
                        sku=r[3],
                        quantity=float(qty) if re.fullmatch(r"[0-9]+(?:[.][0-9]+)?", qty) else None,
                        unit=r[5] or "?",
                        reference=refrow,
                        note=r[8],
                        quantity_text=r[6],
                    )
                )
    return {"rows": [r.model_dump() for r in items], "skipped": skipped}
