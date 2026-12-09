import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import focusguard as fg


ROOT = Path(__file__).resolve().parents[1]
CONFIG = """
[study]
session_minutes = 25
extension_minutes = 10
movement_reps = 5
idle_timeout_seconds = 160
allowed_apps = ["Foot"]
[gaming]
matches_per_session = 2
daily_match_limit = 5
gsi_port = 53000
reconnect_grace_minutes = 15
[notifications]
enabled = false
reminder_interval_minutes = 60
quiet_hours_start = "23:00"
quiet_hours_end = "09:00"
"""


class FocusGuardTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data = self.home / ".local/share/focusguard"
        self.db = data / "focusguard.db"
        self.config = self.home / ".config/focusguard/config.toml"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(CONFIG)
        self.enterContext(patch.multiple(fg, CONFIG=self.config, DATA=data, DB=self.db))

    def cli(self, *args, check=True, **kwargs):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "focusguard.py"), *args],
            env={**os.environ, "HOME": str(self.home)}, text=True,
            capture_output=True, timeout=6, check=check, **kwargs
        )

    def state(self):
        return json.loads(self.cli("status").stdout)

    def update(self, **changes):
        with contextlib.closing(fg.connect()) as db:
            state = fg.load_state(db)
            state.update(changes)
            fg.save_state(db, state)

    def test_clean_install_and_report(self):
        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(dashboard["history"], [])
        self.assertEqual(dashboard["directions"], ["Администрирование Linux"])
        self.update(mode="report", elapsed=1500)
        self.cli("report", " ")
        self.assertEqual(self.state()["mode"], "report")
        self.cli("report", "Упражнение")
        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(dashboard["credits"], 2)
        self.assertEqual(dashboard["game_seconds_left"], 1800)
        self.assertEqual(dashboard["today_minutes"], 25)
        self.assertEqual(dashboard["history"][0]["movement"], "")
        self.assertEqual(dashboard["history"][0]["direction"], "")
        self.assertEqual(dashboard["sport_history"], [])
        self.assertIn("Упражнение", self.cli("history").stdout)

    def test_independent_sport_entries(self):
        before = self.state()
        self.cli("add-sport", "Отжимания", "5")
        self.update(mode="report", elapsed=1500)
        pending = self.state()
        self.cli("add-sport", "  Приседания ", "12")
        for exercise, count in ((" ", "3"), ("Тяга", "0"), ("Тяга", "-1"), ("Тяга", "1.5"),
                                ("Тяга", "нет"), ("Тяга", str(2**63))):
            self.assertNotEqual(self.cli("add-sport", exercise, count, check=False).returncode, 0)
        self.assertEqual(pending, self.state())
        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(dashboard["history"], [])
        self.assertEqual([(r["exercise"], r["repetitions"]) for r in dashboard["sport_history"]],
                         [("Приседания", 12), ("Отжимания", 5)])
        self.assertTrue(all(r["date"] for r in dashboard["sport_history"]))
        self.assertEqual((dashboard["credits"], dashboard["game_seconds_left"]),
                         (before["credits"], before["game_seconds_left"]))
        self.cli("report", "--movement=done", "Старая форма")
        with contextlib.closing(fg.connect()) as db:
            self.assertEqual(db.execute("SELECT repetitions FROM sport_entries WHERE source_report_id IS NOT NULL")
                             .fetchall(), [(5,)])

    def test_sport_week_uses_local_days_and_full_exercise_history(self):
        # 21:05 UTC on the preceding day is 00:05 in Moscow.
        with patch.dict(os.environ, TZ="Europe/Moscow"):
            self.assertEqual(json.loads(self.cli("dashboard").stdout)["sport_week"], [])
            with contextlib.closing(fg.connect()) as db, db:
                today = db.execute("SELECT date('now', '+3 hours')").fetchone()[0]
                db.execute("""INSERT INTO reports(seconds, summary, movement, created_at)
                              VALUES (60, 'тема', '7 отжиманий', datetime(?, '-7 days', '+21 hours', '+5 minutes'))""",
                           (today,))
                def add(name, count, offset):
                    db.execute("""INSERT INTO sport_entries(exercise, repetitions, created_at)
                                  VALUES (?, ?, datetime(?, ?, '+12 hours'))""", (name, count, today, offset))
                add("отжимания", 5, "-6 days")
                add("Отжимания", 100, "-7 days")
                add("Отжимания", 20, "+1 day")
                add("Тяга", 11, "-20 days")
                for _ in range(51):
                    add("Приседания", 2, "+0 days")
                add("Приседания", 2**63 - 1, "+0 days")
            data = json.loads(self.cli("dashboard").stdout)
        series = {row["exercise"]: row["repetitions"] for row in data["sport_week"]}
        self.assertEqual(series, {
            "Отжимания": ["12", "0", "0", "0", "0", "0", "0"],
            "Приседания": ["0", "0", "0", "0", "0", "0", str(2**63 - 1 + 102)],
            "Тяга": ["0"] * 7,
        })
        self.assertEqual([row["minutes"] for row in data["week"]], [1, 0, 0, 0, 0, 0, 0])
        self.assertEqual(len(data["sport_history"]), 50)

    def test_lifetime_totals_include_old_reports_and_migrated_sport(self):
        empty = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(empty["study_totals"], [])
        self.assertEqual(empty["sport_week"], [])
        with contextlib.closing(fg.connect()) as db, db:
            db.execute("""INSERT INTO reports(seconds, summary, direction, movement, created_at)
                          VALUES (59, 'тема', 'Сети', '5 отжиманий', '2001-02-03')""")
            db.execute("""INSERT INTO reports(seconds, summary, direction, created_at)
                          VALUES (3661, 'тема', 'сети', '2001-02-03')""")
            db.executemany("INSERT INTO reports(seconds, summary, direction) VALUES (?, 'тема', ?)",
                           [(10, "")] * 51 + [(55, "  "), (120, "Linux")])
            db.execute("INSERT INTO sport_entries(exercise, repetitions) VALUES ('отжимания', 7)")
            db.executemany("INSERT INTO sport_entries(exercise, repetitions) VALUES ('Тяга', ?)",
                           [(1,)] * 51 + [(2**63 - 1,)])
            fg.migrate_sport_entries(db)
        self.cli("stats", "sport", "Тяга")
        data = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(len(data["history"]), 50)
        self.assertEqual(len(data["sport_history"]), 50)
        self.assertEqual({row["direction"]: row["seconds"] for row in data["study_totals"]},
                         {"Сети": "3720", "Linux": "120", "": "565"})
        self.assertEqual({row["exercise"]: row["total"] for row in data["sport_week"]},
                         {"Отжимания": "12", "Тяга": str(2**63 - 1 + 51)})

    def test_study_graph_filters_sum_seconds_before_rounding(self):
        with patch.dict(os.environ, TZ="Europe/Moscow"):
            with contextlib.closing(fg.connect()) as db, db:
                today = db.execute("SELECT date('now', 'localtime')").fetchone()[0]
                db.executemany("""
                    INSERT INTO reports(direction, seconds, summary, created_at)
                    VALUES (?, ?, 'тема', datetime(?, ?, '+21 hours', '+5 minutes'))
                """, [(name, seconds, today, offset) for name, seconds, offset in [
                    ("Сети", 40, "-1 day"), (" сети ", 55, "-1 day"), ("", 45, "-1 day"),
                    ("Сети", 125, "-7 days"), ("Архив", 600, "-8 days")
                ]])
            data = json.loads(self.cli("dashboard").stdout)
        series = {row["direction"]: row["week_minutes"] for row in data["study_totals"]}
        self.assertEqual(series, {"Сети": [2, 0, 0, 0, 0, 0, 1], "": [0] * 7, "Архив": [0] * 7})
        self.assertEqual([row["minutes"] for row in data["week"]], [2, 0, 0, 0, 0, 0, 2])

    def test_activity_stats_periods_and_local_dates(self):
        with patch.dict(os.environ, TZ="Europe/Moscow"):
            empty = {"count": 0, "total": "0", "days": []}
            self.assertEqual(json.loads(self.cli("stats", "study").stdout), [empty] * 3)
            with contextlib.closing(fg.connect()) as db, db:
                today = fg.date.fromisoformat(db.execute("SELECT date('now', '+3 hours')").fetchone()[0])
                for age, seconds in [(0, 10)] * 51 + [(29, 59), (30, 60), (89, 61), (90, 62), (-1, 200)]:
                    # The UTC timestamp falls on the day before the local report date.
                    stamp = f"{today - fg.timedelta(days=age + 1)} 21:01:00"
                    db.execute("""INSERT INTO reports(seconds, summary, movement, created_at)
                                  VALUES (?, 'тема', '5 отжиманий', ?)""", (seconds, stamp))
                db.execute("INSERT INTO sport_entries(exercise, repetitions) VALUES ('отжимания', ?)", (2**63 - 1,))
                db.execute("INSERT INTO sport_entries(exercise, repetitions) VALUES ('Тяга', 12)")
            with contextlib.closing(sqlite3.connect(self.db)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                study = json.loads(self.cli("stats", "study").stdout)
                sport = json.loads(self.cli("stats", "sport", "ОТЖИМАНИЯ").stdout)
                self.assertEqual(json.loads(self.cli("stats", "sport", "Бег").stdout), [empty] * 3)
        self.assertEqual([(p["count"], p["total"]) for p in study], [(52, "569"), (54, "690"), (55, "752")])
        self.assertEqual([len(p["days"]) for p in study], [2, 4, 5])
        self.assertEqual(study[0]["days"][0], {"date": today.isoformat(), "count": 51, "total": "510"})
        self.assertEqual(study[0]["days"][1]["date"], (today - fg.timedelta(days=29)).isoformat())
        self.assertEqual([(p["count"], p["total"]) for p in sport],
                         [(n + 1, str(2**63 - 1 + n * 5)) for n in (52, 54, 55)])
        self.assertNotEqual(self.cli("stats", "sport", check=False).returncode, 0)

    def test_sport_backfill_preserves_history_and_handles_legacy_writers(self):
        self.db.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(self.db)) as legacy:
            legacy.execute("""CREATE TABLE reports(id INTEGER PRIMARY KEY AUTOINCREMENT,
                           created_at TEXT, seconds INTEGER, summary TEXT, movement TEXT, direction TEXT)""")
            stamps = ("2020-12-31 23:59:59", "2021-01-01 00:01:00")
            marks = ("5 отжиманий", "7 отжиманий", "7 отжиманий", "", "Лёгкая разминка",
                     "Разминка пропущена", "0 отжиманий", "7 отжиманий?", "5.5 отжиманий", None)
            for i, mark in enumerate(marks):
                legacy.execute("INSERT INTO reports VALUES (NULL, ?, 120, 'пример', ?, 'Сети')",
                               (stamps[min(i, 1)], mark))
            legacy.commit()
            original = legacy.execute("SELECT * FROM reports ORDER BY id").fetchall()
            with ThreadPoolExecutor(4) as pool:
                list(pool.map(lambda _: self.cli("status"), range(4)))
            query = "SELECT source_report_id, created_at, exercise, repetitions FROM sport_entries ORDER BY id"
            expected = [(1, stamps[0], "Отжимания", 5), (2, stamps[1], "Отжимания", 7),
                        (3, stamps[1], "Отжимания", 7)]
            self.assertEqual(legacy.execute(query).fetchall(), expected)
            self.assertEqual(legacy.execute("SELECT * FROM reports ORDER BY id").fetchall(), original)
            legacy.execute("BEGIN IMMEDIATE")
            fg.migrate_sport_entries(legacy)
            legacy.commit()
            self.assertEqual(legacy.execute(query).fetchall(), expected)
            # Use the connection opened before the migration.
            insert = "INSERT INTO reports(created_at, movement) VALUES (?, '9 отжиманий')"
            legacy.execute(insert, (stamps[1],))
            legacy.rollback()
            self.assertEqual(legacy.execute(query).fetchall(), expected)
            source_id = legacy.execute(insert, (stamps[1],)).lastrowid
            legacy.commit()
            self.assertEqual(legacy.execute(query).fetchall(), expected + [(source_id, stamps[1], "Отжимания", 9)])

    def test_concurrent_legacy_migration(self):
        self.db.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("""CREATE TABLE reports(id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP, seconds INTEGER NOT NULL,
                        summary TEXT NOT NULL)""")
            db.execute("INSERT INTO reports(seconds, summary) VALUES (61, 'пример')")
            db.commit()
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda _: self.cli("dashboard").stdout, range(6)))
        for result in results:
            entry, = json.loads(result)["history"]
            self.assertEqual((entry["minutes"], entry["summary"], entry["movement"], entry["direction"]),
                             (1, "пример", "", ""))

    def test_existing_reports_keep_movement_and_no_assigned_direction(self):
        self.update(mode="report", elapsed=80)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("ALTER TABLE reports DROP COLUMN direction")
            db.execute("INSERT INTO reports(seconds, summary, movement) VALUES (60, 'тема', 'разминка')")
            db.commit()
        entry, = json.loads(self.cli("dashboard").stdout)["history"]
        self.assertEqual((entry["summary"], entry["movement"], entry["direction"]), ("тема", "разминка", ""))
        self.assertEqual(self.state()["elapsed"], 80)

    def test_direction_choices_survive_history_limit_and_reuse_original_spelling(self):
        self.update(mode="report", elapsed=1500)
        self.cli("report", "--direction=  Системные   сети ", "--movement=done", "--", "--тема")
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.executemany("INSERT INTO reports(seconds, summary) VALUES (60, ?)", [("тема",)] * 50)
            db.commit()
        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertTrue(all(not row["direction"] for row in dashboard["history"]))
        self.assertEqual(dashboard["directions"], [fg.DEFAULT_DIRECTION, "Системные сети"])
        self.update(mode="report", elapsed=1500)
        self.cli("report", "--movement=done", "--direction=системные СЕТИ", "практика")
        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(dashboard["directions"], [fg.DEFAULT_DIRECTION, "Системные сети"])
        self.assertEqual(dashboard["history"][0]["direction"], "Системные сети")
        self.assertIn("Системные сети | --тема", self.cli("history").stdout)

    def test_add_permanent_direction_without_report(self):
        self.update(mode="studying", elapsed=80, credits=2)
        before = self.state()
        self.assertNotEqual(self.cli("add-direction", "   ", check=False).returncode, 0)
        self.assertEqual(self.cli("add-direction", "  Учебные   сети  ").stdout.strip(), "Учебные сети")
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.cli("add-direction", "УЧЕБНЫЕ сети").stdout.strip(), range(4)))
        self.assertEqual(results, ["Учебные сети"] * 4)
        self.assertEqual(before, self.state())
        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(dashboard["history"], [])
        self.assertEqual(dashboard["directions"], [fg.DEFAULT_DIRECTION, "Учебные сети"])

    def test_configured_directions_in_window_and_terminal_follow_edits(self):
        self.cli("add-direction", "Моё направление")
        self.config.write_text(CONFIG.replace("[study]", '[study]\ndirections = [" Сети  Linux ", '
                                              '"сети linux", "МОЁ НАПРАВЛЕНИЕ", "Администрирование Linux"]'))
        self.update(mode="report", elapsed=60)
        expected = [fg.DEFAULT_DIRECTION, "Моё направление", "Сети Linux"]
        with contextlib.closing(sqlite3.connect(self.db)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(json.loads(self.cli("dashboard").stdout)["directions"], expected)
        with patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(sys, "argv", ["fg", "report", "тема"]), \
                patch("builtins.input", side_effect=["3"]), contextlib.redirect_stdout(io.StringIO()):
            fg.main()
        self.config.write_text(CONFIG.replace("[study]", '[study]\ndirections = ["Новое название"]'))
        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(dashboard["directions"], [*expected[:2], "Новое название"])
        self.assertEqual(dashboard["history"][0]["direction"], "Сети Linux")

    def test_catalog_import_and_persistence_after_removing_reports(self):
        self.update(mode="report", elapsed=60)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("DROP TABLE directions")
            for name in ("Сети", " базы  Данных ", "сЕТИ", "", fg.DEFAULT_DIRECTION):
                db.execute("INSERT INTO reports(seconds, summary, direction) VALUES (60, 'тема', ?)", (name,))
            db.commit()
        expected = [fg.DEFAULT_DIRECTION, "Сети", "базы Данных"]
        with ThreadPoolExecutor(4) as pool:
            catalogs = list(pool.map(lambda _: json.loads(self.cli("dashboard").stdout)["directions"], range(4)))
        self.assertEqual(catalogs, [expected] * 4)
        self.cli("report", "--direction=Практика", "--movement=done", "пример")
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("DELETE FROM reports")
            db.commit()
        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(dashboard["history"], [])
        self.assertEqual(dashboard["directions"], [*expected, "Практика"])

    def test_read_commands_during_write_and_rollover(self):
        self.update(date="2001-01-01", mode="unlocked", credits=2, matches_today=3,
                    rest_day=True, elapsed=99)
        with contextlib.closing(sqlite3.connect(self.db)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            before = writer.execute("SELECT data FROM state").fetchone()
            for command in ("status", "dashboard", "history"):
                output = self.cli(command).stdout
                if command != "history":
                    state = json.loads(output)
                    self.assertEqual((state["mode"], state["credits"], state["rest_day"]),
                                     ("locked", 0, False))
                    self.assertEqual(state["elapsed"], 99)
            writer.rollback()
            self.assertEqual(before, writer.execute("SELECT data FROM state").fetchone())
        self.cli("start")
        self.assertEqual(self.state()["mode"], "studying")

    def test_window_sample_outside_write_transaction(self):
        self.update(mode="studying")
        def sample():
            with contextlib.closing(sqlite3.connect(self.db, timeout=0)) as writer:
                writer.execute("BEGIN IMMEDIATE")
            return "foot"
        with patch.object(fg, "active_app", sample), patch.object(sys, "argv", ["fg", "ui-state", "idle"]):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                fg.main()
        self.assertTrue(json.loads(output.getvalue())["idle"])
        self.assertEqual(self.state()["active_app"], "foot")

    def test_terminal_report_can_skip_direction(self):
        self.update(mode="report", elapsed=1500)
        with patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(sys, "argv", ["fg", "report", "пример"]), \
                patch("builtins.input", side_effect=[""]) as prompt, contextlib.redirect_stdout(io.StringIO()):
            fg.main()
        self.assertEqual(prompt.call_count, 1)
        self.assertIn("Направление", prompt.call_args.args[0])
        self.assertEqual(self.state()["mode"], "unlocked")

    def test_terminal_direction_add_select_and_reuse(self):
        for answers, direction in ((["1"], fg.DEFAULT_DIRECTION), (["+", "Сети"], "Сети"),
                                   (["9", "2"], "Сети")):
            self.update(mode="report", elapsed=1500)
            with patch.object(sys.stdin, "isatty", return_value=True), \
                    patch.object(sys, "argv", ["fg", "report", "тема"]), \
                    patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(io.StringIO()):
                fg.main()
            self.assertEqual(json.loads(self.cli("dashboard").stdout)["history"][0]["direction"], direction)

    def test_reconnect_in_gui_data(self):
        self.update(active_match_id="1", match_last_seen=fg.time.time())
        self.assertTrue(json.loads(self.cli("dashboard").stdout)["reconnect_allowed"])
        self.update(match_last_seen=1)
        self.assertFalse(json.loads(self.cli("dashboard").stdout)["reconnect_allowed"])

    def test_invalid_settings_report_field(self):
        for old, new, key in (
            ('23:00', '24:30', 'quiet_hours_start'),
            ('53000', '65536', 'gsi_port'),
            ('["Foot"]', '[1]', 'allowed_apps'),
            ('[study]', '[study]\ndirections = "Сети"', 'study.directions'),
            ('[study]', '[study]\ndirections = [1]', 'study.directions'),
            ('[study]', '[study]\ndirections = ["  "]', 'study.directions'),
            ('matches_per_session = 2', 'matches_per_session = -1', 'matches_per_session'),
            ('session_minutes = 25', '', 'session_minutes'),
            ('enabled = false', 'enabled = 1', 'enabled'),
        ):
            with self.subTest(key=key):
                self.config.write_text(CONFIG.replace(old, new))
                result = self.cli("dashboard", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_invalid_toml_and_missing_file(self):
        self.config.write_text("[")
        self.assertIn("Ошибка чтения", self.cli("status", check=False).stderr)
        self.config.unlink()
        self.assertIn("Ошибка чтения", self.cli("status", check=False).stderr)
        self.assertFalse(self.db.exists())

    def test_bind_failure_preserves_study(self):
        self.update(mode="studying", elapsed=19)
        with patch.object(fg, "HTTPServer", side_effect=OSError("port occupied")):
            with self.assertRaises(OSError):
                fg.daemon()
        self.assertEqual(self.state()["mode"], "studying")
        self.assertEqual(self.state()["elapsed"], 19)

    def test_uninstaller_archives_launcher_assets(self):
        shell = self.home / ".config/omarchy/shell.json"
        shell.parent.mkdir(parents=True)
        shell.write_text('{"bar":{"layout":{"right":[{"id":"clock"},{"id":"focusguard"}]}}}')
        assets = [self.home / ".local/share/applications/focusguard.desktop",
                  self.home / ".local/share/icons/focusguard.svg"]
        for path in assets:
            path.parent.mkdir(parents=True)
            path.write_text(path.name)
        self.db.parent.mkdir(parents=True)
        (self.home / "focusguard").mkdir()
        fakebin = self.home / "bin"
        fakebin.mkdir()
        systemctl = fakebin / "systemctl"
        systemctl.write_text("#!/bin/sh\nexit 0\n")
        systemctl.chmod(0o700)
        subprocess.run(["bash", str(ROOT / "integrations/focusguard-uninstall")],
                       env={"HOME": str(self.home), "PATH": f"{fakebin}:/usr/bin"},
                       text=True, input="y\n", capture_output=True, check=True, timeout=5)
        archive, = self.home.glob("focusguard-archive.*")
        for path in assets:
            self.assertFalse(path.exists())
            self.assertEqual((archive / path.name).read_text(), path.name)
        self.assertEqual(json.loads(shell.read_text())["bar"]["layout"]["right"], [{"id":"clock"}])

    def test_study_timer_filters_samples_and_reaches_goal(self):
        now = [100.]
        cfg = fg.config()
        for app, idle, age, delta, increment in (
            ("foot", False, 0, 1, 1), ("foot", True, 0, 1, 0),
            ("other", False, 0, 1, 0), ("foot", False, 11, 1, 0),
            ("foot", False, 0, 4, 0),
        ):
            with self.subTest(app=app, idle=idle, age=age, delta=delta):
                self.update(mode="studying", elapsed=1499, active_app=app,
                            idle=idle, idle_seen=now[0]+delta-age)
                sleeps = iter([delta])

                def tick(_):
                    now[0] += next(sleeps)

                with contextlib.closing(fg.connect()) as db, \
                        patch.object(fg.time, "monotonic", side_effect=lambda: now[0]), \
                        patch.object(fg.time, "sleep", side_effect=tick), \
                        patch.object(fg, "config", return_value=cfg), \
                        patch.object(fg, "notify") as notice:
                    with self.assertRaises(StopIteration):
                        fg.run_timer(db, SimpleNamespace(focusguard_config=fg.config()))
                state = self.state()
                self.assertEqual(state["elapsed"], 1499 + increment)
                self.assertEqual(state["mode"], "report" if increment else "studying")
                self.assertEqual(notice.call_count, increment)

    def test_daemon_start_pauses_saved_study(self):
        self.update(mode="studying", elapsed=143, idle_seen=42, active_app="foot")
        with patch.object(fg, "HTTPServer"), patch.object(fg, "start_gsi"), \
                patch.object(fg, "run_timer"), contextlib.redirect_stdout(io.StringIO()):
            fg.daemon()
        state = self.state()
        self.assertEqual((state["mode"], state["elapsed"], state["idle_seen"], state["active_app"]),
                         ("paused", 143, 0, ""))

    def test_extension_pause_resume_finish(self):
        self.update(mode="report", elapsed=1500)
        self.cli("continue")
        self.assertEqual(self.state()["next_checkpoint"], 2100)
        self.cli("pause")
        self.assertEqual(self.state()["mode"], "paused")
        self.cli("start")
        self.assertEqual(self.state()["elapsed"], 1500)
        self.cli("finish")
        self.assertEqual(self.state()["mode"], "report")

    def test_report_atomic_and_capped(self):
        self.update(mode="report", elapsed=1500, matches_today=4)
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(lambda _: self.cli("report", "--movement=done", "пример"), range(3)))
        output = json.loads(self.cli("dashboard").stdout)
        self.assertEqual((output["credits"], len(output["history"])), (1, 1))
        self.update(mode="report", elapsed=1500, matches_today=5)
        self.cli("report", "--movement=done", "пример")
        self.assertEqual(self.state()["mode"], "locked")

    def test_timed_game_rewards_and_accounting(self):
        self.update(credits=2, active_match_id="1", match_last_seen=fg.time.time())
        self.assertEqual(self.cli("launch-timed", "--", "/usr/bin/true", check=False).returncode, 1)
        self.update(mode="report", elapsed=1500, matches_today=5)
        self.cli("report", "--movement=done", "первое")
        self.config.write_text(CONFIG.replace("[gaming]", "[gaming]\ngame_minutes_per_session = 12"))
        self.update(mode="report", elapsed=1500)
        self.cli("report", "--movement=done", "второе")
        cfg = fg.config()
        with contextlib.closing(fg.connect()) as db:
            day, rest, amount, tick = fg.game_budget(db, cfg)
            self.assertEqual((rest, amount), (False, 42 * 60))
            with patch.object(fg.time, "monotonic", return_value=tick + 23):
                self.assertEqual(fg.game_budget(db, cfg, tick, day)[2], amount - 23)
                self.assertEqual(fg.game_budget(db, cfg, tick + 10, day)[2], amount - 23)
            self.cli("rest")
            self.assertTrue(fg.game_budget(db, cfg)[1])
            self.cli("rest-off")
            self.assertEqual(fg.game_budget(db, cfg, 90, day, True)[2], amount - 23)
            self.assertEqual(fg.game_budget(db, cfg, 90, "2000-01-01")[2], amount - 23)
        output = json.loads(self.cli("dashboard").stdout)
        self.assertEqual(output["game_seconds_left"], amount - 23)
        self.assertEqual((output["matches_today"], output["credits"]), (5, 0))

    def test_timed_game_legacy_reports_and_midnight(self):
        with contextlib.closing(fg.connect()) as db:
            db.execute("INSERT INTO reports(seconds, summary) VALUES (1500, 'старый')")
            db.commit()
            day, _, amount, _ = fg.game_budget(db, fg.config())
            self.assertEqual(amount, 1800)
            db.execute("UPDATE reports SET created_at='2001-01-01'")
            db.commit()
            self.update(date="2001-01-01", game_time_date="2001-01-01", game_seconds_left=99,
                        rest_day=True)
            self.assertEqual(fg.game_budget(db, fg.config())[:3], (day, False, 0))

    def test_timed_warning_and_scoped_stop(self):
        self.config.write_text(CONFIG.replace("enabled = false", "enabled = true"))
        day = fg.date.today().isoformat()
        self.update(game_time_date=day, game_seconds_left=301)
        child = Mock()
        child.poll.return_value = None
        # Enter both warning windows, stay through each four-sound series, then reach zero.
        ticks = [101, 102, 103, 104, 105, 341, 342, 343, 344, 345, 401]
        child.wait.side_effect = [subprocess.TimeoutExpired("game", 1)] * len(ticks) + [0]
        steam_env = {"STEAM_LAUNCH_WRAPPER_SCOPE": "1", "PRESSURE_VESSEL_SYSTEMD_SCOPE": "1"}
        replies = {"hyprctl": "ok\n", "notify-send": "42\n", "pw-play": "", "systemctl": ""}

        def run_command(args, **kwargs):
            return SimpleNamespace(returncode=0, stdout=replies[args[0]])

        with patch.dict(os.environ, steam_env), \
                patch.object(fg.subprocess, "Popen", return_value=child) as spawn, \
                patch.object(fg.subprocess, "run", side_effect=run_command) as control, \
                patch.object(fg.time, "monotonic", side_effect=[90, 92, 100, *ticks]), \
                patch.object(fg, "game_deadline", side_effect=lambda d, r, left: left):
            self.assertEqual(fg.launch_timed(["--", "launcher", "two words"]), 0)
            for key in steam_env:
                self.assertEqual(os.environ[key], "1")
                self.assertEqual(spawn.call_args.kwargs["env"][key], "0")
        args = spawn.call_args.args[0]
        self.assertEqual(args[-3:], ["--", "launcher", "two words"])
        unit, = [a.removeprefix("--unit=") for a in args if a.startswith("--unit=")]
        self.assertRegex(unit, r"^focusguard-game-[0-9a-f]{32}\.scope$")
        commands = [call.args[0] for call in control.call_args_list]
        self.assertEqual([cmd[0] for cmd in commands],
                         (["hyprctl", "notify-send"] + ["pw-play"] * 4) * 2 + ["systemctl"])
        for offset, minutes in ((0, 5), (6, 1)):
            message = f"До закрытия игры осталось {minutes} мин. Сохрани прогресс."
            self.assertEqual(commands[offset], ["hyprctl", "notify", "0", "15000", "0",
                                                f"fontsize:24 FocusGuard · {message}"])
            options = ["--urgency=critical", "--expire-time=0", "--print-id"]
            if minutes == 1:
                options.append("--replace-id=42")
            self.assertEqual(commands[offset + 1], ["notify-send", *options, "FocusGuard", message])
        self.assertEqual(commands[2], ["pw-play", "--media-role", "Notification",
                                       "/usr/share/sounds/freedesktop/stereo/dialog-warning.oga"])
        self.assertEqual(commands[-1], ["systemctl", "--user", "stop", unit])
        self.assertEqual(self.state()["game_seconds_left"], 0)

    def test_timed_warning_retries_card_without_repeating_sound(self):
        self.config.write_text(CONFIG.replace("enabled = false", "enabled = true"))
        self.update(game_time_date=fg.date.today().isoformat(), game_seconds_left=300)
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("game", 1)] * 4 + [0]
        notice_ticks = []

        def run_command(args, **kwargs):
            if args[0] == "pw-play":
                raise FileNotFoundError("pw-play")
            if args[0] == "notify-send":
                notice_ticks.append(child.wait.call_count)
                return SimpleNamespace(returncode=int(len(notice_ticks) == 1), stdout="42")
            return SimpleNamespace(returncode=0, stdout="ok")

        with patch.object(fg.subprocess, "Popen", return_value=child), \
                patch.object(fg.subprocess, "run", side_effect=run_command) as commands, \
                patch.object(fg.time, "monotonic", side_effect=[100, 100, 100, 101, 115, 145, 400]), \
                patch.object(fg, "game_deadline", side_effect=lambda d, r, left: left), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fg.launch_timed(["game"]), 0)
        self.assertEqual(notice_ticks, [0, 2])
        self.assertEqual([call.args[0][0] for call in commands.call_args_list],
                         ["hyprctl", "notify-send", "pw-play", "notify-send", "systemctl"])
        self.assertEqual(self.state()["game_seconds_left"], 0)

    def test_timed_overlay_retry_during_final_minute(self):
        overlay_times, cards, sounds = [], [], []

        def run_command(args):
            if args[0] == "hyprctl":
                overlay_times.append(now)
                return "ok" if len(overlay_times) > 1 else None
            if args[0] == "notify-send":
                cards.append(args)
                return "42"
            sounds.append(now)
            return ""

        warnings = fg.TimedGameWarnings()
        with patch.object(fg, "run_notification_command", side_effect=run_command), \
                contextlib.redirect_stderr(io.StringIO()):
            for now in range(31):
                warnings.update(30 - now, now)
        self.assertEqual(overlay_times, [0, 15])
        self.assertEqual(len(cards), 1)
        self.assertIn("30 с.", cards[0][-1])
        self.assertEqual(sounds, [0, 1, 2, 3])

    def test_timed_alerts_rearm_on_top_up(self):
        warnings = fg.TimedGameWarnings()
        replies = {"hyprctl": "ok", "notify-send": "42", "pw-play": ""}
        with patch.object(fg, "run_notification_command", side_effect=lambda args: replies[args[0]]) as run:
            for now, left in enumerate([20, 200, 150, 60, 59, 400, 301, 300, 299]):
                warnings.update(left, now)
        overlays = [c.args[0][-1] for c in run.call_args_list if c.args[0][0] == "hyprctl"]
        self.assertEqual(len(overlays), 3)
        for overlay, when in zip(overlays, ["20 с.", "1 мин.", "5 мин."]):
            self.assertIn(when, overlay)
        self.assertEqual(sum(c.args[0][0] == "pw-play" for c in run.call_args_list), 5)

    def test_timed_game_with_notifications_disabled(self):
        self.update(game_time_date=fg.date.today().isoformat(), game_seconds_left=30)
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("game", 1), 0]
        with patch.object(fg.subprocess, "Popen", return_value=child), \
                patch.object(fg.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as commands, \
                patch.object(fg.time, "monotonic", side_effect=[100, 100, 100, 130]):
            self.assertEqual(fg.launch_timed(["game"]), 0)
        self.assertEqual(commands.call_count, 1)
        self.assertEqual(commands.call_args.args[0][:3], ["systemctl", "--user", "stop"])

    def test_optional_movement(self):
        self.config.write_text(CONFIG.replace("movement_reps = 5", "movement_reps = 0"))
        self.update(mode="report", elapsed=1500)
        self.cli("report", "пример")
        self.assertEqual(json.loads(self.cli("dashboard").stdout)["history"][0]["movement"], "")

    def test_match_events_and_reconnect(self):
        self.update(mode="unlocked", credits=1)
        def event(phase, match="17"):
            fg.record_game({"map": {"matchid": match, "game_state": "DOTA_GAMERULES_STATE_" + phase}}, fg.config())
        with contextlib.redirect_stdout(io.StringIO()), patch.object(fg, "notify") as notice:
            event("PRE_GAME", "0")
            event("PRE_GAME")
            event("GAME_IN_PROGRESS")
            state = self.state()
            self.assertEqual((state["matches_today"], state["credits"]), (1, 0))
            self.assertTrue(fg.can_launch(state, fg.config()))
            fg.record_game({}, fg.config())
            self.assertEqual(self.state()["game_phase"], "uncertain")
            self.assertTrue(self.state()["pending_game_notice"])
            event("POST_GAME")
            event("GAME_IN_PROGRESS")
            event("POST_GAME")
            notice.assert_called_once()
        self.assertEqual(self.state()["game_phase"], "finished")
        self.assertFalse(fg.can_launch(self.state(), fg.config()))

    def test_reconnect_window_edges(self):
        self.update(active_match_id="42", match_last_seen=1000)
        state, cfg = self.state(), fg.config()
        for now, expected in [(999, False), (1000, True), (1900, True), (1901, False)]:
            with patch.object(fg.time, "time", return_value=now):
                self.assertEqual(fg.reconnect_allowed(state, cfg), expected)

    def test_launch_and_rest_accounting(self):
        self.update(mode="unlocked", credits=1)
        self.assertEqual(self.cli("launch", "--", "/usr/bin/true").returncode, 0)
        self.update(matches_today=5)
        self.assertEqual(self.cli("launch", "--", "/usr/bin/true", check=False).returncode, 1)
        self.cli("rest")
        self.cli("launch", "--", "/usr/bin/true")
        with contextlib.redirect_stdout(io.StringIO()):
            fg.record_game({"map": {"matchid": 1, "game_state": "DOTA_GAMERULES_STATE_PRE_GAME"}}, fg.config())
        self.assertEqual((self.state()["matches_today"], self.state()["credits"]), (6, 1))
        self.cli("rest-off")
        self.assertFalse(self.state()["rest_day"])

    def test_quiet_hours_and_idle_switch(self):
        cfg = fg.config()
        for hour, expected in [("22:59", False), ("23:00", True), ("08:59", True), ("09:00", False)]:
            with patch.object(fg, "datetime") as clock:
                clock.now.return_value.strftime.return_value = hour
                self.assertEqual(fg.quiet_hours(cfg), expected)
        cfg["study"]["idle_timeout_seconds"] = 0
        self.assertFalse(fg.idle_blocked({"idle": True}, cfg))

    def test_up_to_date_database_preserves_user_data(self):
        self.update(mode="report", elapsed=1500, extension_private="пример")
        self.cli("report", "--movement=done", "старый отчёт")
        with contextlib.redirect_stdout(io.StringIO()):
            fg.record_game({"map":{"matchid": "33", "game_state": "DOTA_GAMERULES_STATE_PRE_GAME"}}, fg.config())
            fg.record_game({"map":{"matchid": "33", "game_state": "DOTA_GAMERULES_STATE_POST_GAME"}}, fg.config())
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            before = list(db.iterdump())
            self.cli("status")
            self.cli("dashboard")
            self.cli("history")
            self.assertEqual(before, list(db.iterdump()))
        self.assertEqual(self.state()["extension_private"], "пример")

    def test_report_failure_rolls_back(self):
        self.update(mode="report", elapsed=1500)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("""CREATE TRIGGER state_write_failure BEFORE UPDATE ON state
                          BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
        result = self.cli("report", "--movement=done", "--direction=Сети", "пример", check=False)
        self.assertNotEqual(result.returncode, 0)
        state = json.loads(self.cli("dashboard").stdout)
        self.assertEqual((state["history"], state["mode"], state["credits"]), ([], "report", 0))
        self.assertEqual(state["directions"], [fg.DEFAULT_DIRECTION])

    def test_gsi_http_handler(self):
        for body, code in [(b'{"map":{}}', 200), (b'[]', 400), (b'', 400)]:
            handler = Mock()
            handler.server.close_policy = None
            handler.rfile = io.BytesIO(body)
            handler.server.focusguard_config = fg.config()
            handler.headers = {"Content-Length": str(len(body))}
            with patch.object(fg, "record_game") as record:
                fg.GSIHandler.do_POST(handler)
                if code == 200:
                    handler.send_response.assert_called_once_with(200)
                    record.assert_called_once_with({"map": {}}, handler.server.focusguard_config)
                else:
                    handler.send_error.assert_called_once_with(400)
                    record.assert_not_called()

    def test_reminder(self):
        self.update(mode="locked")
        self.config.write_text(CONFIG.replace("reminder_interval_minutes = 60",
                                              "reminder_interval_minutes = 1"))
        with contextlib.closing(fg.connect()) as db, \
                patch.object(fg, "quiet_hours", return_value=False), \
                patch.object(fg.time, "monotonic", side_effect=[100, 161, 161]), \
                patch.object(fg.time, "sleep", side_effect=[None, StopIteration]), \
                patch.object(fg, "notify") as notice:
            with self.assertRaises(StopIteration):
                fg.run_timer(db, SimpleNamespace(focusguard_config=fg.config()))
            notice.assert_called_once()

    def test_gui_observes_daily_limit_with_leftover_credit(self):
        self.update(mode="unlocked", credits=1, matches_today=5)
        self.assertFalse(json.loads(self.cli("dashboard").stdout)["can_launch"])

    def test_out_of_order_panel_readings(self):
        self.update(active_app="foot", idle_seen=102, idle=True)
        with patch.object(fg, "active_app", return_value="old"), \
                patch.object(fg.time, "monotonic", side_effect=[100, 101, 103]), \
                patch.object(sys, "argv", ["fg", "ui-state", "active"]), \
                contextlib.redirect_stdout(io.StringIO()):
            fg.main()
        self.assertEqual(self.state()["active_app"], "foot")
        self.assertTrue(self.state()["idle"])

    def test_voluntary_study_during_rest_with_credits(self):
        self.update(mode="unlocked", credits=2, matches_today=4)
        self.cli("rest")
        self.cli("start")
        self.cli("pause")
        self.cli("start")
        state = self.state()
        self.assertEqual((state["mode"], state["credits"], state["rest_day"]),
                         ("studying", 2, True))

        self.update(elapsed=1499, active_app="foot", idle=False, idle_seen=101)
        server = SimpleNamespace(focusguard_config=fg.config())
        with contextlib.closing(fg.connect()) as db, \
                patch.object(fg.time, "monotonic", side_effect=[100, 101, 101]), \
                patch.object(fg.time, "sleep", side_effect=[None, StopIteration]):
            with self.assertRaises(StopIteration):
                fg.run_timer(db, server)
        self.assertEqual(self.state()["mode"], "report")
        self.cli("report", "--movement=done", "пример")
        state = self.state()
        self.assertEqual((state["credits"], state["matches_today"], state["rest_day"]),
                         (1, 4, True))

    def test_two_study_sessions_without_spending_credits(self):
        cfg = fg.config()
        server = SimpleNamespace(focusguard_config=cfg)

        for expected_credits, summary in ((0, "Первое"), (2, "Второе")):
            with self.subTest(summary=summary):
                self.cli("start")
                state = self.state()
                self.assertEqual((state["mode"], state["elapsed"], state["credits"]),
                                 ("studying", 0, expected_credits))
                self.assertFalse(state["rest_day"])

                self.update(elapsed=1499, active_app="foot", idle=False, idle_seen=101)
                self.cli("pause")
                self.assertEqual(self.state()["mode"], "paused")
                self.cli("start")
                self.assertEqual(self.state()["elapsed"], 1499)

                with contextlib.closing(fg.connect()) as db, \
                        patch.object(fg.time, "monotonic", side_effect=[100, 101, 101]), \
                        patch.object(fg.time, "sleep", side_effect=[None, StopIteration]):
                    with self.assertRaises(StopIteration):
                        fg.run_timer(db, server)
                self.cli("start")
                self.assertEqual(self.state()["mode"], "report")
                self.cli("report", "--movement=done", summary)

        dashboard = json.loads(self.cli("dashboard").stdout)
        self.assertEqual([entry["minutes"] for entry in dashboard["history"]], [25, 25])
        self.assertEqual(dashboard["today_minutes"], 50)
        self.assertEqual((dashboard["credits"], dashboard["matches_today"]), (2, 0))
        self.assertTrue(dashboard["can_launch"])

    def test_spending_last_credit_preserves_open_study(self):
        for match_id, mode in enumerate(("studying", "paused", "report"), start=1):
            with self.subTest(mode=mode):
                self.update(mode=mode, credits=1, elapsed=1500)
                event = {"map": {"matchid": match_id,
                                 "game_state": "DOTA_GAMERULES_STATE_PRE_GAME"}}
                with contextlib.redirect_stdout(io.StringIO()):
                    fg.record_game(event, fg.config())
                state = self.state()
                self.assertEqual((state["mode"], state["credits"], state["elapsed"]),
                                 (mode, 0, 1500))

    def test_gsi_reminders_resume_only_after_grace(self):
        today = fg.date.today()
        self.enterContext(patch.object(fg, "date")).today.return_value = today
        cfg = fg.config()
        cfg["notifications"]["reminder_interval_minutes"] = 1
        server = SimpleNamespace(focusguard_config=cfg)
        with contextlib.redirect_stdout(io.StringIO()), patch.object(fg.time, "time", return_value=100):
            fg.record_game({"map": {"matchid": 1, "game_state": "DOTA_GAMERULES_STATE_PRE_GAME"}}, cfg)
        self.assertTrue(self.state()["pending_game_notice"])

        with contextlib.closing(fg.connect()) as db, \
                patch.object(fg, "quiet_hours", return_value=False), \
                patch.object(fg.time, "monotonic", side_effect=[100, 161, 161, 162, 162]), \
                patch.object(fg.time, "time", side_effect=[1000, 1001]), \
                patch.object(fg.time, "sleep", side_effect=[None, None, StopIteration]), \
                patch.object(fg, "config", return_value=cfg), patch.object(fg, "notify") as notice:
            with self.assertRaises(StopIteration):
                fg.run_timer(db, server)
            notice.assert_called_once_with("Напоминание: можешь начать учебную сессию.", cfg)

        state = self.state()
        self.assertFalse(state["pending_game_notice"])
        self.assertEqual(state["game_phase"], "uncertain")
        self.assertEqual(state["active_match_id"], "1")
        with contextlib.redirect_stdout(io.StringIO()):
            fg.record_game({"map": {"matchid": 1, "game_state": "DOTA_GAMERULES_STATE_POST_GAME"}}, cfg)
        self.assertEqual(self.state()["game_phase"], "finished")
        self.assertEqual(self.state()["matches_today"], 1)

    def test_invalid_toml_keeps_daemon_running_and_valid_edit_recovers(self):
        cfg = fg.config()
        server = SimpleNamespace(focusguard_config=cfg)
        self.update(mode="studying", elapsed=1496, active_app="foot", idle_seen=100)

        def edits():
            self.config.write_text("[broken")
            yield
            self.assertIs(server.focusguard_config, cfg)
            self.assertEqual(fg.load_state(db)["elapsed"], 1497)
            yield
            self.assertEqual(fg.load_state(db)["elapsed"], 1498)
            self.config.write_text(CONFIG.replace("session_minutes = 25", "session_minutes = 24"))
            yield

        ticks = edits()
        with contextlib.closing(fg.connect()) as db, \
                patch.object(fg.time, "monotonic", side_effect=[100, 101, 101, 102, 102, 103, 103]), \
                patch.object(fg.time, "sleep", side_effect=lambda _: next(ticks)), \
                patch.object(fg, "notify") as notice, contextlib.redirect_stderr(io.StringIO()) as log:
            with self.assertRaises(StopIteration):
                fg.run_timer(db, server)
        self.assertEqual(log.getvalue().count("последнюю корректную конфигурацию"), 1)
        self.assertEqual(notice.call_count, 2)
        self.assertIs(notice.call_args_list[0].args[1], cfg)
        self.assertEqual(server.focusguard_config["study"]["session_minutes"], 24)
        self.assertEqual(self.state()["mode"], "report")

    def test_panel_still_saves_sample_during_invalid_toml(self):
        self.update(mode="studying")
        self.config.write_text("[")
        with patch.object(fg, "active_app", return_value="foot"), \
                patch.object(sys, "argv", ["fg", "ui-state", "idle"]):
            with self.assertRaises(fg.ConfigError):
                fg.main()
        self.config.write_text(CONFIG)
        state = self.state()
        self.assertTrue(state["idle"])
        self.assertEqual(state["active_app"], "foot")

    def test_gsi_can_complete_match_using_daemon_config_during_invalid_toml(self):
        cfg = fg.config()
        post = {"map": {"matchid": 1, "game_state": "DOTA_GAMERULES_STATE_POST_GAME"}}
        self.update(mode="unlocked", credits=2)
        with contextlib.redirect_stdout(io.StringIO()), patch.object(fg, "notify") as notice:
            fg.record_game({"map": {"matchid": 1, "game_state": "DOTA_GAMERULES_STATE_PRE_GAME"}}, cfg)
            self.config.write_text("[")
            handler = Mock()
            handler.server.close_policy = None
            handler.server.focusguard_config = cfg
            body = json.dumps(post).encode()
            handler.rfile = io.BytesIO(body)
            handler.headers = {"Content-Length": str(len(body))}
            fg.GSIHandler.do_POST(handler)
            handler.send_response.assert_called_once_with(200)
            notice.assert_called_once_with("Матч завершён. Осталось каток: 1", cfg)
        self.config.write_text(CONFIG)
        self.assertEqual(self.state()["game_phase"], "finished")


class AutoCloseTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data = self.home / ".local/share/focusguard"
        self.db = data / "focusguard.db"
        self.config = self.home / ".config/focusguard/config.toml"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(CONFIG.replace(
            "gsi_port = 53000",
            "gsi_port = 53000\nauto_close_enabled = true",
        ).replace("enabled = false", "enabled = true"))
        self.enterContext(patch.multiple(fg, CONFIG=self.config, DATA=data, DB=self.db))
        self.clock = int(fg.time.time())
        self.monotonic = fg.time.monotonic()
        today = fg.date.today()
        self.enterContext(patch.object(fg, "date")).today.return_value = today
        self.policy = fg.DotaAutoClose()
        self.addCleanup(self.policy.reset)
        self.signal = self.enterContext(patch.object(fg.signal, "pidfd_send_signal"))
        self.notice = self.enterContext(patch.object(fg, "notify", return_value=True))
        self.owner = self.enterContext(patch.object(fg, "owns_dota_socket", return_value=True))
        self.enterContext(patch.object(fg, "gsi_socket_inode", return_value="socket:[1]"))
        self.enterContext(patch.object(self.policy, "attach", side_effect=self.attach))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.update(credits=1, mode="unlocked")

    def attach(self, _):
        self.policy.pidfd = os.open(os.devnull, os.O_RDONLY)
        self.policy.process = Path("/proc/1")
        self.policy.executable = fg.DOTA_EXECUTABLE
        return True

    def update(self, **changes):
        with contextlib.closing(fg.connect()) as db:
            state = fg.load_state(db)
            state.update(changes)
            fg.save_state(db, state)

    def event(self, phase, second, *, match=1, packet_second=None, app=570):
        data = {"provider": {"appid": app, "timestamp": self.clock + (
            second if packet_second is None else packet_second
        )}}
        if phase is not None:
            data["map"] = {"matchid": match, "game_state": "DOTA_GAMERULES_STATE_" + phase}
        with patch.object(fg.time, "time", return_value=self.clock + second), \
                patch.object(fg.time, "monotonic", return_value=self.monotonic + second):
            fg.record_game(data, self.policy_cfg, self.policy, Mock())

    def start(self):
        self.policy_cfg = fg.config()
        self.event("PRE_GAME", 0)
        self.event("GAME_IN_PROGRESS", 2)

    def schedule(self):
        self.start()
        self.event("POST_GAME", 3)

    def test_only_fresh_confirmation_after_delay_sends_one_sigterm(self):
        self.schedule()
        pidfd = self.policy.pidfd
        self.assertIn("cancel-close", self.notice.call_args.args[0])
        self.event("POST_GAME", 12)
        self.signal.assert_not_called()
        self.event("POST_GAME", 13)
        self.event("POST_GAME", 14)
        self.signal.assert_called_once_with(pidfd, fg.signal.SIGTERM)

    def test_no_finish_event_never_closes_active_game(self):
        self.start()
        self.event("GAME_IN_PROGRESS", 12)
        self.event("GAME_IN_PROGRESS", 22)
        self.signal.assert_not_called()
        self.notice.assert_not_called()

    def test_unknown_state_or_reconnect_during_delay_disarms(self):
        for phase, match in [(None, 1), ("GAME_IN_PROGRESS", 1), ("PRE_GAME", 2)]:
            with self.subTest(phase=phase, match=match):
                # Rebuild a fresh history for each sequence.
                with contextlib.closing(fg.connect()) as db, db:
                    for table in ("matches", "match_finishes"):
                        db.execute(f"DROP TABLE IF EXISTS {table}")
                self.update(credits=1, matches_today=0, rest_day=False)
                self.schedule()
                self.event(phase, 6, match=match)
                self.event("POST_GAME", 13)
                self.signal.assert_not_called()

    def test_lost_stream_cannot_use_late_confirmation(self):
        self.schedule()
        self.event("POST_GAME", 16)
        self.signal.assert_not_called()

    def test_stale_duplicate_cannot_confirm_short_delay(self):
        self.config.write_text(self.config.read_text().replace(
            "auto_close_enabled = true",
            "auto_close_enabled = true\nauto_close_delay_seconds = 2",
        ))
        self.schedule()
        self.event("POST_GAME", 5, packet_second=3)
        self.signal.assert_not_called()
        self.event("POST_GAME", 6)
        self.signal.assert_called_once()

    def test_uncertain_state_before_finish_prevents_scheduling(self):
        self.start()
        self.event(None, 3)
        self.event("POST_GAME", 4)
        self.event("POST_GAME", 14)
        self.signal.assert_not_called()
        self.assertNotIn("cancel-close", self.notice.call_args.args[0])

    def test_rest_bypasses_autoclose(self):
        self.update(rest_day=True, credits=0)
        self.schedule()
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()
        self.policy.attach.assert_not_called()

    def test_unpermitted_match_does_not_schedule(self):
        self.update(matches_today=5)
        self.schedule()
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()
        self.policy.attach.assert_not_called()

    def test_with_remaining_credits_does_not_schedule(self):
        self.update(credits=2)
        self.schedule()
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()
        self.policy.attach.assert_not_called()

    def test_no_signal_if_peer_changes(self):
        self.schedule()
        self.owner.return_value = False
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()

    def test_no_signal_if_notification_fails(self):
        self.notice.return_value = False
        self.schedule()
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()

    def test_cancel_command_works_even_if_toml_invalid(self):
        self.schedule()
        config_text = self.config.read_text()
        self.config.write_text("[")
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "focusguard.py"), "cancel-close"],
            env={**os.environ, "HOME": str(self.home)}, text=True, capture_output=True,
            timeout=5, check=True,
        )
        self.assertIn("Автовыход отменён.", result.stdout)
        self.config.write_text(config_text)
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()

    def test_invalid_or_disabled_config_cannot_close(self):
        self.schedule()
        self.config.write_text(self.config.read_text().replace(
            "auto_close_enabled = true", "auto_close_enabled = false"
        ))
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()

    def test_uncertain_db_phase_cannot_schedule_from_late_post(self):
        self.start()
        self.update(game_phase="uncertain")
        self.event("POST_GAME", 3)
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()
        self.assertNotIn("cancel-close", self.notice.call_args.args[0])

    def test_blind_post_game_without_tracking_never_closes(self):
        self.policy_cfg = fg.config()
        self.update(credits=0, active_match_id="1", game_phase="in_match")
        self.event("POST_GAME", 3)
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()

    def test_disabled_by_default(self):
        self.config.write_text(CONFIG)
        self.start()
        self.event("POST_GAME", 3)
        self.event("POST_GAME", 13)
        self.policy.attach.assert_not_called()
        self.signal.assert_not_called()

    def test_rest_in_countdown_cancels_pending_close(self):
        self.schedule()
        for command in ("rest", "rest-off"):
            with patch.object(sys, "argv", ["fg", command]):
                fg.main()
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()

    def test_invalid_http_payload_disarms(self):
        self.schedule()
        handler = Mock()
        handler.server.close_policy = self.policy
        handler.headers = {"Content-Length": "1"}
        handler.rfile = io.BytesIO(b"[")
        fg.GSIHandler.do_POST(handler)
        handler.send_error.assert_called_once_with(400)
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()

    def test_invalid_autoclose_settings_are_rejected(self):
        original = self.config.read_text()
        for setting in ('auto_close_enabled = "true"', 'auto_close_delay_seconds = 0'):
            with self.subTest(setting=setting):
                self.config.write_text(original.replace("auto_close_enabled = true", setting))
                with self.assertRaisesRegex(fg.ConfigError, setting.split()[0]):
                    fg.config()

    def test_wrong_app_disarms(self):
        self.schedule()
        self.event("POST_GAME", 5, app=999)
        self.event("POST_GAME", 13)
        self.signal.assert_not_called()


class DotaSocketTest(unittest.TestCase):
    def test_only_client_socket_and_exact_executable_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "net").mkdir()
            (root / "net/tcp").write_text(
                "header\n"
                " 0: 0100007F:CF08 0100007F:C001 01 0:0 0:0 0 1000 0 98\n"
                " 1: 0100007F:C001 0100007F:CF08 01 0:0 0:0 0 1000 0 99\n"
            )
            connection = Mock()
            connection.getsockname.return_value = ("127.0.0.1", 53000)
            connection.getpeername.return_value = ("127.0.0.1", 49153)
            inode = fg.gsi_socket_inode(connection, root)
            self.assertEqual(inode, "socket:[99]")
            process = root / "123"
            (process / "fd").mkdir(parents=True)
            (process / "exe").symlink_to("/test/steam")
            (process / "fd/1").symlink_to("socket:[99]")
            executable = Path("/test/dota2")
            self.assertFalse(fg.owns_dota_socket(process, inode, executable))
            (process / "exe").unlink()
            (process / "exe").symlink_to(executable)
            self.assertTrue(fg.owns_dota_socket(process, inode, executable))
            self.assertFalse(fg.owns_dota_socket(process, "socket:[98]", executable))
