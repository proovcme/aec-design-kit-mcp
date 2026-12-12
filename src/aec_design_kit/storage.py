"""Local data only. Revisions and CAD snapshots are immutable."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

REPO = Path(__file__).resolve().parents[2]


def home():
    return Path(os.environ.get("AEC_KIT_HOME", REPO / ".local")).resolve()


def config():
    path = home() / "settings.json"
    return json.loads(path.read_text("utf-8-sig")) if path.is_file() else {}


def source(path: str | Path, suffix: str):
    path = Path(path).resolve(strict=True)
    roots = [Path(r).resolve() for r in config().get("roots", [])] + [
        home() / "exports",
        home() / "library",
        REPO / "examples",
        REPO / "library",
    ]
    if not any(path.is_relative_to(r) for r in roots):
        raise ValueError(f"Файл вне каталогов AEC Kit. См. {home() / 'settings.json'}")
    if not path.is_file() or path.suffix.casefold() != suffix:
        raise ValueError(f"Нужен файл {suffix}")
    return path


def canonical(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(x):
    return hashlib.sha256(canonical(x).encode()).hexdigest()


def sha(p):
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def export_dir():
    d = home() / "exports" / uuid4().hex
    d.mkdir(parents=True)
    return d


@contextmanager
def db():
    d = home()
    d.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(d / "kit.sqlite3", timeout=15)) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS records(kind TEXT, name TEXT, rev INTEGER,
           digest TEXT, data TEXT, created TEXT, PRIMARY KEY(kind,name,rev));
        CREATE TABLE IF NOT EXISTS drawings(id TEXT PRIMARY KEY, label TEXT, path TEXT, sha TEXT, data TEXT);
        CREATE TABLE IF NOT EXISTS blocks(id TEXT PRIMARY KEY, drawing TEXT REFERENCES drawings(id),
            name TEXT, metadata TEXT);
        """)
        with conn:
            yield conn


def save(kind, name, body, expected: int, *, project_revision=None):
    if not name.strip() or len(name) > 150:
        raise ValueError("Укажите короткий непустой идентификатор")
    digest = fingerprint(body)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if project_revision is not None:
            current = c.execute(
                "SELECT max(rev) FROM records WHERE kind='project' AND name=?", (name,)
            ).fetchone()[0]
            if current != project_revision:
                raise ValueError(f"Проект изменился. Текущая редакция {current}")
        last = c.execute(
            "SELECT rev,digest FROM records WHERE kind=? AND name=? ORDER BY rev DESC LIMIT 1",
            (kind, name),
        ).fetchone()
        rev = last["rev"] if last else 0
        if last and last["digest"] == digest:
            return {"name": name, "revision": rev, "sha256": digest, "unchanged": True}
        if expected != rev:
            raise ValueError(f"Конфликт версий {name}. Текущая версия {rev}")
        c.execute(
            "INSERT INTO records VALUES (?,?,?,?,?,?)",
            (kind, name, rev + 1, digest, canonical(body), datetime.now(UTC).isoformat()),
        )
        return {"name": name, "revision": rev + 1, "sha256": digest, "unchanged": False}


def read(kind, name, revision=None, *, optional=False):
    with db() as c:
        r = c.execute(
            "SELECT * FROM records WHERE kind=? AND name=? AND (? IS NULL OR rev=?) ORDER BY rev DESC LIMIT 1",
            (kind, name, revision, revision),
        ).fetchone()
        if r is None:
            if optional:
                return None
            raise ValueError(f"Не найдено {kind} {name} версии {revision}")
        return {
            "name": name,
            "revision": r["rev"],
            "sha256": r["digest"],
            "created": r["created"],
            "data": json.loads(r["data"]),
        }


def listing(kind):
    with db() as c:
        return [
            dict(r)
            for r in c.execute(
                """SELECT name,rev AS revision, digest AS sha256,created
        FROM records a WHERE kind=? AND rev=(SELECT max(rev) FROM records b
        WHERE b.kind=a.kind AND b.name=a.name) ORDER BY name""",
                (kind,),
            )
        ]
