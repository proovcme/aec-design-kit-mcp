"""Register this editable checkout in Codex and install the companion skill locally."""

import json
import os
import shutil
import sys
import tomllib
from pathlib import Path

from aec_design_kit.storage import REPO

root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
cfg = root / "config.toml"
root.mkdir(exist_ok=True, parents=True)
key = "aec-design-kit"
exe = Path(sys.executable).absolute().as_posix()
entry = {
    "command": exe,
    "args": ["-X", "utf8", "-m", "aec_design_kit.server"],
    "startup_timeout_sec": 30.0,
    "tool_timeout_sec": 330.0,
}
skill = REPO / "skills" / key / "SKILL.md"
dst = root / "skills" / key / "SKILL.md"
if dst.exists() and dst.read_bytes() != skill.read_bytes():
    raise RuntimeError(f"Отличается установленный навык {dst}. Сравните с {skill}")
if not skill.is_file():
    raise FileNotFoundError(skill)
before = cfg.read_bytes() if cfg.exists() else b""
current = tomllib.loads(before.decode("utf-8-sig"))
old = current.get("mcp_servers", {}).get(key)
if old is None:
    addition = (
        "\n[mcp_servers."
        + key
        + "]\n"
        + "".join(k + " = " + json.dumps(v, ensure_ascii=False) + "\n" for k, v in entry.items())
    )
    updated = before + addition.encode("utf8")
    expected = tomllib.loads(before.decode("utf-8-sig"))
    expected.setdefault("mcp_servers", {})[key] = entry
    assert tomllib.loads(updated.decode("utf-8-sig")) == expected
    if cfg.exists() and cfg.read_bytes() != before:
        raise RuntimeError("Конфигурация изменилась во время настройки")
    with cfg.open("ab") as stream:
        stream.write(addition.encode("utf8"))
    if tomllib.loads(cfg.read_text("utf-8-sig")) != expected:
        raise RuntimeError("Проверить настройки Codex")
elif old.get("command") != exe or old.get("args") != entry["args"]:
    raise RuntimeError("Уже задан другой сервер под этим именем")
dst.parent.mkdir(parents=True, exist_ok=True)
if not dst.exists():
    shutil.copyfile(skill, dst)
print(key, exe, dst)
