#!/usr/bin/env python3
"""Install FocusGuard for the current Omarchy user from ~/focusguard."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

from integrations.panel import apply_change, panel_change
import focusguard

HOME = Path.home()
ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "integrations"
BIN = HOME / ".local/bin"
SHARE = HOME / ".local/share"


def main():
    if ROOT != (HOME / "focusguard").resolve():
        sys.exit("Поместите файлы выпуска в ~/focusguard и запустите python install.py из этой папки.")
    needed = ["python", "systemctl", "systemd-run", "hyprctl", "quickshell", "notify-send"]
    missing = [name for name in needed if not shutil.which(name)]
    if missing:
        sys.exit("Отсутствуют команды: " + ", ".join(missing))
    panel, change = panel_change(True)
    links = {
        BIN / "focusguard": ROOT / "focusguard.py",
        HOME / ".config/omarchy/bar/modules/focusguard.qml": ASSETS / "focusguard.qml",
    }
    for name in ("focusguard-gui", "focusguard-menu", "focusguard-uninstall"):
        links[BIN / name] = ASSETS / name

    config = focusguard.CONFIG
    files = {
        SHARE / "icons/focusguard.svg": (ASSETS / "focusguard.svg").read_bytes(),
        HOME / ".config/systemd/user/focusguard.service": (ASSETS / "focusguard.service").read_bytes(),
    }
    if config.exists():
        focusguard.config()
    else:
        files[config] = (ROOT / "config.example.toml").read_bytes()
    dota = SHARE / "Steam/steamapps/common/dota 2 beta/game/dota"
    gsi = "gamestate_integration_focusguard.cfg"
    if dota.is_dir():
        with (config if config.exists() else ROOT / "config.example.toml").open("rb") as stream:
            port = tomllib.load(stream)["gaming"]["gsi_port"]
        files[dota / "cfg/gamestate_integration" / gsi] = (
            (ASSETS / gsi).read_text().replace(":53000/", f":{port}/").encode()
        )
    executable = str(BIN / "focusguard-gui")
    for char in ('\\', '"', '$', '`'):
        executable = executable.replace(char, '\\' + char)
    executable = executable.replace('%', '%%').replace('\\', '\\\\')
    desktop = (ASSETS / "focusguard.desktop.in").read_text()
    desktop = desktop.replace("@EXECUTABLE@", '"' + executable + '"')
    icon = str(SHARE / "icons/focusguard.svg").replace('\\', '\\\\')
    files[SHARE / "applications/focusguard.desktop"] = desktop.replace("@ICON@", icon).encode()

    for dest, source in links.items():
        if os.path.lexists(dest) and not (dest.is_symlink() and dest.resolve() == source):
            sys.exit(f"Путь уже занят: {dest}")
    for dest, content in files.items():
        if os.path.lexists(dest) and (dest.is_symlink() or not dest.is_file() or dest.read_bytes() != content):
            sys.exit(f"Существующий файл требует ручной сверки: {dest}")

    for dest, content in files.items():
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as out:
                out.write(content)
    for dest, source in links.items():
        if not dest.is_symlink():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(source)
    apply_change(panel, change)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "focusguard.service"], check=True)
    print("FocusGuard установлен. Откройте его через меню приложений или ~/.local/bin/focusguard-gui.")
    if not dota.is_dir():
        print("Dota 2 не найдена в стандартной библиотеке. Настройка GSI описана в README.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Установка не завершена: {error}")
