"""Build the portable source kit from an explicit set of deliverables."""

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from aec_design_kit import storage

root = storage.REPO
files = [
    root / i
    for i in [
        "README.md",
        "pyproject.toml",
        "uv.lock",
        ".python-version",
        ".gitignore",
        ".gitattributes",
        "native/Commands.cs",
        "native/DesignKit.csproj",
        "skills/aec-design-kit/SKILL.md",
        "skills/aec-design-kit/references/design-tools.md",
        "skills/aec-design-kit/references/sheet-review.md",
        "skills/aec-design-kit/references/volume-review.md",
        "skills/aec-design-security-systems/SKILL.md",
        "skills/aec-design-security-systems/agents/openai.yaml",
        "skills/aec-engineering-design-process/SKILL.md",
        "skills/aec-engineering-design-process/agents/openai.yaml",
        "skills/aec-engineering-design-process/references/process.md",
        "examples/coordination.json",
        "examples/panels.json",
        "examples/networks.json",
    ]
]
for pattern in [
    "src/aec_design_kit/*.py",
    "src/aec_design_kit/aliases.json",
    "src/aec_design_kit/topologies.json",
    "src/sp_mcp/*.py",
    "src/equipment_catalog_mcp/*.py",
    "licenses/sp-mcp.txt",
    "THIRD_PARTY.md",
    "tests/*.py",
    "tests/catalog/*.py",
    "tests/sp/*.py",
    "scripts/*.py",
    "examples/office.json",
    "examples/outlet.json",
    "library/CATALOG.md",
]:
    files.extend(root.glob(pattern))
for name in [
    "eom-control",
    "eom-power",
    "security-plan",
    "sks-equipment",
    "sks-plan",
    "symbols-ak",
    "symbols-eom",
    "symbols-extra-dm",
    "symbols-extra-eom",
    "symbols-extra-os",
    "symbols-extra-sks",
    "symbols-os",
    "symbols-sks",
    "symbols-skud",
    "symbols-sot",
    "symbols-soue",
    "symbols-sps",
]:
    p = root / "library" / (name + ".dwg")
    meta = p.with_suffix(".json")
    data = json.loads(meta.read_text("utf8"))
    if storage.sha(p) != data["sha256"]:
        raise ValueError(p.name)
    files.extend([meta, p])
out = root / "dist" / "aec-design-kit-mcp.zip"
out.parent.mkdir(exist_ok=True)
with ZipFile(out, "w", compression=ZIP_DEFLATED) as z:
    for f in sorted(files):
        if not f.is_file() or f.is_symlink():
            raise FileNotFoundError(f)
        z.write(f, Path("aec-design-kit-mcp") / f.relative_to(root))
with ZipFile(out) as z:
    assert z.testzip() is None
print(out, len(files), storage.sha(out))
