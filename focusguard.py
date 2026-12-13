#!/usr/bin/env python3

import sys

if sys.version_info < (3, 11):
    sys.exit("FocusGuard требует Python 3.11 или новее. Обнови Python в Omarchy.")

import json
import math
import re
import os
import signal
import socket
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import sqlite3
import subprocess
import time
import tomllib
import uuid

from collections import Counter
from contextlib import closing
from pathlib import Path
from datetime import date, datetime, timedelta

HOME = Path.home()
CONFIG = HOME / ".config/focusguard/config.toml"
DATA = HOME / ".local/share/focusguard"
DB = DATA / "focusguard.db"
NOTIFY_TIMEOUT = 3
GAME_WARNING_RETRY_SECONDS = 15
DEFAULT_DIRECTION = "Администрирование Linux"



class ConfigError(ValueError):
    """An unreadable or invalid setting in the user's TOML file."""


def config(path=None):
    path = CONFIG if path is None else path
    try:
        with path.open("rb") as stream:
            cfg = tomllib.load(stream)
    except (OSError, ValueError) as error:
        raise ConfigError(f"Ошибка чтения {path}: {error}") from error

    def setting(section, key, default=None):
        table = cfg.get(section)
        if not isinstance(table, dict) or (key not in table and default is None):
            raise ConfigError(f"В настройках отсутствует {section}.{key}")
        return table.get(key, default)

    cfg.setdefault("general", {})
    if type(setting("general", "show_overachievement", True)) is not bool:
        raise ConfigError("general.show_overachievement должен быть true или false")

    cfg.setdefault("sport", {})
    numeric = (
        # Section, key, default, accepted types, minimum, maximum
        ("study", "session_minutes", None, (int, float), 0, None),
        ("study", "weekly_goal_minutes", 300, (int,), 1, 7 * 24 * 60),
        ("study", "extension_minutes", 10, (int, float), None, None),
        ("study", "idle_timeout_seconds", None, (int, float), None, None),
        ("study", "movement_reps", 5, (int,), None, None),
        ("sport", "weekly_goal_repetitions", 100, (int,), 1, 2**63 - 1),
        ("gaming", "daily_match_limit", None, (int,), 0, None),
        ("gaming", "matches_per_session", None, (int,), 0, None),
        ("gaming", "game_minutes_per_session", 30, (int,), 1, None),
        ("gaming", "gsi_port", None, (int,), 1, 65535),
        ("gaming", "reconnect_grace_minutes", 15, (int, float), None, None),
        ("notifications", "reminder_interval_minutes", None, (int, float), None, None),
    )
    for section, key, default, types, lower, upper in numeric:
        value = setting(section, key, default)
        if (type(value) not in types or (isinstance(value, float) and not math.isfinite(value))
                or (lower is not None and value < lower)
                or (upper is not None and value > upper)):
            raise ConfigError(f"Недопустимое значение {section}.{key}")

    if type(setting("gaming", "auto_close_enabled", False)) is not bool:
        raise ConfigError("gaming.auto_close_enabled должен быть true или false")
    delay = setting("gaming", "auto_close_delay_seconds", 10)
    if type(delay) is not int or not 1 <= delay <= 86400:
        raise ConfigError("gaming.auto_close_delay_seconds должен быть целым числом от 1 до 86400")

    apps = setting("study", "allowed_apps")
    if not isinstance(apps, list) or not all(isinstance(app, str) and app for app in apps):
        raise ConfigError("study.allowed_apps должен содержать список классов окон")
    goal_direction = setting("study", "weekly_goal_direction", "")
    if not isinstance(goal_direction, str):
        raise ConfigError("study.weekly_goal_direction требует названия направления")
    cfg["study"]["weekly_goal_direction"] = " ".join(goal_direction.split())
    exercise = setting("sport", "weekly_goal_exercise", "")
    if not isinstance(exercise, str):
        raise ConfigError("sport.weekly_goal_exercise требует названия упражнения")
    cfg["sport"]["weekly_goal_exercise"] = " ".join(exercise.split())
    directions = setting("study", "directions", [])
    if not isinstance(directions, list) or not all(isinstance(name, str) and name.strip() for name in directions):
        raise ConfigError("study.directions должен содержать список непустых названий")
    cfg["study"]["directions"] = [" ".join(name.split()) for name in directions]
    if not isinstance(setting("notifications", "enabled"), bool):
        raise ConfigError("notifications.enabled должен быть true или false")
    for key in ("quiet_hours_start", "quiet_hours_end"):
        clock = setting("notifications", key)
        if not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
            raise ConfigError(f"notifications.{key} требует времени в формате ЧЧ:ММ")
    return cfg


def migrate_sport_entries(db):
    """Run inside the schema transaction, after reports.movement exists."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS sport_entries (
            id INTEGER PRIMARY KEY,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            exercise TEXT NOT NULL,
            repetitions INTEGER NOT NULL CHECK (typeof(repetitions) = 'integer' AND repetitions > 0),
            source_report_id INTEGER UNIQUE
        )
    """)
    # Historical clients wrote precisely f"{reps} отжиманий" for confirmed sets.
    # Round-trip the number so SQLite cannot turn a partial match into a set.
    copy_pushups = """
        INSERT INTO sport_entries(created_at, exercise, repetitions, source_report_id)
        SELECT created_at, 'Отжимания', CAST(movement AS INTEGER), id FROM reports
        WHERE CAST(movement AS INTEGER) > 0
          AND movement = CAST(movement AS INTEGER) || ' отжиманий'
    """
    on_duplicate = " ON CONFLICT(source_report_id) DO NOTHING"
    db.execute(copy_pushups + on_duplicate)
    # An already-open form can still submit a legacy report after the backfill.
    db.execute(f"""
        CREATE TRIGGER IF NOT EXISTS sport_from_report AFTER INSERT ON reports BEGIN
            {copy_pushups} AND id = NEW.id {on_duplicate};
        END
    """)


def connect():
    DATA.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=10)
    try:
        # Two new processes may both try to switch a fresh file to WAL.
        deadline = time.monotonic() + 10
        while True:
            try:
                db.execute("PRAGMA journal_mode=WAL").fetchone()
                break
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

        columns = {row[1] for row in db.execute("PRAGMA table_info(reports)")}
        schema_objects = {row[0] for row in db.execute("""
            SELECT name FROM sqlite_schema
            WHERE (type='table' AND name IN ('state', 'directions', 'sport_entries'))
               OR (type='trigger' AND name='sport_from_report')
        """)}
        previous_schema_ready = (
            {"movement", "direction"} <= columns
            and schema_objects == {"state", "directions", "sport_entries", "sport_from_report"}
            and db.execute("SELECT 1 FROM state WHERE id=1").fetchone() is not None
        )
        if previous_schema_ready and "early_finish" in columns:
            return db

        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                seconds INTEGER NOT NULL,
                summary TEXT NOT NULL,
                movement TEXT NOT NULL DEFAULT '',
                direction TEXT NOT NULL DEFAULT '',
                early_finish INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Recheck under the write lock in case another client migrated first.
        columns = {row[1] for row in db.execute("PRAGMA table_info(reports)")}
        if "movement" not in columns:
            db.execute("ALTER TABLE reports ADD COLUMN movement TEXT NOT NULL DEFAULT ''")
        if "direction" not in columns:
            db.execute("ALTER TABLE reports ADD COLUMN direction TEXT NOT NULL DEFAULT ''")
        if "early_finish" not in columns:
            db.execute("ALTER TABLE reports ADD COLUMN early_finish INTEGER NOT NULL DEFAULT 0")
        if previous_schema_ready:
            # Adding only early_finish must not reimport TOML directions or old exercise sets.
            db.commit()
            return db
        migrate_sport_entries(db)
        db.execute("CREATE TABLE IF NOT EXISTS directions (name_key TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL)")
        remember_direction(db, DEFAULT_DIRECTION)
        for name, in db.execute("""
            SELECT direction FROM reports WHERE direction <> ''
            GROUP BY direction ORDER BY MIN(id)
        """):
            remember_direction(db, name)
        initial = {
            "date": date.today().isoformat(), "elapsed": 0, "mode": "locked",
            "credits": 0, "matches_today": 0, "rest_day": False,
        }
        db.execute("INSERT OR IGNORE INTO state VALUES (1, ?)", (json.dumps(initial),))
        db.commit()
        return db
    except Exception:
        db.close()
        raise


def load_state(db):
    state = json.loads(
        db.execute(
            "SELECT data FROM state WHERE id=1"
        ).fetchone()[0]
    )

    today = date.today().isoformat()

    if state["date"] != today:
        state.update(
            date=today,
            credits=0,
            matches_today=0,
            rest_day=False
        )

        if state["mode"] == "unlocked":
            state["mode"] = "locked"

    return state


def save_state(db, state):
    db.execute(
        "UPDATE state SET data=? WHERE id=1",
        (json.dumps(state),)
    )
    db.commit()


def run_notification_command(args):
    try:
        result = subprocess.run(args, timeout=NOTIFY_TIMEOUT, stdout=subprocess.PIPE, text=True)
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def notify(message, cfg):
    return (cfg["notifications"]["enabled"]
            and run_notification_command(["notify-send", "FocusGuard", message]) is not None)


def active_app():
    try:
        result = subprocess.run(
            ["hyprctl", "activewindow", "-j"],
            capture_output=True,
            text=True,
            timeout=2,
            check=True
        )

        window = json.loads(result.stdout)
        app = window.get("class") if isinstance(window, dict) else None
        return app.lower() if isinstance(app, str) else ""

    except (
        OSError,
        ValueError,
        subprocess.SubprocessError
    ):
        return ""


def allowed_activity(cfg):
    app = active_app()

    allowed = [
        name.lower()
        for name in cfg["study"]["allowed_apps"]
    ]

    return app in allowed




def reconnect_allowed(state, cfg):
    grace = cfg["gaming"].get("reconnect_grace_minutes", 15)
    age = time.time() - state.get("match_last_seen", 0)

    return (
        bool(state.get("active_match_id"))
        and 0 <= age <= grace * 60
        and grace > 0
    )


def can_launch(state, cfg):
    if state["rest_day"]:
        return True

    if reconnect_allowed(state, cfg):
        return True

    return (
        state["credits"] > 0
        and state["matches_today"]
        < cfg["gaming"]["daily_match_limit"]
    )


def interface_state(state, cfg):
    output = dict(state)
    output["auto_close_pending"] = (
        "auto_close_until" in state and state["auto_close_until"] > time.monotonic()
    )
    output["reconnect_allowed"] = reconnect_allowed(state, cfg)
    output["can_launch"] = can_launch(state, cfg)
    output["target"] = (
        state.get("next_checkpoint")
        or cfg["study"]["session_minutes"] * 60
    )
    output["extension_minutes"] = cfg["study"].get(
        "extension_minutes", 10
    )
    output["daily_limit"] = cfg["gaming"]["daily_match_limit"]
    return output


def launch():
    args = sys.argv[2:]

    if args and args[0] == "--":
        args.pop(0)

    if not args:
        sys.exit("Не указана команда запуска")

    db = connect()
    state = load_state(db)
    db.close()

    cfg = config()
    if not can_launch(state, cfg):
        notify("Дота заблокирована. Проверь учебный и игровой лимиты.", cfg)
        sys.exit(1)

    os.execvp(args[0], args)



def can_finish_early(db, state):
    if (state["mode"] not in ("studying", "paused") or state.get("study_goal_met")
            or state["elapsed"] < 1):
        return False
    return db.execute("""
        SELECT 1 FROM reports WHERE early_finish = 0 AND date(created_at, 'localtime') = ?
        ORDER BY id DESC LIMIT 1
    """, (state["date"],)).fetchone() is not None


def game_seconds(db, state, cfg):
    if state.get("game_time_date") == state["date"]:
        return state["game_seconds_left"]
    # Include reports submitted earlier today with the previous CLI.
    reports, = db.execute(
        "SELECT COUNT(*) FROM reports WHERE early_finish = 0 AND date(created_at, 'localtime') = ?",
        (state["date"],)
    ).fetchone()
    return reports * cfg["gaming"].get("game_minutes_per_session", 30) * 60


def game_budget(db, cfg, last_tick=None, previous_day=None, was_rest=False):
    """Charge elapsed play and read today's available seconds in one transaction."""
    db.execute("BEGIN IMMEDIATE" if last_tick is not None else "BEGIN")
    now = time.monotonic()
    state = load_state(db)
    remaining = game_seconds(db, state, cfg)
    day = state["date"]
    if last_tick is not None and previous_day == day and not was_rest:
        # Overlapping launches spend each second of the common balance once.
        charged_at = state.get("game_charged_at", 0)
        if state.get("game_time_date") == day and last_tick < charged_at <= now:
            last_tick = charged_at
        remaining = max(0, remaining - max(0, now - last_tick))
        state["game_charged_at"] = now
        state.update(game_time_date=day, game_seconds_left=remaining)
        save_state(db, state)
    else:
        db.commit()
    return day, state["rest_day"], remaining, now


def game_deadline(day, rest, remaining):
    midnight = datetime.fromisoformat(day) + timedelta(days=1)
    until_midnight = max(0, midnight.timestamp() - time.time())
    return until_midnight if rest else min(remaining, until_midnight)


class TimedGameWarnings:
    def __init__(self):
        self.threshold = math.inf
        self.sounds_left = 0
        self.overlay_pending = False
        self.card_pending = False
        self.card_id = None
        self.next_attempt = 0
        self.next_sound = 0

    def update(self, available, now):
        threshold = next((limit for limit in (60, 300) if 0 < available <= limit), math.inf)
        if threshold != self.threshold:
            approaching = threshold < self.threshold
            self.threshold = threshold
            self.sounds_left = 4 if approaching else 0
            self.overlay_pending = self.card_pending = approaching
            self.next_attempt = self.next_sound = now

        if now >= self.next_attempt and (self.overlay_pending or self.card_pending):
            seconds = math.ceil(available)
            left = f"{seconds} с." if seconds < 60 else f"{math.ceil(seconds / 60)} мин."
            message = f"До закрытия игры осталось {left} Сохрани прогресс."
            if self.overlay_pending:
                duration = str(min(15000, math.ceil(available * 1000)))
                reply = run_notification_command(["hyprctl", "notify", "0", duration, "0",
                                                  f"fontsize:24 FocusGuard · {message}"])
                self.overlay_pending = reply not in ("ok", "")
                if self.overlay_pending:
                    print("Hyprland не принял игровое предупреждение.", file=sys.stderr, flush=True)
            if self.card_pending:
                options = ["--urgency=critical", "--expire-time=0", "--print-id"]
                if self.card_id:
                    options.append(f"--replace-id={self.card_id}")
                reply = run_notification_command(["notify-send", *options, "FocusGuard", message])
                if reply and reply.isdecimal():
                    self.card_id = reply
                    self.card_pending = False
                else:
                    print("Не удалось отправить карточку FocusGuard.", file=sys.stderr, flush=True)
            self.next_attempt = now + GAME_WARNING_RETRY_SECONDS

        if self.sounds_left and now >= self.next_sound:
            result = run_notification_command(["pw-play", "--media-role", "Notification",
                                               "/usr/share/sounds/freedesktop/stereo/dialog-warning.oga"])
            if result is None:
                print("Не удалось воспроизвести звук предупреждения.", file=sys.stderr, flush=True)
                self.sounds_left = 0
            else:
                self.sounds_left -= 1
            self.next_sound = now + 1


def launch_timed(args):
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        sys.exit("Не указана команда запуска игры")

    cfg = config()
    with closing(connect()) as db:
        day, rest, remaining, _ = game_budget(db, cfg)
        if not rest and remaining <= 0:
            message = "Игровое время на сегодня закончилось. Сдай отчёт за полное занятие."
            notify(message, cfg)
            sys.exit(message)

        # Both Steam's launch wrapper and pressure-vessel can move the game
        # out of our scope. Keep cgroup ownership for this launch only.
        game_env = {**os.environ, "STEAM_LAUNCH_WRAPPER_SCOPE": "0",
                    "PRESSURE_VESSEL_SYSTEMD_SCOPE": "0"}
        unit = f"focusguard-game-{uuid.uuid4().hex}.scope"
        stop_requested = False

        def request_stop(signum, frame):
            nonlocal stop_requested
            stop_requested = True

        previous_handler = signal.signal(signal.SIGTERM, request_stop)
        try:
            child = subprocess.Popen([
                "systemd-run", "--user", "--scope", "--quiet", "--collect",
                "--expand-environment=no", f"--unit={unit}", "--", *args
            ], env=game_env, close_fds=False)
            last_tick = time.monotonic()
            warnings = TimedGameWarnings() if cfg["notifications"]["enabled"] else None
            finished = False
            try:
                while True:
                    available = game_deadline(day, rest, remaining)
                    if warnings:
                        warnings.update(available, last_tick)

                    delay = max(0.05, min(1, available))
                    if child.poll() is None:
                        try:
                            child.wait(timeout=delay)
                        except subprocess.TimeoutExpired:
                            pass
                    else:
                        time.sleep(delay)
                    day, rest, remaining, last_tick = game_budget(db, cfg, last_tick, day, rest)

                    if child.poll() is not None and subprocess.run(
                        ["systemctl", "--user", "is-active", "--quiet", unit]
                    ).returncode != 0:
                        finished = True
                        return child.returncode
                    if stop_requested or (not rest and remaining <= 0):
                        break
            finally:
                # The launcher may exit before its game. Address only this launch.
                if not finished:
                    stopped = subprocess.run(["systemctl", "--user", "stop", unit],
                                             capture_output=True, text=True)
                    # --collect can unload a naturally finished scope between
                    # the last poll and the stop request (NoSuchUnit = 5).
                    if stopped.returncode and (stopped.returncode != 5 or child.poll() is None):
                        sys.exit(stopped.stderr.strip() or "Не удалось закрыть игровую группу")
            child.wait()
            return 0
        finally:
            signal.signal(signal.SIGTERM, previous_handler)


# The installed GSI configuration sends a heartbeat every 10 seconds.
GSI_MAX_GAP = 12
GSI_MAX_PACKET_AGE = 5
DOTA_EXECUTABLE = HOME / ".local/share/Steam/steamapps/common/dota 2 beta/game/bin/linuxsteamrt64/dota2"


def gsi_timestamp(data):
    provider = data.get("provider")
    if not isinstance(provider, dict) or str(provider.get("appid")) != "570":
        return None
    timestamp = provider.get("timestamp")
    now = time.time()
    if type(timestamp) is not int or not now - GSI_MAX_PACKET_AGE <= timestamp <= now:
        return None
    return timestamp


def gsi_socket_inode(connection, proc=Path("/proc")):
    def address(endpoint):
        host, port = endpoint
        return f"{int.from_bytes(socket.inet_aton(host), 'little'):08X}:{port:04X}"

    local = address(connection.getpeername())
    remote = address(connection.getsockname())
    for line in (proc / "net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        if len(fields) > 9 and fields[1:4] == [local, remote, "01"] and fields[9] != "0":
            return f"socket:[{fields[9]}]"
    return None


def owns_dota_socket(process, inode, executable):
    if not inode or process.stat().st_uid != os.geteuid():
        return False
    if (process / "exe").readlink() != executable:
        return False
    for fd in (process / "fd").iterdir():
        try:
            if str(fd.readlink()) == inode:
                return True
        except FileNotFoundError:
            continue
    return False


class DotaAutoClose:
    def __init__(self):
        self.pidfd = None

    def reset(self):
        if self.pidfd is not None:
            os.close(self.pidfd)
            self.pidfd = None

    def disarm(self, state):
        self.reset()
        state.pop("auto_close_until", None)

    def attach(self, connection):
        if not hasattr(signal, "pidfd_send_signal"):
            return False
        try:
            self.executable = DOTA_EXECUTABLE.resolve(strict=True)
            inode = gsi_socket_inode(connection)
            for process in Path("/proc").iterdir():
                if not process.name.isascii() or not process.name.isdecimal():
                    continue
                try:
                    if owns_dota_socket(process, inode, self.executable):
                        self.pidfd = os.pidfd_open(int(process.name))
                        if owns_dota_socket(process, inode, self.executable):
                            self.process = process
                            return True
                        self.reset()
                except OSError:
                    self.reset()
        except (OSError, AttributeError):
            pass
        return False

    def observe(self, data, state, cfg, match_id, phase, last_credit, finished_now, connection):
        # Runs in the single GSI thread under the same SQLite transaction as CLI cancellation.
        if self.pidfd is None and not last_credit:
            state.pop("auto_close_until", None)
            return False
        try:
            valid_config = config() == cfg
        except ConfigError:
            valid_config = False
        timestamp = gsi_timestamp(data)
        gaming = cfg["gaming"]
        if (not gaming.get("auto_close_enabled", False) or not valid_config
                or not cfg["notifications"]["enabled"] or state["rest_day"]
                or state["credits"] != 0 or timestamp is None):
            self.disarm(state)
            return False

        now = time.monotonic()
        if last_credit:
            self.disarm(state)
            if self.attach(connection):
                self.match_id = match_id
                self.day = state["date"]
                self.last_seen = now
                self.timestamp = timestamp
                self.phase = phase
                self.close_at = None
            return False

        try:
            same_process = owns_dota_socket(
                self.process, gsi_socket_inode(connection), self.executable
            )
        except OSError:
            same_process = False
        if (not same_process or match_id != self.match_id or state["date"] != self.day
                or not 0 <= now - self.last_seen <= GSI_MAX_GAP
                or timestamp < self.timestamp):
            self.disarm(state)
            return False

        if self.close_at is not None:
            if (phase != "DOTA_GAMERULES_STATE_POST_GAME"
                    or state["game_phase"] != "finished" or state.get("active_match_id")
                    or now > state.get("auto_close_until", 0)):
                self.disarm(state)
            elif timestamp > self.timestamp:
                if now >= self.close_at:
                    try:
                        signal.pidfd_send_signal(self.pidfd, signal.SIGTERM)
                        print("Автовыход Dota: отправлен SIGTERM", flush=True)
                    except OSError as error:
                        print(f"Автовыход Dota пропущен: {error}", file=sys.stderr, flush=True)
                    finally:
                        self.disarm(state)
                else:
                    self.timestamp = timestamp
                    self.last_seen = now
            return False

        if (finished_now and self.phase == "DOTA_GAMERULES_STATE_GAME_IN_PROGRESS"
                and timestamp > self.timestamp):
            self.timestamp = timestamp
            self.last_seen = now
            delay = gaming.get("auto_close_delay_seconds", 10)
            self.close_at = now + delay
            state["auto_close_until"] = self.close_at + GSI_MAX_GAP + NOTIFY_TIMEOUT
            return True

        if phase in ("DOTA_GAMERULES_STATE_PRE_GAME", "DOTA_GAMERULES_STATE_GAME_IN_PROGRESS"):
            self.phase = phase
            if timestamp > self.timestamp:
                self.timestamp = timestamp
                self.last_seen = now
        else:
            self.reset()
        return False


def record_game(data, cfg, close_policy=None, connection=None):
    game = data.get("map") or {}

    if not isinstance(game, dict):
        if close_policy is not None:
            close_policy.reset()
        return

    match_id = str(game.get("matchid") or "0")
    phase = game.get("game_state")

    valid_id = match_id.isascii() and match_id.isdecimal() and match_id.lstrip("0") != ""

    db = connect()
    message = None
    last_credit = finished_now = announce_close = False

    try:
        db.execute("BEGIN IMMEDIATE")
        state = load_state(db)

        db.execute("""
            CREATE TABLE IF NOT EXISTS matches (
                match_id TEXT PRIMARY KEY,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS match_finishes (
                match_id TEXT PRIMARY KEY,
                finished_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        if valid_id and phase in (
            "DOTA_GAMERULES_STATE_PRE_GAME",
            "DOTA_GAMERULES_STATE_GAME_IN_PROGRESS"
        ):
            finished = db.execute(
                "SELECT 1 FROM match_finishes WHERE match_id=?",
                (match_id,)
            ).fetchone()

            if not finished:
                cursor = db.execute(
                    "INSERT OR IGNORE INTO matches(match_id) VALUES (?)",
                    (match_id,)
                )

                if cursor.rowcount == 1:
                    last_credit = (
                        not state["rest_day"] and state["credits"] == 1
                        and state["matches_today"] < cfg["gaming"]["daily_match_limit"]
                        and cfg["gaming"].get("auto_close_enabled", False)
                    )
                    state["matches_today"] += 1

                    if not state["rest_day"]:
                        state["credits"] = max(
                            0, state["credits"] - 1
                        )

                        if state["credits"] == 0 and state["mode"] == "unlocked":
                            state["mode"] = "locked"

                    print(
                        f"Match recorded: {match_id}",
                        flush=True
                    )

                state["active_match_id"] = match_id
                state["match_last_seen"] = time.time()
                state["game_phase"] = "in_match"
                state["pending_game_notice"] = True

        elif (
            valid_id
            and phase == "DOTA_GAMERULES_STATE_POST_GAME"
            and state.get("active_match_id") == match_id
        ):
            cursor = db.execute(
                "INSERT OR IGNORE INTO match_finishes(match_id) VALUES (?)",
                (match_id,)
            )
            finished_now = cursor.rowcount == 1 and state.get("game_phase") == "in_match"

            state["active_match_id"] = None
            state["match_last_seen"] = 0
            state["game_phase"] = "finished"
            state["pending_game_notice"] = False

            print(f"Match finished: {match_id}", flush=True)

            if state["rest_day"]:
                message = "Матч завершён. Сегодня день отдыха."
            elif not can_launch(state, cfg):
                message = (
                    "Игровой лимит исчерпан. "
                    "Закрой Доту и вернись к занятиям."
                )
            else:
                message = (
                    f"Матч завершён. "
                    f"Осталось каток: {state['credits']}"
                )

        elif not game:
            if state.get("game_phase") == "in_match":
                state["game_phase"] = "uncertain"
                print("GSI: match state uncertain", flush=True)

        if close_policy is not None:
            announce_close = close_policy.observe(
                data, state, cfg, match_id, phase, last_credit, finished_now, connection
            )
        save_state(db, state)

    finally:
        db.close()

    if announce_close:
        delay = cfg["gaming"].get("auto_close_delay_seconds", 10)
        message = (
            f"Матч завершён. Автовыход после {delay} с при подтверждении GSI. "
            "Отмена: focusguard cancel-close"
        )
        if notify(message, cfg):
            close_policy.close_at = time.monotonic() + delay
        else:
            close_policy.reset()
    elif message:
        notify(message, cfg)


class GSIHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def log_message(self, *args):
        pass

    def do_POST(self):
        policy = self.server.close_policy
        accepted = False
        try:
            length = int(self.headers.get("Content-Length", "0"))

            if not 0 < length <= 262144:
                self.send_error(400)
                return

            data = json.loads(self.rfile.read(length))

            if not isinstance(data, dict):
                self.send_error(400)
                return

            if policy is None:
                record_game(data, self.server.focusguard_config)
            else:
                record_game(data, self.server.focusguard_config, policy, self.connection)
            accepted = True

            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        except (ValueError, TypeError):
            self.send_error(400)

        except Exception as error:
            print(f"GSI error: {error}", flush=True)
            self.send_error(500)
        finally:
            if policy is not None and not accepted:
                policy.reset()


def start_gsi(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"GSI listening on 127.0.0.1:{server.server_port}", flush=True)


def idle_blocked(state, cfg):
    if cfg["study"]["idle_timeout_seconds"] <= 0:
        return False

    age = time.monotonic() - state.get("idle_seen", 0)

    return (
        not 0 <= age <= 10
        or state.get("idle", False)
    )


def quiet_hours(cfg):
    now = datetime.now().strftime("%H:%M")
    start = cfg["notifications"]["quiet_hours_start"]
    end = cfg["notifications"]["quiet_hours_end"]

    if start > end:
        return now >= start or now < end

    return start <= now < end


def daemon():
    cfg = config()
    port = cfg["gaming"]["gsi_port"]
    with HTTPServer(("127.0.0.1", port), GSIHandler) as server, closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        state = load_state(db)
        if state["mode"] == "studying":
            state["mode"] = "paused"
        state["idle_seen"] = 0
        state["active_app"] = ""
        state.pop("auto_close_until", None)
        save_state(db, state)

        server.focusguard_config = cfg
        server.close_policy = DotaAutoClose()
        start_gsi(server)
        print("FocusGuard daemon started", flush=True)
        try:
            run_timer(db, server)
        finally:
            server.shutdown()
            server.close_policy.reset()


def run_timer(db, server):
    last_tick = time.monotonic()
    last_reminder = last_tick
    config_error = None

    while True:
        time.sleep(1)

        now = time.monotonic()
        delta = now - last_tick
        last_tick = now

        try:
            server.focusguard_config = config()
            config_error = None
        except ConfigError as error:
            if str(error) != config_error:
                config_error = str(error)
                warning = f"{error}. Использую последнюю корректную конфигурацию."
                print(warning, file=sys.stderr, flush=True)
                notify(warning, server.focusguard_config)

        cfg = server.focusguard_config
        message = None

        db.execute("BEGIN IMMEDIATE")
        state = load_state(db)

        target = (
            state.get("next_checkpoint")
            or cfg["study"]["session_minutes"] * 60
        )

        age = now - state.get("idle_seen", 0)

        active = (
            0 <= age <= 10
            and state.get("active_app", "") in [
                app.lower()
                for app in cfg["study"]["allowed_apps"]
            ]
        )

        blocked = idle_blocked(state, cfg)

        state["auto_paused"] = (
            state["mode"] == "studying"
            and (blocked or not active)
        )

        if (
            state["mode"] == "studying"
            and not blocked
            and active
            and delta <= 3
        ):
            state["elapsed"] += delta

            if state["elapsed"] >= target:
                state["mode"] = "report"
                state["study_goal_met"] = True

                message = (
                    f"Ты позанимался {int(state['elapsed']) // 60} мин. "
                    "Хочешь продолжить или завершить занятие?"
                )

        if (now > state.get("auto_close_until", 0) or config_error is not None
                or not cfg["gaming"].get("auto_close_enabled", False)):
            state.pop("auto_close_until", None)

        if state.get("pending_game_notice") and not reconnect_allowed(state, cfg):
            state["pending_game_notice"] = False
            if state.get("game_phase") == "in_match":
                state["game_phase"] = "uncertain"

        interval = cfg["notifications"][
            "reminder_interval_minutes"
        ] * 60

        if (
            interval > 0
            and now - last_reminder >= interval
            and not quiet_hours(cfg)
            and not state["rest_day"]
            and not state.get("pending_game_notice")
            and state["mode"] in ("locked", "paused")
            and state["credits"] == 0
            and state["matches_today"]
                < cfg["gaming"]["daily_match_limit"]
        ):
            last_reminder = now

            if not message:
                message = "Напоминание: можешь начать учебную сессию."

        save_state(db, state)

        if message:
            notify(message, cfg)


HELP_TEXT = 'FOCUSGUARD — СПРАВКА\n\nУПРАВЛЕНИЕ ОБУЧЕНИЕМ\n\nfocusguard start\n    Начать или продолжить занятие.\n\nfocusguard pause\n    Пауза с сохранением времени.\n\nfocusguard continue\n    Продлить занятие после выполнения цели.\n\nfocusguard finish\n    Завершить продлённое занятие или повторное после полного отчёта сегодня.\n    Досрочный отчёт сохраняет время без новых наград. Команда continue\n    из такой формы возвращает к исходной цели.\n\nfocusguard report --direction="Администрирование Linux" "Отчёт"\n    Сохранить отчёт с направлением. В терминале можно выбрать\n    номер, ввести + для своего названия или пропустить выбор.\n    Без направления флаг --direction можно опустить.\n\nfocusguard add-sport "Приседания" 12\n    Записать упражнение и число повторений.\n\nfocusguard history\n    Показать историю учебных занятий.\n\nfocusguard cancel-close\n    Отменить запланированный выход из Dota.\n\n\nУПРАВЛЕНИЕ СЕРВИСОМ\n\nfocusguard status\n    Состояние занятия и игровых кредитов.\n\nfocusguard restart\n    Перезапустить службу.\n\nfocusguard help\n    Показать эту справку.\n\nfocusguard rest\n    Включить день отдыха.\n\nfocusguard rest-off\n    Выключить день отдыха.\n\nfocusguard-gui\n    Открыть графический интерфейс.\n\nfocusguard-menu\n    Открыть терминальное меню.\n\n\nНАСТРОЙКИ И ДИАГНОСТИКА\n\nnano ~/.config/focusguard/config.toml\n    Редактировать настройки.\n\nsystemctl --user status focusguard.service\n    Состояние службы systemd.\n\njournalctl --user -u focusguard.service -f\n    Просмотр логов в реальном времени.\n\nsystemctl --user stop focusguard.service\n    Остановить службу.\n\nsystemctl --user start focusguard.service\n    Запустить службу.\n\n\nВНУТРЕННИЕ КОМАНДЫ\n\nfocusguard dashboard\n    Данные интерфейса и статистика в JSON.\n\nfocusguard ui-state active\nfocusguard ui-state idle\n    Передача активности из панели.\n\nfocusguard launch -- КОМАНДА\n    Проверка разрешения перед запуском игры.\n\nfocusguard daemon\n    Фоновый режим. Вручную не запускать,\n    если служба systemd уже работает.\n\n\nУДАЛЕНИЕ\n\nfocusguard-uninstall\n    Удаление сервиса с резервной копией.\n    Перед удалением восстановить\n    исходные параметры запуска Steam.\n'


def remember_direction(db, name):
    name = " ".join(name.split())
    if not name:
        return ""
    key = name.casefold()
    db.execute("INSERT INTO directions (name_key, name) VALUES (?, ?) ON CONFLICT(name_key) DO NOTHING",
               (key, name))
    return db.execute("SELECT name FROM directions WHERE name_key=?", (key,)).fetchone()[0]


def direction_choices(db, cfg):
    choices = dict(db.execute("SELECT name_key, name FROM directions ORDER BY rowid"))
    for name in cfg["study"]["directions"]:
        choices.setdefault(name.casefold(), name)
    return choices


def goal_percent_label(done, target, show_overachievement):
    # Keep the bar capped and use integer arithmetic even for very large totals.
    if done <= target or not show_overachievement:
        return f"{min(100, done * 100 // target)}%"
    whole, fraction = divmod(done * 10000 // target, 100)
    if whole == 100 and not fraction:
        return ">100%"
    if fraction:
        return f"{whole},{fraction:02d}".rstrip("0") + "%"
    return f"{whole}%"


def goal_settings(cfg):
    return (cfg["study"].get("weekly_goal_minutes", 300), cfg["study"]["weekly_goal_direction"],
            cfg["sport"].get("weekly_goal_repetitions", 100), cfg["sport"]["weekly_goal_exercise"])


def save_week_plan(db, day, cfg):
    # Use the local date returned by the insert, even if it crossed midnight.
    recorded = date.fromisoformat(day)
    monday = recorded - timedelta(days=recorded.weekday())
    db.execute("""
        CREATE TABLE IF NOT EXISTS weekly_plans (
            monday TEXT PRIMARY KEY, minutes INTEGER NOT NULL, direction TEXT NOT NULL,
            repetitions INTEGER NOT NULL, exercise TEXT NOT NULL
        )
    """)
    db.execute("""
        INSERT INTO weekly_plans VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(monday) DO UPDATE SET
            minutes=excluded.minutes, direction=excluded.direction,
            repetitions=excluded.repetitions, exercise=excluded.exercise
    """, (monday.isoformat(), *goal_settings(cfg)))


def archived_plan(db, monday):
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='weekly_plans'").fetchone():
        return db.execute("""
            SELECT minutes, direction, repetitions, exercise FROM weekly_plans WHERE monday=?
        """, (monday.isoformat(),)).fetchone()


def week_details(entries, field, amount, scope, target, show_overachievement):
    key = scope.casefold()
    counts = Counter()
    totals = Counter()
    for entry in entries:
        if key and " ".join(entry[field].split()).casefold() != key:
            continue
        day = entry["date"][:10]
        counts[day] += 1
        totals[day] += entry[amount]
    done = sum(totals.values())
    return {
        "scope": scope, "target": str(target), "total": str(done), "count": sum(counts.values()),
        "percent_label": goal_percent_label(done, target, show_overachievement),
        "days": [{"date": day, "count": counts[day], "total": str(totals[day])}
                 for day in sorted(totals)],
    }


def chart_week(today, selection):
    current = today - timedelta(days=today.weekday())
    try:
        start = current if selection == "current" else date.fromisoformat(selection)
    except ValueError:
        sys.exit("Укажи current или дату понедельника в формате ГГГГ-ММ-ДД.")
    if start.weekday() or start > current:
        sys.exit("Выбери понедельник текущей или прошедшей недели.")
    days = [start + timedelta(days=i) for i in range(7)]
    end = days[-1]
    first = start.strftime("%d.%m" if start.year == end.year else "%d.%m.%Y")
    following = None
    if start < current:
        following = "current" if (current - start).days == 7 else (start + timedelta(weeks=1)).isoformat()
    return days, {
        "label": f"{first} – {end:%d.%m.%Y}",
        "previous": (start - timedelta(weeks=1)).isoformat() if start.toordinal() > 7 else None,
        "next": following,
        "today_index": today.weekday() if start == current else -1,
    }


def goal_week(today):
    monday = today - timedelta(days=today.weekday())
    return {
        "start": monday.strftime("%d.%m"),
        "end": (monday + timedelta(days=6)).strftime("%d.%m"),
        "days_left": 7 - today.weekday(),
    }


def weekly_goal(today, daily_seconds, study):
    week = goal_week(today)
    done = sum(daily_seconds[-(today.weekday() + 1):])
    target = study.get("weekly_goal_minutes", 300) * 60
    remaining = max(0, target - done)
    return {
        **week,
        "direction": study["weekly_goal_direction"],
        "target_seconds": target,
        "done_seconds": done,
        "remaining_seconds": remaining,
        "daily_plan_minutes": math.ceil(target / (60 * 7)),
        "minutes_per_day": math.ceil(remaining / (60 * week["days_left"])),
    }


def study_activity(db, days, study, today, goal_days):
    relevant = set(goal_days) | {day.isoformat() for day in days if day <= today}
    week_seconds = Counter()
    names = {}
    totals = {}
    seconds_by_direction = {}
    for direction, day, seconds in db.execute("""
        SELECT direction, date(created_at, 'localtime'), seconds FROM reports ORDER BY id
    """):
        name = " ".join((direction or "").split())
        key = name.casefold()
        if key not in names:
            names[key] = name
            totals[key] = 0
            seconds_by_direction[key] = Counter()
        totals[key] += seconds
        if day in relevant:
            week_seconds[day] += seconds
            seconds_by_direction[key][day] += seconds
    week = [{"date": day.strftime("%d.%m"), "minutes": week_seconds[day.isoformat()] // 60}
            for day in days]
    directions = [
        {"direction": names[key], "seconds": str(totals[key]),
         "week_minutes": [seconds_by_direction[key][day.isoformat()] // 60 for day in days]}
        for key in sorted(names, key=lambda key: (not key, key))
    ]
    key = study["weekly_goal_direction"].casefold()
    daily = seconds_by_direction.get(key, Counter()) if key else week_seconds
    goal = weekly_goal(today, [daily[day] for day in goal_days], study)
    return week, directions, goal, week_seconds[today.isoformat()] // 60


def sport_goal(today, repetitions, sport):
    week = goal_week(today)
    exercise = sport["weekly_goal_exercise"]
    key = exercise.casefold()
    target = sport.get("weekly_goal_repetitions", 100)
    start = -(today.weekday() + 1)
    done = sum(sum(values[start:]) for name, values in repetitions.items()
               if not key or " ".join(name.split()) == key)
    remaining = max(0, target - done)
    days = week["days_left"]
    return {
        **week,
        "exercise": exercise,
        "target_repetitions": str(target),
        "done_repetitions": str(done),
        "remaining_repetitions": str(remaining),
        "daily_plan_repetitions": str((target + 6) // 7),
        "repetitions_per_day": str((remaining + days - 1) // days),
        "percent": min(100, 100 * done // target),
    }


def sport_week(db, days, sport, today, goal_days):
    relevant = set(goal_days) | {day.isoformat() for day in days if day <= today}
    names = {}
    repetitions = {}
    totals = {}
    for name, day, count in db.execute("""
        SELECT exercise, date(created_at, 'localtime'), repetitions FROM sport_entries ORDER BY id
    """):
        key = name.casefold()
        if key not in names:
            names[key] = name
            repetitions[key] = Counter()
            totals[key] = 0
        totals[key] += count
        if day in relevant:
            repetitions[key][day] += count

    # Keep labels exact even when a daily total exceeds JavaScript's safe integer range.
    series = [{"exercise": names[key], "total": str(totals[key]),
               "repetitions": [str(repetitions[key][day.isoformat()]) for day in days]}
              for key in sorted(names)]
    current = {key: [counts[day] for day in goal_days] for key, counts in repetitions.items()}
    return series, sport_goal(today, current, sport)


def activity_stats(db, today, exercise=None):
    if exercise is None:
        rows = db.execute("SELECT date(created_at, 'localtime'), seconds FROM reports")
    else:
        db.create_function("casefold", 1, str.casefold)
        rows = db.execute("""
            SELECT date(created_at, 'localtime'), repetitions
            FROM sport_entries WHERE casefold(exercise) = ?
        """, (exercise.casefold(),))

    daily = {}
    end = today.isoformat()
    for day, amount in rows:
        if day is not None and day <= end:
            count, total = daily.get(day, (0, 0))
            daily[day] = (count + 1, total + amount)

    days = sorted(daily, reverse=True)
    periods = []
    for length in (30, 90, None):
        start = (today - timedelta(days=length - 1)).isoformat() if length else ""
        selected = [day for day in days if day >= start]
        periods.append({
            "count": sum(daily[day][0] for day in selected),
            "total": str(sum(daily[day][1] for day in selected)),
            "days": [{"date": day, "count": daily[day][0], "total": str(daily[day][1])}
                     for day in selected],
        })
    return periods


def prompt_direction(db, cfg):
    choices = {str(i): name for i, name in enumerate(direction_choices(db, cfg).values(), 1)}
    for number, name in choices.items():
        print(f"{number}. {name}")
    try:
        while True:
            choice = input("Направление (номер, + для нового, Enter для пропуска): ").strip()
            if not choice:
                return ""
            if choice == "+":
                return input("Название направления: ")
            if choice in choices:
                return choices[choice]
            print("Выбери номер из списка или введи +.")
    except EOFError:
        return ""


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "status"

    if command in ("doctor", "update"):
        if len(sys.argv) != 2:
            sys.exit(f"Использование: focusguard {command}")
        from install import run
        sys.exit(run(command))

    if command in ("help", "--help", "-h"):
        print(HELP_TEXT)
        print("focusguard doctor — проверить установку и таймер.\n"
              "focusguard update — обновить из Git с резервной копией.\n")
        print('focusguard stats study\nfocusguard stats sport "Упражнение"\n'
              '    Статистика за 30 дней, 90 дней и всё время. В окне нажми «Подробнее».\n')
        print('focusguard add-direction "Название"\n    Сохранить направление для будущих отчётов.\n'
              'В «Настройках» можно указать список в секции [study], например\n'
              '    directions = ["Администрирование Linux", "Сети"]\n')
        print('ЦЕЛИ НЕДЕЛИ\n\n'
              'Открой «Настройки». В существующем разделе [study] укажи\n'
              '    weekly_goal_minutes = 300\n'
              '    weekly_goal_direction = ""\n\n'
              'Для спорта добавь в конец файла раздел, если его ещё нет\n'
              '    [sport]\n'
              '    weekly_goal_repetitions = 100\n'
              '    weekly_goal_exercise = ""\n\n'
              'Пустые строки включают все направления и упражнения. Для одной цели\n'
              'укажи название, например "Администрирование Linux" или "Отжимания".\n'
              'План на день — седьмая часть цели с округлением вверх.\n'
              'Текущий темп учитывает остаток до воскресенья, включая сегодня.\n\n'
              'Стрелки над графиком переключают недели с понедельника по воскресенье.\n'
              'Для прошлой недели открой «Итоги недели». Обе цели сохраняются при\n'
              'записи занятия или подхода. Если сохранённого плана нет, процент\n'
              'считается по текущей цели.\n\n'
              'В разделе [general] настрой проценты для обеих целей.\n'
              '    show_overachievement = true\n'
              'true показывает перевыполнение, например 125%. false ограничивает\n'
              'процент значением 100%. Шкала всегда заполняется до края.\n')
        print("ИГРЫ С ЛИМИТОМ ВРЕМЕНИ\n\n"
              "В окне FocusGuard нажми «Добавить игру», выбери её и нажми «Подключить».\n"
              "Если Steam работает, штатно выйди из него и оставь окно подключения открытым.\n"
              "Список установленных игр и ярлыков также доступен через focusguard steam-games.\n"
              "Для отключения верни прежние параметры запуска игры в Steam.\n"
              "Минуты за полное занятие задаёт [gaming] game_minutes_per_session.\n"
              "Остаток общий до полуночи. Меню и пауза расходуют время.\n"
              "В день отдыха время не расходуется.")
        return

    if command == "stats":
        args = sys.argv[2:]
        if args != ["study"] and not (len(args) == 2 and args[0] == "sport"):
            sys.exit('Использование: focusguard stats study или focusguard stats sport "Упражнение"')
        with closing(connect()) as db:
            db.execute("BEGIN")
            periods = activity_stats(db, date.today(), None if args == ["study"] else args[1])
        print(json.dumps(periods, ensure_ascii=False))
        return

    if command == "add-sport":
        if len(sys.argv) != 4:
            sys.exit('Использование: focusguard add-sport "Упражнение" ПОВТОРЕНИЯ')
        exercise = " ".join(sys.argv[2].split())
        if not exercise:
            sys.exit("Введи название упражнения.")
        count = sys.argv[3].lstrip("0")
        if not re.fullmatch(r"[1-9][0-9]{0,18}", count) or int(count) > 2**63 - 1:
            sys.exit("Введи положительное целое число повторений в пределах SQLite INTEGER.")
        try:
            cfg = config()
        except ConfigError:
            cfg = None  # Standalone sets can still be logged without a valid TOML.
        with closing(connect()) as db, db:
            day, = db.execute("""
                INSERT INTO sport_entries(exercise, repetitions) VALUES (?, ?)
                RETURNING date(created_at, 'localtime')
            """, (exercise, int(count))).fetchone()
            if cfg:
                save_week_plan(db, day, cfg)
        print(f"Записано: {exercise} · {count} повт.")
        return

    if command == "add-direction":
        with closing(connect()) as db, db:
            name = remember_direction(db, " ".join(sys.argv[2:]))
            if not name:
                sys.exit("Введи название направления.")
        print(name)
        return

    if command in ("steam-games", "steam-connect"):
        import steam_library
        sys.exit(steam_library.command(sys.argv[1:], HOME))

    if command == "restart":
        result = subprocess.run([
            "systemctl", "--user", "restart",
            "focusguard.service"
        ], check=False)

        if result.returncode != 0:
            sys.exit(result.returncode)

        result = subprocess.run([
            "systemctl", "--user", "is-active",
            "--quiet", "focusguard.service"
        ], check=False)

        if result.returncode == 0:
            print("FocusGuard перезапущен")
        else:
            print("Служба не активна. Проверь логи.")

        sys.exit(result.returncode)

    if command == "launch-timed":
        sys.exit(launch_timed(sys.argv[2:]))

    if command == "launch":
        launch()
        return

    if command == "daemon":
        daemon()
        return

    if command == "cancel-close":
        with closing(connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            state = load_state(db)
            pending = state.pop("auto_close_until", 0) >= time.monotonic()
            save_state(db, state)
        print("Автовыход отменён." if pending else "Нет запланированного автовыхода.")
        return

    config_error = None
    try:
        cfg = config()
    except ConfigError as error:
        if command != "ui-state":
            raise
        # Keep feeding the daemon while it uses the last valid settings.
        config_error = error
        cfg = None

    db = connect()
    reading = command in ("status", "dashboard", "history")
    if command == "ui-state":
        sampled_app = active_app()
        sampled_at = time.monotonic()

    if command == "report":
        args = sys.argv[2:]
        movement = None
        direction = None
        while args:
            if args[0].startswith("--movement="):
                movement = args.pop(0).split("=", 1)[1]
            elif args[0].startswith("--direction="):
                direction = args.pop(0).split("=", 1)[1]
            elif args[0] == "--":
                args.pop(0)
                break
            else:
                break
        summary = " ".join(args).strip()
        reps = cfg["study"].get("movement_reps", 5)
        if direction is None and summary and sys.stdin.isatty() and load_state(db)["mode"] == "report":
            direction = prompt_direction(db, cfg)

    db.execute("BEGIN" if reading else "BEGIN IMMEDIATE")
    state = load_state(db)

    message = None

    if command == "dashboard":
        output = interface_state(state, cfg)

        output["game_seconds_left"] = math.ceil(game_seconds(db, state, cfg))
        output["can_finish_early"] = can_finish_early(db, state)
        today = date.fromisoformat(state["date"])
        if len(sys.argv) == 2:
            # Older windows expect today in the last column.
            days = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
        elif len(sys.argv) == 4 and sys.argv[2] == "--week":
            days, output["chart_week"] = chart_week(today, sys.argv[3])
        else:
            sys.exit("focusguard dashboard [--week current|ГГГГ-ММ-ДД]")
        goal_days = [(today - timedelta(days=i)).isoformat() for i in range(today.weekday(), -1, -1)]
        output["week"], output["study_totals"], output["weekly_goal"], output["today_minutes"] = study_activity(
            db, days, cfg["study"], today, goal_days
        )
        output["sport_week"], output["sport_goal"] = sport_week(db, days, cfg["sport"], today, goal_days)
        show_overachievement = cfg["general"].get("show_overachievement", True)
        study = output["weekly_goal"]
        sport = output["sport_goal"]
        study["percent_label"] = goal_percent_label(
            study["done_seconds"], study["target_seconds"], show_overachievement
        )
        sport["percent_label"] = goal_percent_label(
            int(sport["done_repetitions"]), int(sport["target_repetitions"]), show_overachievement
        )
        output["movement_reps"] = 0  # Older windows use this field to show the mandatory selector.
        output["directions"] = list(direction_choices(db, cfg).values())

        archive = days[-1] < today
        bounds = (days[0].isoformat(), days[-1].isoformat()) if archive else ()
        period = " WHERE date(created_at, 'localtime') BETWEEN ? AND ?" if archive else ""
        limit = "" if archive else " LIMIT 50"
        output["history"] = [
            {
                "date": row[0],
                "minutes": row[1] // 60,
                "summary": row[2],
                "movement": row[3],
                "direction": row[4],
                "seconds": row[1],
                "early_finish": bool(row[5])
            }
            for row in db.execute("""
                SELECT datetime(created_at, 'localtime'),
                       seconds, summary, movement, direction, early_finish
                FROM reports
            """ + period + " ORDER BY id DESC" + limit, bounds)
        ]

        output["sport_history"] = [
            {"date": stamp, "exercise": exercise, "repetitions": count}
            for stamp, exercise, count in db.execute("""
                SELECT datetime(created_at, 'localtime'), exercise, repetitions
                FROM sport_entries
            """ + period + " ORDER BY created_at DESC, id DESC" + limit, bounds)
        ]
        if archive:
            plan = archived_plan(db, days[0])
            minutes, direction, repetitions, exercise = plan or goal_settings(cfg)
            chart = output["chart_week"]
            chart["saved_plan"] = plan is not None
            chart["study"] = week_details(output["history"], "direction", "seconds",
                                          direction, minutes * 60, show_overachievement)
            chart["sport"] = week_details(output["sport_history"], "exercise", "repetitions",
                                          exercise, repetitions, show_overachievement)
        print(json.dumps(output, ensure_ascii=False))

    elif command == "ui-state":
        # Concurrent polls may acquire the write lock in a different order.
        if not sampled_at < state.get("idle_seen", 0) <= time.monotonic():
            state["active_app"] = sampled_app
            state["idle"] = sys.argv[2] == "idle"
            state["idle_seen"] = sampled_at

        if cfg is not None:
            output = interface_state(state, cfg)
            output["idle_timeout"] = cfg["study"]["idle_timeout_seconds"]
            print(json.dumps(output))

    elif command == "status":
        state["can_finish_early"] = can_finish_early(db, state)
        state["game_seconds_left"] = math.ceil(game_seconds(db, state, cfg))
        print(json.dumps(
            state,
            indent=2,
            ensure_ascii=False
        ))

    elif command == "start":
        if state["mode"] == "report":
            print("Сначала заполни отчёт.")
        else:
            state["mode"] = "studying"
            message = "Учебная сессия началась"

    elif command == "continue":
        if state["mode"] != "report":
            print("Учебная цель ещё не выполнена.")
        elif state.pop("early_report", False):
            state["mode"] = "studying"
            message = "Продолжаем занятие до исходной цели."
        else:
            extra = max(
                1, cfg["study"].get("extension_minutes", 10)
            )

            state["study_goal_met"] = True
            state["next_checkpoint"] = (
                int(state["elapsed"]) + extra * 60
            )
            state["mode"] = "studying"

            message = f"Продолжаем занятие. Напоминание через {extra} мин."

    elif command == "finish":
        if (
            state.get("study_goal_met")
            and state["mode"] in ("studying", "paused")
        ):
            state["mode"] = "report"
            message = "Занятие завершено. Заполни отчёт."
        elif can_finish_early(db, state):
            state["mode"] = "report"
            state["early_report"] = True
            message = "Заполни отчёт без новых игровых наград или продолжи занятие."
        else:
            print("Сначала выполни минимальное учебное время.")

    elif command == "pause":
        if state["mode"] == "studying":
            state["mode"] = "paused"
            message = "Занятие приостановлено"

    elif command == "report":
        # Honour an explicit confirmation from a client still showing the old form.
        movement_text = f"{reps} отжиманий" if movement == "done" and reps > 0 else ""

        if state["mode"] != "report":
            print("Учебное время ещё не выполнено.")

        elif not summary:
            print("Напиши краткий отчёт.")

        else:
            early = state.pop("early_report", False)
            if not early:
                minutes = cfg["gaming"].get("game_minutes_per_session", 30)
                balance = game_seconds(db, state, cfg) + minutes * 60
                state.update(game_time_date=state["date"], game_seconds_left=balance)
                remaining = max(0, cfg["gaming"]["daily_match_limit"] - state["matches_today"])
                state["credits"] = min(cfg["gaming"]["matches_per_session"], remaining)
            direction = " ".join((direction or "").split())
            if direction:
                # Names managed in TOML should follow subsequent edits to that file.
                known = direction_choices(db, cfg).get(direction.casefold())
                direction = known or remember_direction(db, direction)
            day, = db.execute(
                "INSERT INTO reports(seconds, summary, movement, direction, early_finish) VALUES (?, ?, ?, ?, ?) "
                "RETURNING date(created_at, 'localtime')",
                (
                    int(state["elapsed"]),
                    summary,
                    movement_text,
                    direction,
                    int(early)
                )
            ).fetchone()
            save_week_plan(db, day, cfg)

            state["elapsed"] = 0
            state["study_goal_met"] = False
            state.pop("next_checkpoint", None)

            state["mode"] = (
                "unlocked" if state["credits"] else "locked"
            )

            message = "Время записано без новых игровых наград." if early else (
                f"Занятие завершено. "
                f"Доступно матчей: {state['credits']}. "
                f"Игровое время: +{minutes} мин."
            )

    elif command == "rest":
        state["rest_day"] = True
        state.pop("auto_close_until", None)

        if state["mode"] == "studying":
            state["mode"] = "paused"

        message = "День отдыха включён"

    elif command == "rest-off":
        state["rest_day"] = False
        message = "День отдыха выключен"

    elif command == "history":
        for row in db.execute("""
            SELECT created_at, seconds, summary, direction, early_finish
            FROM reports ORDER BY id DESC
        """):
            direction_label = f"{row[3]} | " if row[3] else ""
            duration = f"{row[1]} с" if row[1] < 60 else f"{row[1] // 60} мин"
            early_label = " · Досрочно" if row[4] else ""
            print(f"{row[0]} | {duration}{early_label} | {direction_label}{row[2]}")

    else:
        print(
            "Команды: status, start, pause, "
            "continue, finish, report, rest, rest-off, history"
        )

    if not reading:
        save_state(db, state)
    db.close()

    if config_error is not None:
        raise config_error

    if message:
        print(message)
        notify(message, cfg)


if __name__ == "__main__":
    try:
        main()
    except ConfigError as error:
        sys.exit(str(error))
