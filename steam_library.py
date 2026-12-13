"""Read the native Steam library and edit the selected game's LaunchOptions."""

import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path


class LibraryError(ValueError):
    pass


@dataclass
class Field:
    value: object
    start: int
    end: int


def malformed():
    raise LibraryError("Не удалось разобрать формат файла Steam.")


def remember(fields, key, field):
    # Duplicate keys elsewhere in a profile need not prevent reading this game.
    key = key.lower()
    fields[key] = Field(None, 0, 0) if key in fields else field


def child(node, key):
    if not isinstance(node.value, dict):
        malformed()
    entry = node.value.get(key)
    if entry is not None and entry.value is None:
        malformed()
    return entry


def value(node, key, default=""):
    entry = child(node, key)
    if entry is None:
        return default
    if isinstance(entry.value, dict):
        malformed()
    return entry.value


TOKEN = re.compile(rb'\s+|//[^\r\n]*|"(?:\\.|[^"\\])*"|[{}]|[^\s"{}]+')


def text_vdf(data):
    def tokens():
        offset = 3 if data.startswith(b"\xef\xbb\xbf") else 0
        while offset < len(data):
            match = TOKEN.match(data, offset)
            if match is None:
                malformed()
            raw = match[0]
            offset = match.end()
            if not (raw.isspace() or raw.startswith(b"//")):
                yield raw, match.start(), offset

    def decode(raw):
        if raw.startswith(b'"'):
            raw = re.sub(rb'\\(["\\])', rb'\1', raw[1:-1])
        return raw.decode("utf-8", "surrogateescape")

    def fields(start=0, nested=False):
        result = {}
        for raw, _, end in stream:
            if raw == b"}":
                if not nested:
                    malformed()
                return Field(result, start, end)
            if raw == b"{":
                malformed()
            token, begin, end = next(stream, (None, 0, 0))
            if token is None or token == b"}":
                malformed()
            entry = fields(begin, True) if token == b"{" else Field(decode(token), begin, end)
            remember(result, decode(raw), entry)
        if nested:
            malformed()
        return Field(result, start, len(data))

    stream = tokens()
    return fields()


def binary_vdf(data):
    def cstring(pos):
        end = data.find(b"\0", pos)
        if end < 0:
            malformed()
        return data[pos:end].decode("utf-8", "surrogateescape"), end + 1

    def fields(pos):
        start = pos
        result = {}
        while pos < len(data):
            kind = data[pos]
            if kind == 8:
                return Field(result, start, pos + 1)
            key, begin = cstring(pos + 1)
            if kind == 0:
                entry = fields(begin)
            elif kind == 1:
                string, end = cstring(begin)
                entry = Field(string, begin, end)
            elif kind in (2, 3, 4, 6, 7, 10):
                end = begin + (8 if kind in (7, 10) else 4)
                if end > len(data):
                    malformed()
                entry = Field(int.from_bytes(data[begin:end], "little"), begin, end)
            else:
                malformed()
            remember(result, key, entry)
            pos = entry.end
        malformed()

    root = fields(0)
    if root.end != len(data):
        malformed()
    return root


def profile_config(root):
    configs = {p.parent.parent.name: p.parent for p in (root / "userdata").glob("*/config/localconfig.vdf")
               if p.parent.parent.name.isdecimal()}
    login = root / "config/loginusers.vdf"
    if configs and login.is_file():
        users = child(text_vdf(login.read_bytes()), "users")
        if users and isinstance(users.value, dict):
            candidates = []
            for user, entry in users.value.items():
                if user.isdecimal():
                    rank = (value(entry, "mostrecent") == "1", int(value(entry, "timestamp", "0")))
                    candidates.append((rank, str(int(user) & 0xffffffff)))
            candidates.sort(reverse=True)
            if candidates and (len(candidates) == 1 or candidates[0][0] > candidates[1][0]):
                if candidates[0][1] in configs:
                    return configs[candidates[0][1]]
    elif len(configs) == 1:
        return next(iter(configs.values()))
    raise LibraryError("Открой Steam и войди в нужный профиль, затем обнови библиотеку.")


def steam_root(home):
    for path in (home / ".local/share/Steam", home / ".steam/steam", home / ".steam/root"):
        if (path / "steamapps").is_dir():
            return path.resolve()
    raise LibraryError("Библиотека Steam не найдена. Открой установленный клиент Steam.")


APP_PATH = ("userlocalconfigstore", "software", "valve", "steam", "apps")


def follow(node, keys):
    for key in keys:
        node = child(node, key)
        if node is None:
            break
    return node


def library_paths(root):
    libraries = {root}
    folders = root / "steamapps/libraryfolders.vdf"
    if folders.exists():
        entries = child(text_vdf(folders.read_bytes()), "libraryfolders")
        if entries is None or not isinstance(entries.value, dict):
            malformed()
        for key, entry in entries.value.items():
            if key.isdecimal():
                path = value(entry, "path") if isinstance(entry.value, dict) else entry.value
                if isinstance(path, str) and Path(path).is_absolute():
                    libraries.add(Path(path))
    return [root, *sorted(libraries - {root})]


def installed_games(root):
    for base in library_paths(root):
        for manifest in sorted((base / "steamapps").glob("appmanifest_*.acf")):
            info = child(text_vdf(manifest.read_bytes()), "appstate")
            if info is None:
                continue
            appid, name = value(info, "appid"), value(info, "name")
            if not (appid.isdecimal() and manifest.stem == "appmanifest_" + appid and name):
                continue
            if re.match(r"^(?:Proton (?:Experimental|Hotfix|EasyAntiCheat Runtime|BattlEye Runtime|\d)|Steam Linux Runtime|Steamworks Common Redistributables|Steamworks Shared)", name, re.I):
                continue
            yield appid, name


def wrapper_mode(options, executable):
    if not isinstance(options, str):
        malformed()
    try:
        words = shlex.split(options)
    except ValueError:
        return None
    for i, word in enumerate(words):
        if word in (str(executable), "focusguard") and words[i+2:i+4] == ["--", "%command%"]:
            return {"launch": "matches", "launch-timed": "time"}.get(words[i+1])
    return None


def wrapped_options(options, executable):
    try:
        words = shlex.split(options)
    except ValueError:
        raise LibraryError("Проверь кавычки в параметрах запуска этой игры в Steam.") from None
    if any(Path(word).name == "focusguard" or ("focusguard" in word and "%command%" in word)
           for word in words):
        raise LibraryError("В параметрах уже есть другая команда FocusGuard. Проверь её в Steam.")
    prefix = shlex.quote(str(executable)) + " launch-timed -- "
    if "%command%" in options:
        if options.count("%command%") != 1 or "%command%" not in words or not re.search(r"(?<!\S)%command%(?!\S)", options):
            raise LibraryError("Для автоматического подключения нужен один отдельный аргумент %command% в параметрах запуска.")
        return options.replace("%command%", prefix + "%command%")
    return prefix + "%command%" + (" " + options if options else "")


@dataclass
class Game:
    key: str
    name: str
    mode: str
    options: str
    path: Path
    fields: tuple

    def public(self, executable):
        return {"key": self.key, "name": self.name, "mode": self.mode,
                "connected": wrapper_mode(self.options, executable) == self.mode}


class Library:
    def __init__(self, home):
        self.home = home
        self.executable = home / ".local/bin/focusguard"
        root = steam_root(home)
        cfg = profile_config(root)
        profile = hashlib.sha256(os.fsencode(cfg)).hexdigest()[:16]
        self.games = {}
        self.files = {}

        def read(path, parser):
            data = path.read_bytes()
            parsed = parser(data)
            self.files[path] = data, parsed
            return parsed

        local = cfg / "localconfig.vdf"
        account = read(local, text_vdf)
        if child(account, APP_PATH[0]) is None:
            malformed()
        for appid, name in installed_games(root):
            fields = (*APP_PATH, appid)
            entry = follow(account, fields)
            options = value(entry, "launchoptions") if entry else ""
            key = f"{profile}:app:{appid}"
            self.games[key] = Game(key, name, "matches" if appid == "570" else "time", options, local, fields)
        shortcuts = cfg / "shortcuts.vdf"
        if shortcuts.exists():
            entries = child(read(shortcuts, binary_vdf), "shortcuts")
            if entries is None or not isinstance(entries.value, dict):
                malformed()
            for index, entry in entries.value.items():
                appid, name = value(entry, "appid"), value(entry, "appname")
                if not isinstance(appid, int) or not name:
                    continue
                exe = value(entry, "exe")
                if not isinstance(name, str) or not isinstance(exe, str):
                    malformed()
                if name.lower().endswith(".exe") and "dyinglight2" in re.sub(r"[\W_]", "", exe.lower()):
                    name = "Dying Light 2"
                key = f"{profile}:shortcut:{appid}"
                if key in self.games:
                    raise LibraryError("В библиотеке Steam найдены ярлыки с одинаковым идентификатором.")
                self.games[key] = Game(key, name, "time", value(entry, "launchoptions"),
                                       shortcuts, ("shortcuts", index))

    def listing(self):
        return sorted((g.public(self.executable) for g in self.games.values()),
                      key=lambda g: (g["mode"] != "matches", g["name"].casefold(), g["key"]))


def quoted(string):
    return b'"' + string.encode("utf-8", "surrogateescape").replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


def edit_options(data, root, game, options):
    keys = (*game.fields, "launchoptions")
    parent = root
    for i, key in enumerate(keys):
        field = child(parent, key)
        if field is None:
            break
        parent = field
    else:
        if not isinstance(field.value, str):
            malformed()
        encoded = options.encode("utf-8", "surrogateescape") + b"\0" if game.path.name == "shortcuts.vdf" else quoted(options)
        return data[:field.start] + encoded + data[field.end:]

    pos = parent.end - 1
    if game.path.name == "shortcuts.vdf":
        if key != "launchoptions":
            malformed()
        addition = b"\x01LaunchOptions\0" + options.encode("utf-8", "surrogateescape") + b"\0"
    else:
        newline = b"\r\n" if b"\r\n" in data else b"\n"
        line = data[data.rfind(b"\n", 0, pos) + 1:pos]
        indent = line if not line.strip() else b""
        level = indent + b"\t"
        lines = []
        for missing in keys[i:-1]:
            lines.extend((level + quoted(missing), level + b"{"))
            level += b"\t"
        lines.append(level + b'"LaunchOptions"\t\t' + quoted(options))
        for _ in keys[i:-1]:
            level = level[:-1]
            lines.append(level + b"}")
        pos -= len(indent)
        addition = (b"" if pos and data[pos-1:pos] == b"\n" else newline) + newline.join(lines) + newline
    return data[:pos] + addition + data[pos:]


def steam_running(home):
    # The FIFO also works when Steam's PID isn't visible in this process namespace.
    pipe = home / ".steam/steam.pipe"
    if pipe.is_fifo():
        try:
            fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ENXIO):
                raise
        else:
            os.close(fd)
            return True
    for proc in Path("/proc").glob("[0-9]*/comm"):
        try:
            if proc.stat().st_uid == os.getuid() and proc.read_bytes().strip() == b"steam":
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    # A host PID file cannot be verified against a container's private process list.
    if (home / ".steam/steam.pid").exists() and Path("/proc/1/comm").read_text().strip() not in ("systemd", "init"):
        raise LibraryError("Из этого сеанса нельзя проверить выход Steam. Открой FocusGuard в сеансе рабочего стола.")
    return False


WAIT = {"status": "waiting", "message": "Выйди из Steam через меню Steam → Выход. Оставь это окно открытым — игра подключится после выхода."}


def connect_game(home, key):
    lockdir = home / ".local/share/focusguard"
    lockdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (lockdir / "steam-library.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lib = Library(home)
        game = lib.games.get(key)
        if game is None:
            raise LibraryError("Игра или профиль изменились. Обнови библиотеку и выбери игру снова.")
        if game.mode == "matches":
            raise LibraryError("У Dota 2 действует отдельный учёт по матчам.")
        if wrapper_mode(game.options, lib.executable) == "time":
            return {"status": "connected", "message": "Игра уже подключена."}
        options = wrapped_options(game.options, lib.executable)
        if steam_running(home):
            return WAIT
        original, parsed = lib.files[game.path]
        updated = edit_options(original, parsed, game, options)
        target = game.path.resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix=".focusguard-", dir=target.parent) as directory:
            staging = Path(directory)
            replacement = staging / "new"
            snapshot = staging / "original"
            for path, data, mode in ((snapshot, original, 0o600),
                                     (replacement, updated, stat.S_IMODE(target.stat().st_mode))):
                with path.open("xb") as stream:
                    os.fchmod(stream.fileno(), mode)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            if steam_running(home):
                return WAIT
            if target.read_bytes() != original:
                raise LibraryError("Steam обновил файл во время подключения. Попробуй ещё раз.")
            backup = target.with_name(target.name + staging.name + ".bak")
            os.link(snapshot, backup)
            try:
                os.replace(replacement, target)
            except OSError:
                backup.unlink()
                raise
        return {"status": "connected", "message": "Игра подключена. Теперь её можно запускать из Steam."}


def command(args, home):
    try:
        if args == ["steam-games"]:
            result = {"games": Library(home).listing()}
        elif len(args) == 2 and args[0] == "steam-connect":
            result = connect_game(home, args[1])
        else:
            raise LibraryError("Выбери игру в библиотеке FocusGuard.")
    except (OSError, ValueError, RecursionError) as error:
        message = str(error) if isinstance(error, LibraryError) else "Не удалось прочитать или сохранить библиотеку Steam. Проверь доступ к её файлам."
        print(json.dumps({"status": "error", "message": message}))
        return 1
    print(json.dumps(result))
    return 0
