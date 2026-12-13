"""Integration tests in isolated homes, without a desktop, network or service manager."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

import maintenance

ROOT = Path(__file__).resolve().parents[1]
PANEL = b'{"bar":{"layout":{"right":[{"id":"clock"}]}}}\n'
SYSTEMCTL = """#!/bin/bash
cd "$HOME" || exit 1
echo "$*" >> calls
[[ "$1" == --user ]] || exit 2
if [[ "$FAIL" == "$2" && ! -f failed ]]; then
    touch failed
    if [[ -n "$EDIT" ]]; then echo edited > "$EDIT"; fi
    if [[ "$STAGE" == yes ]]; then git -C focusguard add README.md; fi
    exit 1
fi
case "$2" in
  show)
    [[ "$3" == focusguard.service ]] || exit 0
    if [[ -f .config/systemd/user/focusguard.service ]]; then
      echo LoadState=loaded
    else
      echo LoadState=not-found
    fi
    if [[ -f running ]]; then echo ActiveState=active; else echo ActiveState=inactive; fi
    if [[ -f enabled ]]; then echo UnitFileState=enabled; else echo UnitFileState=disabled; fi
    echo MainPID=123 ;;
  daemon-reload) if [[ "$STOPPED" == yes ]]; then rm -f running; fi ;;
  enable) touch enabled ;;
  disable) rm -f enabled ;;
  start|restart) touch running ;;
  stop) rm -f running ;;
  list-units) echo "$SCOPES" ;;
esac
exit 0
"""
BOOTSTRAP = """
from pathlib import Path
import os, sys, errno
from unittest.mock import Mock
# Executed in the copied installation and again in the candidate process.
sys.path.insert(0, str(Path.cwd()))
import maintenance as m
from integrations import panel
home = Path.home()
m.BAR = home / "BarModel.js"
m.WAYLAND = home / "qml"
panel.DEFAULTS = home / "defaults.json"
sock = Mock()
sock.__enter__ = lambda self: self
sock.__exit__ = lambda *a: None
if os.getenv("BUSY"):
    sock.bind.side_effect = OSError(errno.EADDRINUSE, "busy")
m.socket.socket = lambda: sock
m.owns_port = lambda pid, port: pid == "123" and (home / "running").exists() and not os.getenv("FOREIGN")
import updater
updater.PROC = home / "proc"
if os.getenv("WRITE_FAIL"):
    def fail_write(fd, mode):
        raise OSError(errno.ENOSPC, "disk full")
    os.fchmod = fail_write
"""


class Installation(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "focusguard"
        self.shell = self.home / ".config/omarchy/shell.json"
        self.config = self.home / ".config/focusguard/config.toml"
        self.db = self.home / ".local/share/focusguard/focusguard.db"
        self.unit = self.home / ".config/systemd/user/focusguard.service"
        self.cli = self.home / ".local/bin/focusguard"
        self.shell.parent.mkdir(parents=True)
        self.shell.write_bytes(PANEL)
        (self.home / "defaults.json").write_bytes(PANEL)
        (self.home / "BarModel.js").write_text("/bar/modules/")
        (self.home / "qml").mkdir()
        (self.home / "qml/test.qmltypes").write_text("/IdleMonitor 0.0 respectInhibitors")
        self.env = {"HOME": str(self.home), "PATH": f"{self.home}/bin:/usr/bin",
                    "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        self.root.mkdir()
        for name in ("focusguard.py", "maintenance.py", "updater.py", "install.py",
                     "steam_library.py", "config.example.toml", ".gitignore", "README.md"):
            shutil.copy(ROOT / name, self.root / name)
        shutil.copytree(ROOT / "integrations", self.root / "integrations")
        shutil.copytree(ROOT / "ui", self.root / "ui")
        (self.home / "bin").mkdir()
        (self.home / "bin/sitecustomize.py").write_text(
            'import sys\nif "import tomllib" not in sys.orig_argv:\n' + textwrap.indent(BOOTSTRAP, "    "))
        for name in ("hyprctl", "quickshell", "notify-send", "systemctl"):
            path = self.home / "bin" / name
            path.write_text(SYSTEMCTL if name == "systemctl" else "#!/bin/sh\nexit 0\n")
            path.chmod(0o700)

    def invoke(self, command="install", ok=True, answer="y", **env):
        args = ([sys.executable, "-B", "install.py"] if command == "install" else
                [str(self.cli if self.cli.exists() else self.root / "focusguard.py"), command])
        result = subprocess.run(args, cwd=self.root,
                                env={**self.env, **env, "PYTHONPATH": str(self.home / "bin")}, input=answer+"\n",
                                text=True, capture_output=True, timeout=10)
        output = result.stdout + result.stderr
        self.assertNotIn("Error in sitecustomize", output)
        self.assertNotIn("Traceback", output)
        self.assertEqual(result.returncode, 0 if ok else 1, output)
        return output

    def init_db(self, **fields):
        self.invoke("status")
        with closing(sqlite3.connect(self.db)) as db:
            state = json.loads(db.execute("SELECT data FROM state").fetchone()[0])
            state.update(idle_seen=time.monotonic(), active_app="foot")
            state.update(fields)
            db.execute("UPDATE state SET data=?", (json.dumps(state),))
            db.execute("INSERT INTO reports(seconds,summary) VALUES (10,'PRIVATE')")
            db.commit()

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                               *args], cwd=cwd or self.root, env=self.env, text=True,
                              capture_output=True, check=True, timeout=6).stdout.strip()

    def prepare_update(self, broken=False):
        self.invoke()
        self.init_db()
        self.git("init", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-m", "original")
        remote = self.home / "origin"
        self.git("clone", str(self.root), str(remote))
        self.git("remote", "add", "origin", str(remote))
        (remote / "README.md").write_text("new")
        with (remote / "integrations/focusguard.service").open("a") as out:
            out.write("# new\n")
        if broken:
            (remote / "focusguard.py").write_text("raise ValueError('bad release')")
        else:
            installer = remote / "install.py"
            installer.write_text(installer.read_text().replace("Настройки готовы", "New installer"))
        self.git("commit", "-am", "release", cwd=remote)
        return self.git("rev-parse", "HEAD")

    def test_rollback_reload_then_repeat(self):
        self.invoke(ok=False, FAIL="daemon-reload")
        self.assertEqual(self.shell.read_bytes(), PANEL)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.unit.exists())
        self.assertFalse(os.path.lexists(self.cli))
        self.invoke()
        self.assertTrue(self.cli.is_symlink())
        self.assertTrue(self.unit.is_file())
        data = self.shell.read_bytes()
        self.assertEqual(data.count(b'"id": "focusguard"'), 1)
        self.assertIn("уже установлен", self.invoke(BUSY="1"))
        self.assertEqual(self.shell.read_bytes(), data)
        self.assertNotIn("restart", (self.home / "calls").read_text())

    def test_start_failure_restores_previous_state(self):
        self.shell.unlink()
        self.config.parent.mkdir(parents=True)
        contents = (self.root / "config.example.toml").read_bytes() + b"# user\n"
        self.config.write_bytes(contents)
        self.invoke(ok=False, FAIL="start")
        self.assertFalse(self.shell.exists())
        self.assertFalse((self.home / "enabled").exists())
        self.assertEqual(self.config.read_bytes(), contents)

    def test_preflight_leaves_files_alone(self):
        for env in ({"FAIL": "show"}, {"BUSY": "1"}):
            self.invoke(ok=False, **env)
        self.shell.write_bytes(b'{"broken":}')
        self.assertIn(str(self.shell), self.invoke(ok=False))
        self.assertEqual(self.shell.read_bytes(), b'{"broken":}')
        self.assertFalse(self.config.exists())
        self.assertFalse(os.path.lexists(self.cli))

    def test_refuse_foreign_files(self):
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text("foreign")
        self.assertIn(str(self.cli), self.invoke(ok=False))
        self.assertEqual(self.cli.read_text(), "foreign")
        self.assertEqual(self.shell.read_bytes(), PANEL)

    def test_foreign_listener_is_not_active_service(self):
        self.invoke()
        self.assertIn("занят", self.invoke(ok=False, BUSY="1", FOREIGN="1"))
        self.assertTrue((self.home / "running").exists())

    def test_other_library_custom_port_and_uninstall(self):
        apps = self.home / ".local/share/Steam/steamapps"
        apps.mkdir(parents=True)
        library = self.home / "Steam Library"
        (apps / "libraryfolders.vdf").write_text('"libraryfolders" { "1" { "path" "' + str(library) + '" } }')
        game = library / "steamapps/common/dota 2 beta/game/dota"
        game.mkdir(parents=True)
        self.config.parent.mkdir(parents=True)
        self.config.write_text((self.root / "config.example.toml").read_text().replace("53000", "53001"))
        self.assertIn("без автовыхода", self.invoke())
        path = game / "cfg/gamestate_integration/gamestate_integration_focusguard.cfg"
        self.assertIn(":53001/", path.read_text())
        subprocess.run([str(self.cli.with_name("focusguard-uninstall"))], cwd=self.home, env=self.env,
                       text=True, input="y\n", capture_output=True, check=True, timeout=6)
        self.assertFalse(path.exists())
        self.assertTrue(next(self.home.glob("focusguard-archive.*/" + path.name)).exists())

    def test_doctor_does_not_create_or_migrate(self):
        self.invoke("doctor", ok=False)
        self.assertFalse(self.db.exists())
        self.invoke()
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE state(id INTEGER, data TEXT)")
        before = self.db.read_bytes()
        self.assertIn("Схема", self.invoke("doctor", ok=False))
        self.assertEqual(self.db.read_bytes(), before)

    def test_doctor_reports_timer_privately(self):
        self.invoke()
        self.init_db(mode="paused", idle=True, active_app="other")
        before = self.db.read_bytes()
        output = self.invoke("doctor")
        for text in ("Ручная пауза", "простой", "allowed_apps"):
            self.assertIn(text, output)
        self.assertNotIn("PRIVATE", output)
        self.assertEqual(self.db.read_bytes(), before)
        self.init_db(idle_seen=0)
        self.assertIn("свежего сигнала", self.invoke("doctor", ok=False))
        self.config.write_text("bad = ")
        self.assertIn(str(self.config), self.invoke("doctor", ok=False))

    def test_update_saves_database_settings_and_previous_version(self):
        old = self.prepare_update()
        config = self.config.read_bytes()
        self.assertIn("New installer", self.invoke("update"))
        self.assertEqual(self.cli.resolve(strict=True), self.root / "focusguard.py")
        self.assertIn("# new", self.unit.read_text())
        self.assertEqual(self.config.read_bytes(), config)
        backup, = self.home.glob("focusguard-backup-*")
        self.assertEqual((backup / "revision").read_text().strip(), old)
        self.assertEqual((backup / "config.toml").read_bytes(), config)
        self.assertTrue((backup / "project.zip").is_file())
        for path in (self.db, backup / "focusguard.db"):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT summary FROM reports").fetchone(), ("PRIVATE",))
        self.assertIn("последняя версия", self.invoke("update"))

    def test_restart_failure_rolls_back_git_and_service(self):
        old = self.prepare_update()
        original = self.unit.read_bytes()
        self.invoke("update", ok=False, FAIL="restart")
        self.assertEqual(self.git("rev-parse", "HEAD"), old)
        self.assertEqual(self.unit.read_bytes(), original)
        self.assertEqual((self.home / "calls").read_text().count("--user restart"), 2)
        self.assertTrue((self.home / "running").exists())

    def test_update_refuses_busy_cancel_and_local_edits(self):
        old = self.prepare_update()
        self.invoke("update", answer="n")
        self.invoke("update", ok=False, SCOPES="busy")
        self.init_db(mode="paused")
        self.invoke("update", ok=False)
        self.init_db(mode="locked", active_match_id="fake")
        self.invoke("update", ok=False)
        (self.root / "README.md").write_text("local")
        self.assertIn("локальные", self.invoke("update", ok=False))
        self.assertEqual(self.git("rev-parse", "HEAD"), old)
        self.assertFalse(list(self.home.glob("focusguard-backup-*")))

    def test_failed_file_write_does_not_publish_partial_install(self):
        self.assertIn("disk full", self.invoke(ok=False, WRITE_FAIL="1"))
        self.assertFalse(self.config.exists())
        self.assertFalse(self.unit.exists())
        self.assertEqual(list((self.home / ".local/share/icons").iterdir()), [])
        self.assertEqual(self.shell.read_bytes(), PANEL)
        self.invoke()

    def test_panel_edit_during_failure_is_preserved(self):
        output = self.invoke(ok=False, FAIL="daemon-reload", EDIT=str(self.shell))
        self.assertIn("изменён во время установки", output)
        self.assertEqual(self.shell.read_text(), "edited\n")
        self.assertFalse(self.config.exists())

    def test_bad_release_never_replaces_live_files(self):
        old = self.prepare_update(broken=True)
        log = self.git("reflog", "show", "HEAD")
        self.assertIn("bad release", self.invoke("update", ok=False))
        self.assertEqual(self.git("rev-parse", "HEAD"), old)
        self.assertEqual(self.git("reflog", "show", "HEAD"), log)
        self.assertNotIn("restart", (self.home / "calls").read_text())

    def test_update_preserves_inactive_disabled_service(self):
        self.prepare_update()
        (self.home / "running").unlink()
        (self.home / "enabled").unlink()
        (self.home / "calls").write_text("")
        self.invoke("update")
        self.assertIn("# new", self.unit.read_text())
        self.assertFalse((self.home / "enabled").exists())
        self.assertFalse((self.home / "running").exists())
        self.assertNotRegex((self.home / "calls").read_text(), r"--user (enable|disable|restart|start|stop)")

    def test_update_does_not_start_service_stopped_during_reload(self):
        old = self.prepare_update()
        output = self.invoke("update", ok=False, STOPPED="yes")
        self.assertIn("Состояние службы изменилось", output)
        self.assertEqual(self.git("rev-parse", "HEAD"), old)
        self.assertFalse((self.home / "running").exists())
        self.assertNotIn("restart", (self.home / "calls").read_text())

    def test_doctor_detects_missing_trigger_without_recreating_it(self):
        self.invoke()
        self.init_db()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("DROP TRIGGER sport_from_report")
        self.assertIn("Схема", self.invoke("doctor", ok=False))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='sport_from_report'").fetchone())

    def test_update_keeps_staged_edits_on_rollback(self):
        self.prepare_update()
        output = self.invoke("update", ok=False, FAIL="restart", EDIT="focusguard/README.md", STAGE="yes")
        self.assertIn("Не удалось завершить откат", output)
        self.assertEqual(self.git("show", ":README.md"), "edited")
        self.assertEqual((self.root / "README.md").read_text(), "edited\n")

    def test_update_does_not_restart_with_modified_unit_on_rollback(self):
        old = self.prepare_update()
        output = self.invoke("update", ok=False, FAIL="restart", EDIT=str(self.unit))
        self.assertIn("Файл службы изменился", output)
        self.assertEqual(self.unit.read_text(), "edited\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), old)
        self.assertEqual((self.home / "calls").read_text().count("--user restart"), 1)

    def test_stale_match_does_not_block_update_after_game_exits(self):
        self.prepare_update()
        self.init_db(active_match_id="fake", match_last_seen=time.time())
        self.assertIn("активный матч", self.invoke("update", ok=False))
        self.init_db(match_last_seen=time.time() - 16 * 60)
        process = self.home / "proc/42/comm"
        process.parent.mkdir(parents=True)
        process.write_text("dota2\n")
        self.assertIn("Закрой Dota", self.invoke("update", ok=False))
        process.unlink()
        self.invoke("update")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT json_extract(data,'$.active_match_id') FROM state").fetchone(),
                             ("fake",))

    def test_cli_symlink_from_outside_repository(self):
        self.invoke()
        result = subprocess.run([str(self.cli), "help"], cwd=self.home, env=self.env, check=True,
                                text=True, capture_output=True, timeout=5)
        self.assertIn("focusguard doctor", result.stdout)
        self.assertIn("focusguard update", result.stdout)
        result = subprocess.run([str(self.cli), "update"], cwd=self.home, env=self.env,
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Установка из ZIP", result.stderr)
        self.assertFalse(self.db.exists())

    def test_port_owner_matches_listener_inode(self):
        with patch.object(Path, "read_text", return_value="header\n0: 0100007F:CF08 0 0A 0 0 0 0 0 42"), \
                patch.object(Path, "iterdir", return_value=[Path("fd")]), \
                patch.object(Path, "readlink", return_value=Path("socket:[42]")):
            self.assertTrue(maintenance.owns_port("123", 53000))
            self.assertFalse(maintenance.owns_port("123", 53001))
