"""Register this editable checkout in Codex and install the companion skill locally."""

import hashlib
import json
import os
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
# Upgrade only known, unmodified releases. Check all skills before editing config.toml.
previous = {
    "aec-design-kit/SKILL.md": {
        "7fb6bbcc76d4449fe9017547bc2955c86f1dce787dcfeb7d49471b99cd855581",
        "1c5d9ded7f922902a0224f0d9dc3cb09d8e4ffd3c46ab4ebd90fb73b977df53b",
    },
    "aec-design-security-systems/SKILL.md": {
        "cc69726bf1d0c60bbddfdde4ec7f17f49861fe8f63d3ecb7ece5bc2b5de0ec24"
    },
}
for rel, previous_sha in {
    "aec-design-kit/SKILL.md": "5c26c0dfba2b609489811e7d26045c2779d631e0bd3b3752b118fc12fbfe5632",
    "aec-design-security-systems/SKILL.md": "146494e11c063f40d61eff55868f34b28f4edeadfbbd73bc1f08538ee6441a34",
    "aec-engineering-design-process/SKILL.md": "63677b60897e2e7995ecb10addba7af824f4a5738d28bbf66c819000fc1fddad",
    "aec-engineering-design-process/references/process.md": "01f077f535a81cded103d5f60b3e2738e5bfce05d8df2cc01b0e10d0517ba681",
}.items():
    previous.setdefault(rel, set()).add(previous_sha)
pending = {}
for rel in (
    "aec-engineering-design-process/SKILL.md",
    "aec-engineering-design-process/agents/openai.yaml",
    "aec-engineering-design-process/references/process.md",
    "aec-design-kit/SKILL.md",
    "aec-design-kit/references/design-tools.md",
    "aec-design-security-systems/SKILL.md",
    "aec-design-security-systems/agents/openai.yaml",
):
    skill = REPO / "skills" / rel
    dst = root / "skills" / rel
    new = skill.read_bytes()
    old_data = dst.read_bytes() if dst.exists() else None
    if old_data == new:
        continue
    if old_data is not None and hashlib.sha256(old_data).hexdigest() not in previous.get(rel, set()):
        raise RuntimeError(f"Локальные изменения в {dst}. Сравните с {skill}")
    pending[dst] = (old_data, new)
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
for dst, (old_data, new) in pending.items():
    dst.parent.mkdir(parents=True, exist_ok=True)
    if (dst.read_bytes() if dst.exists() else None) != old_data:
        raise RuntimeError(f"Файл изменился во время установки {dst}")
    dst.write_bytes(new)
    print("Installed", dst)
print(key, exe)
