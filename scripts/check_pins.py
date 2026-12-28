"""Check the development inventory before building. Emit only a validated digest."""

import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def check_pins(root):
    pins = json.loads((root / "docs/revisions.json").read_bytes())
    for name, directory in (("license-index", "index"), ("commons-engine", "engine")):
        actual = subprocess.check_output(
            ["git", "-C", str(root.parent / directory), "rev-parse", "HEAD"], text=True
        ).strip()
        if actual != pins[name]:
            raise ValueError(f"{name} checkout differs from docs/revisions.json")
    digest = pins["knowledge-sha256"]
    guide = (root / "README.md").read_text(encoding="utf-8")
    documented = re.findall(r"expected canonical knowledge digest for [^\n]+? is `([0-9a-f]+)`", guide)
    if not re.fullmatch("[0-9a-f]{64}", digest) or documented != [digest]:
        raise ValueError("Check the canonical digest in docs/revisions.json and README.md")
    return digest


if __name__ == "__main__":
    print("digest=" + check_pins(ROOT))
