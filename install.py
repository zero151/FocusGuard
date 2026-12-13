#!/usr/bin/env python3
"""Install FocusGuard for the current Omarchy user from ~/focusguard."""
import sys

if sys.version_info < (3, 11):
    sys.exit("FocusGuard требует Python 3.11 или новее. Обнови Python в Omarchy.")

from contextlib import ExitStack
import fcntl
import os
import time
from typing import NamedTuple

import focusguard as fg
from integrations import dota
from integrations.panel import apply_change, panel_change, replace_file
from maintenance import (BIN, ERRORS, ROOT, SERVICE, SHARE, UNIT, WIDGET, check_port,
                         dependencies, desktop, doctor, games, owns_port, service, systemctl)

ASSETS = ROOT / "integrations"


def links(root=ROOT):
    paths = {BIN / "focusguard": root / "focusguard.py", WIDGET: root / "integrations/focusguard.qml"}
    for name in ("focusguard-gui", "focusguard-menu", "focusguard-uninstall"):
        paths[BIN / name] = root / "integrations" / name
    return paths


def managed_files():
    executable = str(BIN / "focusguard-gui")
    for char in ('\\', '"', '$', '`'):
        executable = executable.replace(char, '\\' + char)
    executable = executable.replace('%', '%%').replace('\\', '\\\\')
    desktop = (ASSETS / "focusguard.desktop.in").read_text()
    desktop = desktop.replace("@EXECUTABLE@", '"' + executable + '"')
    icon = str(SHARE / "icons/focusguard.svg").replace('\\', '\\\\')
    return {
        SHARE / "icons/focusguard.svg": (ASSETS / "focusguard.svg").read_bytes(),
        UNIT: (ASSETS / SERVICE).read_bytes(),
        SHARE / "applications/focusguard.desktop": desktop.replace("@ICON@", icon).encode(),
    }


class Plan(NamedTuple):
    service: dict
    port: int
    panel: os.PathLike
    change: tuple | None
    files: dict


def plan(previous=None, target=ROOT):
    print("1. Проверка перед установкой")
    dependencies()
    desktop()
    info = service()
    print("✓ Пользовательский systemd доступен.")
    panel, change = panel_change(True)
    print(f"✓ Проверена панель {panel}.")
    existing = fg.CONFIG.exists()
    example = ROOT / "config.example.toml"
    cfg = fg.config(fg.CONFIG if existing else example)
    port = cfg["gaming"]["gsi_port"]
    check_port(info, port)
    files = managed_files()
    if not existing:
        files[fg.CONFIG] = example.read_bytes()
    for game in games():
        path = dota.destination(game)
        content = dota.template(port)
        try:
            if os.path.lexists(path):
                if path.is_symlink() or not path.is_file() or path.read_bytes() != content:
                    print(f"⚠ Оставлен существующий {path}. Сверь URI с gaming.gsi_port = {port}.")
            elif os.access(game, os.W_OK):
                files[path] = content
            else:
                print(f"⚠ Нет прав на запись в {game}. Настрой GSI вручную.")
        except OSError as error:
            print(f"⚠ Проверь GSI вручную — {error}")
    if not (ROOT / "ui/shell.qml").is_file():
        raise ValueError("В выпуске отсутствует ui/shell.qml.")
    for dest, source in links().items():
        if not source.is_file() or (dest != WIDGET and not os.access(source, os.X_OK)):
            raise ValueError(f"Восстанови файл выпуска и права доступа — {source}")
    for dest, source in links(target).items():
        if os.path.lexists(dest) and not (dest.is_symlink() and dest.resolve() == source):
            raise ValueError(f"Путь уже занят — {dest}. Сверь его с {source}.")
    for dest, content in files.items():
        if os.path.lexists(dest) and (dest.is_symlink() or not dest.is_file() or
                                      dest.read_bytes() != (previous or {}).get(dest, content)):
            raise ValueError(f"Существующий файл требует ручной сверки — {dest}")
    if info["ActiveState"] == "active" and not UNIT.exists():
        raise ValueError(f"Служба активна без {UNIT}. Проверь systemctl --user cat {SERVICE}.")
    if (BIN / "focusguard").is_symlink() and previous is None:
        print("✓ FocusGuard уже установлен. Проверим интеграции. Для новой версии — focusguard update.")
    return Plan(info, port, panel, change, files)


def recover(function, *args):
    try:
        function(*args)
    except ERRORS as error:
        print(f"⚠ Не удалось завершить откат ({function.__name__}) — {error}", file=sys.stderr)


def restore(path, expected, original):
    if path.is_symlink() or path.read_bytes() != expected:
        raise ValueError(f"{path} изменён во время установки. Проверь вручную.")
    if original is None:
        path.unlink()
    else:
        replace_file(path, original)


def unlink(path, target):
    if path.is_symlink() and path.readlink() == target:
        path.unlink()


def ready(port):
    for _ in range(25):
        info = service()
        if info["ActiveState"] == "active" and owns_port(info.get("MainPID"), port):
            return
        time.sleep(0.2)
    raise ValueError(f"Служба не открыла порт {port}. Проверь journalctl --user -u {SERVICE} -b.")


def install(undo, prepared, previous=None, target=ROOT):
    info, port, panel, change, files = prepared
    active = info["ActiveState"] == "active"
    enabled = info.get("UnitFileState") == "enabled"
    print("\n2. Подключение FocusGuard")
    undo.callback(recover, systemctl, "daemon-reload")
    for dest, content in files.items():
        if dest.exists():
            old = (previous or {}).get(dest, content)
            if dest.is_symlink() or dest.read_bytes() != old:
                raise ValueError(f"{dest} изменён во время установки.")
            if old != content:
                replace_file(dest, content)
                undo.callback(recover, restore, dest, content, old)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            replace_file(dest, content, create=True)
            undo.callback(recover, restore, dest, content, None)
            if dest.name == dota.NAME:
                print(f"✓ Настроен GSI — {dest}.")
    print(f"✓ Настройки готовы — {fg.CONFIG}.")
    for dest, source in links(target).items():
        if dest.is_symlink():
            if dest.resolve() != source:
                raise ValueError(f"{dest} изменён во время установки.")
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(source)
            undo.callback(recover, unlink, dest, source)
    apply_change(panel, change)
    if change:
        undo.callback(recover, restore, panel, change[1], change[0])
    print("✓ Виджет и ярлык подключены.")
    systemctl("daemon-reload")
    if previous is None:
        if not enabled:
            undo.callback(recover, systemctl, "disable", SERVICE)
            systemctl("enable", SERVICE)
        if not active:
            undo.callback(recover, systemctl, "stop", SERVICE)
            systemctl("start", SERVICE)
        ready(port)
        if service().get("UnitFileState") != "enabled":
            raise ValueError("Не удалось включить автозапуск. Проверь пользовательский systemd.")
        print("✓ Автозапуск включён, служба слушает порт GSI.")


def run(command):
    try:
        if command == "doctor":
            return doctor()
        if ROOT != (fg.HOME / "focusguard").resolve():
            raise ValueError("Помести файлы выпуска в ~/focusguard и запусти python install.py из этой папки.")
        with ExitStack() as undo:
            lock = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
            undo.callback(os.close, lock)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Установка или обновление уже выполняется.") from None
            if command == "update":
                from updater import update
                update()
            else:
                install(undo, plan())
                print("\nОткрой FocusGuard через меню или значок FG. Нажми «Начать занятие» "
                      "и перейди в Firefox. Через несколько секунд проверь таймер на панели.")
            undo.pop_all()
            os.close(lock)
        return 0
    except (KeyboardInterrupt, EOFError):
        print("Действие отменено.", file=sys.stderr)
    except ERRORS as error:
        print(f"✗ {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(run("install"))
