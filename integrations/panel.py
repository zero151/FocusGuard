"""Install or remove the FocusGuard entry while retaining the user's bar layout."""

import json
import os
from pathlib import Path
import tempfile

DEFAULTS = Path("/usr/share/omarchy/config/omarchy/shell.json")


def read_layout(path, content):
    try:
        data = json.loads(content)
        layout = data.setdefault("bar", {}).setdefault("layout", {})
        if not isinstance(layout, dict) or not isinstance(layout.get("right", []), list):
            raise ValueError("ожидается массив bar.layout.right")
        return data, layout
    except (ValueError, AttributeError, TypeError) as error:
        raise ValueError(
            f"{path} — {error}. Исправь JSON или восстанови файл из копии shell.before-focusguard-*."
        ) from error


def panel_change(add):
    path = Path.home() / ".config/omarchy/shell.json"
    if not add and not path.exists():
        return path, None
    original = path.read_bytes() if path.exists() else None
    data, layout = read_layout(path, original if original is not None else b"{}")
    found = False
    for entries in layout.values():
        if not isinstance(entries, list):
            continue
        for entry in list(entries):
            if entry == "focusguard" or isinstance(entry, dict) and entry.get("id") == "focusguard":
                if add and (found or not isinstance(entry, dict) or entry.get("type") != "qml"
                            or entry.get("source")):
                    raise ValueError(f"{path} — идентификатор focusguard уже занят в панели")
                found = True
                if not add:
                    entries.remove(entry)
    if found == add:
        return path, None
    if path.is_symlink():
        raise ValueError(f"{path} — ссылка. Измени bar.layout вручную, сохранив ссылку.")
    if add:
        if "right" not in layout:
            _, defaults = read_layout(DEFAULTS, DEFAULTS.read_bytes())
            if "right" not in defaults:
                raise ValueError(f"{DEFAULTS} — нет bar.layout.right. Проверь версию Omarchy Shell.")
            layout["right"] = defaults["right"]
        layout["right"].append({"id": "focusguard", "type": "qml"})
    return path, (original, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def replace_file(path, content, *, create=False):
    """Publish only a complete write. A new file must never replace a concurrent edit."""
    mode = 0o600 if create else path.stat().st_mode & 0o777
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            out.write(content)
            os.fchmod(out.fileno(), mode)
        if create:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def apply_change(path, change):
    if change is None:
        return
    original, content = change
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or (path.read_bytes() if path.exists() else None) != original:
        raise ValueError("Настройки панели изменились. Повтори команду.")
    if original is not None and content is not None:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix="shell.before-focusguard-",
                                         delete=False) as backup:
            backup.write(original)
    if content is None:
        path.unlink()
    else:
        replace_file(path, content, create=original is None)


if __name__ == "__main__":
    apply_change(*panel_change(False))
