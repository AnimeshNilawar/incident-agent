"""Load .env for local runs. Cloud Run sets real env vars, which win.

Import this before any module that reads os.environ at import time.
"""

import os
from pathlib import Path

_path = Path(__file__).parent / ".env"
if _path.exists():
    for _line in _path.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _key, _value = _line.split("=", 1)
            os.environ.setdefault(_key.strip(), _value.strip())
