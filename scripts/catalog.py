"""Register local drawings one at a time without copying their content into Git."""

import json
import sys
from pathlib import Path

from aec_design_kit.cad import drawings, index
from aec_design_kit.storage import sha

existing = {(d["label"], d["path"], d["sha"]) for d in drawings()}
for item in json.loads(Path(sys.argv[1]).read_text("utf-8-sig")):
    p = Path(item["path"]).resolve()
    if (item["label"], str(p), sha(p)) in existing:
        continue
    print(index(str(p), item["label"]), flush=True)
