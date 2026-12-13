"""Read-only checks shared by doctor, install and update on Omarchy."""
from contextlib import closing
import errno
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import time

import focusguard as fg
from integrations import dota
from integrations.panel import panel_change

ROOT = Path(__file__).resolve().parent
BIN = fg.HOME / ".local/bin"
SHARE = fg.HOME / ".local/share"
SERVICE = "focusguard.service"
UNIT = fg.HOME / ".config/systemd/user" / SERVICE
WIDGET = fg.HOME / ".config/omarchy/bar/modules/focusguard.qml"
BAR = Path("/usr/share/omarchy/shell/plugins/bar/BarModel.js")
WAYLAND = Path("/usr/lib/qt6/qml/Quickshell/Wayland")
ERRORS = (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError)


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], check=True, timeout=15,
                          capture_output=True, text=True).stdout


def service():
    try:
        # A missing unit on first install is distinct from an unavailable user bus.
        systemctl("show", "-p", "Version")
        fields = "LoadState,ActiveState,UnitFileState,MainPID,FragmentPath,DropInPaths"
        try:
            output = systemctl("show", SERVICE, "-p", fields)
        except subprocess.CalledProcessError as error:
            if error.returncode != 4 or "LoadState=not-found" not in error.stdout:
                raise
            output = error.stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("Нет связи с systemd. Проверь systemctl --user status в сеансе Omarchy.") from error
    info = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if info.get("LoadState") not in ("loaded", "not-found") or info.get("ActiveState") not in (
            "active", "inactive", "failed"):
        raise ValueError(f"Проверь systemctl --user status {SERVICE} и повтори команду.")
    if info.get("FragmentPath") not in (None, "", str(UNIT)) or info.get("DropInPaths"):
        raise ValueError(f"Обнаружен другой unit или дополнения. Сверь systemctl --user cat {SERVICE}.")
    return info


def owns_port(pid, port):
    if not pid or not pid.isdecimal() or pid == "0":
        return False
    try:
        sockets = set()
        for row in Path("/proc/net/tcp").read_text().splitlines()[1:]:
            fields = row.split()
            if fields[1] == f"0100007F:{port:04X}" and fields[3] == "0A":
                sockets.add(f"socket:[{fields[9]}]")
        for fd in Path(f"/proc/{pid}/fd").iterdir():
            try:
                if str(fd.readlink()) in sockets:
                    return True
            except FileNotFoundError:
                continue
    except OSError:
        pass
    return False


def check_port(info, port):
    if info["ActiveState"] == "active" and owns_port(info.get("MainPID"), port):
        print(f"✓ GSI на 127.0.0.1:{port} принадлежит FocusGuard.")
        return
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen()
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            raise ValueError(f"Порт {port} занят. Проверь ss -ltnp и согласуй gaming.gsi_port "
                             "с URI в CFG Dota 2.") from error
    if info["ActiveState"] == "active":
        raise ValueError(f"Служба не слушает порт {port}. Сверь gaming.gsi_port и CFG, "
                         "после завершения занятий и игр выполни focusguard restart.")
    print(f"✓ Порт GSI {port} свободен.")


def dependencies():
    packages = {"python": "python", "bash": "bash", "systemctl": "systemd",
                "hyprctl": "hyprland", "quickshell": "quickshell", "notify-send": "libnotify"}
    optional = {"pw-play": "звуковых предупреждений", "systemd-run": "игр с таймером", "git": "обновления",
                "foot": "кнопки «Настройки»", "nano": "редактора настроек"}
    for name, purpose in optional.items():
        if not shutil.which(name):
            print(f"⚠ Нет {name} для {purpose}.")
    missing = [name for name in packages if not shutil.which(name)]
    if not Path("/usr/bin/python").is_file() and "python" not in missing:
        missing.append("python")
    if missing:
        raise ValueError("Нет команд " + ", ".join(missing) + ". Установи пакеты через omarchy pkg add "
                         + " ".join(packages[name] for name in missing))
    try:
        subprocess.run(["/usr/bin/python", "-c", "import tomllib"], timeout=3,
                       capture_output=True, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("Для службы обнови /usr/bin/python до Python 3.11 или новее.") from error
    print("✓ Обязательные команды доступны.")


def desktop():
    try:
        subprocess.run(["hyprctl", "version"], check=True, timeout=3, capture_output=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("Открой терминал в сеансе Hyprland и проверь hyprctl version.") from error
    if not BAR.is_file() or "/bar/modules/" not in BAR.read_text():
        raise ValueError("Проверь поддержку пользовательских QML-модулей в Omarchy Shell и обнови Omarchy.")
    if not any(b"/IdleMonitor " in (data := path.read_bytes()) and b"respectInhibitors" in data
               for path in WAYLAND.rglob("*.qmltypes")):
        raise ValueError("Обнови Quickshell до версии с Wayland IdleMonitor и respectInhibitors.")
    print("✓ Hyprland отвечает. Найдены модули панели и IdleMonitor.")


def games():
    try:
        games = list(dota.locations())
    except (OSError, ValueError):
        print("⚠ Steam недоступен. Учёба и спорт работают без игр.")
        return []
    if not games:
        print("⚠ Steam найден, Dota 2 не найдена. Она необязательна.")
    for game in games:
        print(f"✓ Найдена Dota 2 в {game}.")
        if game.resolve() != dota.STANDARD.resolve():
            print("⚠ В дополнительной библиотеке доступен учёт матчей без автовыхода.")
    return games


def database():
    return sqlite3.connect(fg.DB.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)


def timer(cfg):
    if not fg.DB.is_file():
        raise ValueError(f"Нет {fg.DB}. Проверь запуск службы и путь к данным.")
    with closing(database()) as db:
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError("Ошибка проверки SQLite. Сохрани копию базы и проверь диск.")
        row = db.execute("""
            SELECT json_extract(data,'$.mode'), json_extract(data,'$.idle_seen'),
                   json_extract(data,'$.idle'), json_extract(data,'$.active_app')
            FROM state WHERE id=1
        """).fetchone()
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        columns = {r[1] for r in db.execute("PRAGMA table_info(reports)")}
        trigger = db.execute("SELECT 1 FROM sqlite_schema WHERE type='trigger' AND name='sport_from_report'").fetchone()
    if (not row or not trigger or not {"directions", "sport_entries"} <= tables
            or not {"movement", "direction", "early_finish"} <= columns):
        raise ValueError("Схема SQLite неполна. Сделай резервную копию и проверь запуск службы.")
    print("✓ SQLite доступна, быстрая проверка пройдена.")
    mode, seen, idle, app = row
    if mode == "paused":
        print("⚠ Ручная пауза. Нажми «Продолжить».")
    elif mode == "report":
        print("⚠ Таймер ждёт отчёт. Заполни его или продли занятие.")
    elif mode != "studying":
        print("• Сейчас нет занятия. Для проверки нажми «Начать занятие».")
    if not isinstance(seen, (float, int)) or seen <= 0 or not 0 <= time.monotonic() - seen <= 10:
        raise ValueError("Нет свежего сигнала панели за 10 секунд. Проверь виджет FG и Omarchy Shell.")
    print("✓ Сигнал панели свежий.")
    if cfg:
        if idle and cfg["study"]["idle_timeout_seconds"] > 0:
            print("⚠ Обнаружен простой. Подвигай мышью или нажми клавишу.")
        if not app or app not in [name.lower() for name in cfg["study"]["allowed_apps"]]:
            print("⚠ Последнее окно не разрешено. Сверь class в hyprctl activewindow -j "
                  "со списком study.allowed_apps.")
        else:
            print("✓ Последнее окно разрешено для учёбы.")


def doctor():
    failures = []

    def check(function, *args):
        try:
            return function(*args)
        except ERRORS as error:
            failures.append(function.__name__)
            if isinstance(error, sqlite3.Error):
                print(f"✗ SQLite — {error}. Сохрани копию {fg.DB} и проверь состояние службы.")
            else:
                print("✗", error)

    check(dependencies)
    check(desktop)
    cfg = check(fg.config)
    if cfg:
        print(f"✓ Настройки {fg.CONFIG} корректны.")
    info = check(service)
    if info:
        if info["ActiveState"] != "active":
            print(f"✗ Служба не работает. Проверь journalctl --user -u {SERVICE} -b.")
            failures.append("service")
        else:
            print("✓ Служба активна.")
        if info.get("UnitFileState") != "enabled":
            print(f"⚠ Автозапуск выключен. Проверь systemctl --user is-enabled {SERVICE}.")
        if cfg:
            check(check_port, info, cfg["gaming"]["gsi_port"])
    panel = check(panel_change, True)
    if panel:
        if panel[1] or not WIDGET.is_file() or WIDGET.resolve() != ROOT / "integrations/focusguard.qml":
            print("✗ Виджет FG не подключён. Проверь shell.json и повтори python ~/focusguard/install.py.")
            failures.append("widget")
        else:
            print("✓ Виджет подключён.")
    check(timer, cfg)
    for game in games():
        path = dota.destination(game)
        if cfg and (not path.is_file() or check(path.read_bytes) != dota.template(cfg["gaming"]["gsi_port"])):
            print(f"⚠ Сверь {path} с шаблоном и gaming.gsi_port. Если файла нет, повтори установку.")
    return int(bool(failures))
