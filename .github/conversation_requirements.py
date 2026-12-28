"""Print what the installed Home Assistant's own voice agent needs, one per line.

Home Assistant installs these at run time; its test package does not bring them. Read from
Home Assistant itself, so the versions always match (tests/test_assist.py).
"""

import json
from pathlib import Path

import homeassistant.components

manifest = Path(homeassistant.components.__path__[0]) / "conversation" / "manifest.json"
print("\n".join(json.loads(manifest.read_text(encoding="utf-8"))["requirements"]))
