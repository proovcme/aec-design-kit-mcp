"""Only fixed commands. No execution of user-supplied scripts. Originals stay closed."""

import json
import os
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from .storage import REPO, canonical, config, db, export_dir, fingerprint, home, sha, source


def console(dwg: Path, names=(), output=None, placements=None, target=None):
    app = Path(config().get("autocad", r"C:\Program Files\Autodesk\AutoCAD 2024")) / "accoreconsole.exe"
    plugin = REPO / "native/bin/Release/net481/DesignKit.dll"
    if not app.is_file() or not plugin.is_file():
        raise RuntimeError("Для импорта DWG нужны AutoCAD 2024 и native/DesignKit.dll. См. README.")
    with tempfile.TemporaryDirectory(prefix="aec-kit-") as td:
        d = Path(td)
        shutil.copyfile(dwg, d / "in.dwg")
        digest = sha(d / "in.dwg")
        shutil.copyfile(plugin, d / "DesignKit.dll")
        (d / "names.json").write_text(canonical(list(names)), encoding="utf-8")
        if placements is not None:
            (d / "placements.json").write_text(canonical(placements), encoding="utf-8")
            if target:
                shutil.copyfile(target["path"], d / "target.dwg")
                if sha(d / "target.dwg") != target["sha"]:
                    raise ValueError("Изменился целевой чертёж")
        job = d / "run.scr"
        job.write_text(
            '(setq aec-prev (getvar "TRUSTEDPATHS"))\n'
            '(setvar "TRUSTEDPATHS" (strcat aec-prev ";" (getenv "AEC_KIT_STAGE")))\n'
            '(command "_.NETLOAD" (strcat (getenv "AEC_KIT_STAGE") "/DesignKit.dll"))\n'
            '(setvar "TRUSTEDPATHS" aec-prev)\nAECDESIGNKIT\n',
            encoding="ascii",
        )
        r = subprocess.run(
            [str(app), "/i", str(d / "in.dwg"), "/s", str(job), "/l", "en-US"],
            env={**os.environ, "AEC_KIT_STAGE": d.as_posix()},
            cwd=d,
            timeout=140,
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = d / "result.json"
        if not result.is_file():
            raise RuntimeError(
                f"AutoCAD {r.returncode}: " + r.stdout.decode("utf-16le", errors="ignore")[-700:]
            )
        data = json.loads(result.read_text("utf-8-sig"))
        if "error" in data:
            raise ValueError(data["error"][:1100])
        if sha(dwg) != digest:
            raise ValueError("Исходник изменился во время чтения")
        if output:
            shutil.copyfile(d / "library.dwg", output)
        return digest, data


def index(path, label):
    p = source(path, ".dwg")
    digest, data = console(p)
    return register(p, digest, label, data)


def register(p, digest, label, data, allowed=None):
    ref = fingerprint([str(p), digest, label] if allowed is None else ["library", digest, label])[:20]
    uses = Counter(
        b["name"] for drawing_layout in data["layouts"] for b in drawing_layout["references"]
    )
    with db() as c:
        if allowed is not None:
            c.execute("UPDATE drawings SET path=? WHERE id=?", (str(p), ref))
        c.execute(
            "INSERT OR IGNORE INTO drawings VALUES(?,?,?,?,?)",
            (ref, label, str(p), digest, canonical(data)),
        )
        for b in data["blocks"]:
            if allowed is not None and b["name"] not in allowed:
                continue
            meta = {**b, "references": uses[b["name"]], "drawing_units": data["units"]}
            c.execute(
                "INSERT OR IGNORE INTO blocks VALUES(?,?,?,?)",
                (ref + "-" + b["handle"], ref, b["name"], canonical(meta)),
            )
    return {
        "drawing_id": ref,
        "label": label,
        "sha256": digest,
        "blocks": len(allowed if allowed is not None else data["blocks"]),
        "layouts": len(data["layouts"]),
        "references": sum(uses.values()),
    }


def drawing(ref, live=False):
    with db() as c:
        r = c.execute("SELECT * FROM drawings WHERE id=?", (ref,)).fetchone()
    if not r:
        raise ValueError("Неизвестный drawing_id")
    if live and sha(source(r["path"], ".dwg")) != r["sha"]:
        raise ValueError("DWG изменился, проиндексируйте актуальную редакцию")
    return {**dict(r), "data": json.loads(r["data"])}


def drawings():
    with db() as c:
        return [
            dict(x)
            for x in c.execute("""SELECT d.id,d.label,d.path,d.sha,count(b.id) AS blocks
            FROM drawings d LEFT JOIN blocks b ON b.drawing=d.id GROUP BY d.id ORDER BY d.label""")
        ]


def block(block_id):
    with db() as c:
        r = c.execute(
            "SELECT b.id,b.metadata,d.label,d.path,d.sha,b.drawing FROM blocks b JOIN drawings d ON b.drawing=d.id WHERE b.id=?",
            (block_id,),
        ).fetchone()
        if not r:
            raise ValueError(f"Неизвестный блок {block_id}")
        return {
            "id": r["id"],
            "drawing_id": r["drawing"],
            "label": r["label"],
            "path": r["path"],
            "sha256": r["sha"],
            **json.loads(r["metadata"]),
        }


ALIASES = json.loads(Path(__file__).with_name("aliases.json").read_text("utf8"))


def search(query, label="", limit=20, offset=0, library_only=True):
    tokens = query.casefold().replace("ё", "е").split()
    with db() as c:
        found = []
        for r in c.execute(
            "SELECT b.id,d.label,b.name,b.metadata,d.path FROM blocks b JOIN drawings d ON b.drawing=d.id"
        ):
            if label.casefold() not in r[1].casefold():
                continue
            if library_only and not in_library(r[4]):
                continue
            meta = json.loads(r[3])
            meta["aliases"] = ALIASES.get(r[2], []) if in_library(r[4]) else []
            key = " ".join([r[2], *meta["attributes"], *meta["aliases"]]).casefold().replace("ё", "е")
            if all(t in key for t in tokens):
                found.append(dict(meta, id=r[0], label=r[1], library=in_library(r[4])))
    found.sort(
        key=lambda x: (x["name"].casefold() != query.casefold(), -x["references"], x["name"], x["id"])
    )
    return {
        "total": len(found),
        "items": [
            {
                k: b[k]
                for k in (
                    "id",
                    "label",
                    "library",
                    "name",
                    "attributes",
                    "aliases",
                    "dynamic",
                    "references",
                    "drawing_units",
                    "units",
                )
            }
            for b in found[offset : offset + limit]
        ],
    }


def publish(ids):
    if not ids or len(ids) > 50 or len(set(ids)) != len(ids):
        raise ValueError("Выберите 1–50 разных определений")
    records = [block(i) for i in ids]
    if len({r["drawing_id"] for r in records}) != 1:
        raise ValueError("Блоки одной выгрузки должны иметь общий исходный DWG")
    f = records[0]
    p = source(f["path"], ".dwg")
    if sha(p) != f["sha256"]:
        raise ValueError("Версия исходника изменилась")
    if any("Ole2Frame" in r["types"] or not r["count"] for r in records):
        raise ValueError("Пустой блок или OLE. Требуется отдельная проверка.")
    d = export_dir()
    tmp = d / "check.dwg"
    digest, _ = console(p, [r["name"] for r in records], tmp)
    outsha, data = console(tmp)
    check = {b["name"]: b for b in data["blocks"]}
    refs = {
        a["name"]
        for drawing_layout in data["layouts"]
        if drawing_layout["model"]
        for a in drawing_layout["references"]
    }
    for r in records:
        if (
            digest != r["sha256"]
            or r["name"] not in refs
            or any(check[r["name"]][k] != r[k] for k in ("attributes", "count", "dynamic", "types"))
        ):
            raise ValueError(f"Результат не прошёл повторное открытие: {r['name']}")
    out = d / "library.dwg"
    tmp.rename(out)
    info = {
        "dwg": str(out),
        "sha256": outsha,
        "source_sha256": digest,
        "blocks": [r["name"] for r in records],
        "ids": ids,
        "reopened": True,
    }
    (d / "manifest.json").write_text(canonical(info), encoding="utf-8")
    return info


def in_library(path):
    return any(Path(path).is_relative_to(root) for root in (REPO / "library", home() / "library"))


def validate_pack(data, names, before=None):
    seen = {b["name"]: b for b in data["blocks"]}
    refs = {
        a["name"]
        for drawing_layout in data["layouts"]
        if drawing_layout["model"]
        for a in drawing_layout["references"]
    }
    if not set(names) <= refs or not set(names) <= set(seen):
        raise ValueError("Не все образцы найдены в библиотеке")
    if any("Ole2Frame" in b["types"] for b in seen.values()):
        raise ValueError("Обнаружена OLE-вставка")
    for name in names:
        if not seen[name]["count"]:
            raise ValueError("Пустое определение " + name)
        if before and any(
            before[name][k] != seen[name][k]
            for k in ("attributes", "count", "dynamic", "types", "origin", "units")
        ):
            raise ValueError("Блок изменился после копирования " + name)


def load_library():
    result = []
    for folder in (REPO / "library", home() / "library"):
        for meta in sorted(folder.glob("*.json")):
            m = json.loads(source(meta, ".json").read_text("utf-8-sig"))
            p = source(meta.with_suffix(".dwg"), ".dwg")
            if sha(p) != m["sha256"]:
                raise ValueError("Изменился библиотечный DWG " + p.name)
            data = m.get("snapshot")
            if not data:
                digest, data = console(p)
                if digest != m["sha256"]:
                    raise ValueError("Версия файла изменилась")
            validate_pack(data, m["blocks"])
            result.append(register(p, m["sha256"], m["label"], data, m["blocks"]))
    return {"collections": result, "blocks": sum(r["blocks"] for r in result)}


def add_blocks(path, names, collection):
    if not names or len(names) > 50 or len(set(names)) != len(names) or not collection.strip():
        raise ValueError("Нужны имя коллекции и 1–50 разных определений")
    p = source(path, ".dwg")
    folder = home() / "library"
    folder.mkdir(exist_ok=True, parents=True)
    key = fingerprint([sha(p), sorted(names), collection])[:24]
    meta = folder / (key + ".json")
    out = folder / (key + ".dwg")
    if meta.exists():
        m = json.loads(meta.read_text("utf8"))
        if m["sha256"] != sha(out):
            raise ValueError("Версия библиотечного DWG изменилась")
        validate_pack(m["snapshot"], names)
        return register(out, m["sha256"], collection, m["snapshot"], names)
    with tempfile.TemporaryDirectory(dir=folder) as td:
        tmp = Path(td) / "blocks.dwg"
        original, before = console(p, names, tmp)
        if fingerprint([original, sorted(names), collection])[:24] != key:
            raise ValueError("Версия исходного DWG изменилась")
        digest, data = console(tmp)
        validate_pack(data, names, {b["name"]: b for b in before["blocks"]})
        record = {"label": collection, "blocks": names, "sha256": digest, "snapshot": data}
        work = Path(td) / "pack.json"
        work.write_text(canonical(record), encoding="utf8")
        tmp.rename(out)
        work.rename(meta)
    return register(out, digest, collection, data, names)


def place(rows, target_drawing_id=None, preview=True):
    import math

    if not 1 <= len(rows) <= 500:
        raise ValueError("Нужно от 1 до 500 вхождений")
    definitions = {r.block_id: block(r.block_id) for r in rows}
    if len({r["drawing_id"] for r in definitions.values()}) != 1:
        raise ValueError("Для одной операции выберите один набор блоков")
    pack = drawing(next(iter(definitions.values()))["drawing_id"], True)
    if not in_library(pack["path"]):
        raise ValueError("Сначала внесите блок в библиотеку")
    target = drawing(target_drawing_id, True) if target_drawing_id else None
    if target and target["data"]["units"] != "Millimeters":
        raise ValueError("Единицы целевого DWG должны быть мм")
    existing = {b["name"].casefold() for b in target["data"]["blocks"]} if target else set()
    items = []
    for row in rows:
        meta = definitions[row.block_id]
        if meta["name"].casefold() in existing:
            raise ValueError("Конфликт определения в целевом файле " + meta["name"])
        if meta["units"] != "Millimeters" and row.scale is None:
            raise ValueError("Требуется явный масштаб, единицы блока " + meta["units"])
        missing = set(row.attributes) - set(meta["attributes"])
        if missing:
            raise ValueError("Не найдены теги " + ", ".join(sorted(missing)))
        items.append(
            {
                "name": meta["name"],
                "point": row.point,
                "scale": row.scale or 1.0,
                "rotation_deg": row.rotation_deg,
                "layer": row.layer,
                "attributes": row.attributes,
            }
        )
    info = {
        "preview": preview,
        "instances": len(items),
        "target": target_drawing_id,
        "library_sha256": pack["sha"],
        "placements": items,
    }
    if preview:
        return info
    folder = export_dir()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "placement.dwg"
        digest, _ = console(Path(pack["path"]), output=tmp, placements=items, target=target)
        if digest != pack["sha"]:
            raise ValueError("Изменилась библиотека")
        outsha, data = console(tmp)
        validate_pack(
            data,
            [m["name"] for m in definitions.values()],
            {m["name"]: m for m in definitions.values()},
        )
        actual = [
            r
            for drawing_layout in data["layouts"]
            if drawing_layout["model"]
            for r in drawing_layout["references"]
        ]
        handles = []
        for row in items:
            match = next(
                (
                    r
                    for r in actual
                    if r["name"] == row["name"]
                    and r["layer"] == row["layer"]
                    and math.dist(row["point"], r["position"]) < 1e-4
                    and math.isclose(r["scale"], row["scale"])
                    and abs(math.remainder(r["angle"] - math.radians(row["rotation_deg"]), 2 * math.pi))
                    < 1e-6
                    and all(r["attributes"].get(k) == v for k, v in row["attributes"].items())
                ),
                None,
            )
            if not match:
                raise ValueError("Повторная проверка не пройдена для " + row["name"])
            handles.append(match["handle"])
            actual.remove(match)
        out = folder / "placed.dwg"
        shutil.copyfile(tmp, out)
        info.update(dwg=str(out), sha256=outsha, handles=handles, reopened=True)
        (folder / "manifest.json").write_text(canonical(info), encoding="utf8")
    return info
