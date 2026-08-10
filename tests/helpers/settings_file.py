"""Write a settings dict to a tmp `setting.json` for the app settings tests."""

from __future__ import annotations

import json


def _write(tmp_path, data: dict):
    path = tmp_path / "setting.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path
