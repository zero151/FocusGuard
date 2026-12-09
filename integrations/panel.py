"""Install or remove the FocusGuard entry while retaining the user's bar layout."""

import json
import os
from pathlib import Path
import tempfile


def panel_change(add):
    path = Path.home() / ".config/omarchy/shell.json"
    if not add and not path.exists():
        return path, None
    original = path.read_bytes() if path.exists() else None
    data = json.loads(original) if original is not None else {}
    layout = data.setdefault("bar", {}).setdefault("layout", {})
    if add and "right" not in layout:
        defaults = Path("/usr/share/omarchy/config/omarchy/shell.json")
        layout["right"] = json.loads(defaults.read_bytes())["bar"]["layout"]["right"]
    found = False
    for entries in layout.values():
        if not isinstance(entries, list):
            continue
        for entry in list(entries):
            if isinstance(entry, dict) and entry.get("id") == "focusguard":
                if add and entry.get("type") != "qml":
                    raise ValueError("Идентификатор focusguard уже занят в панели")
                found = True
                if not add:
                    entries.remove(entry)
    if add and not found:
        layout["right"].append({"id": "focusguard", "type": "qml"})
    if found == add:
        return path, None
    return path, (original, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def apply_change(path, change):
    if change is None:
        return
    original, content = change
    path.parent.mkdir(parents=True, exist_ok=True)
    if (path.read_bytes() if path.exists() else None) != original:
        raise ValueError("Настройки панели изменились. Повторите команду.")
    if original is not None:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix="shell.before-focusguard-",
                                         delete=False) as backup:
            backup.write(original)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(content)
    os.replace(out.name, path)


if __name__ == "__main__":
    apply_change(*panel_change(False))
