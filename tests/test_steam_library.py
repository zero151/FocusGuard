import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import steam_library as steam


def shortcut(appid, name, options=None):
    raw = b"\x02appid\0" + appid.to_bytes(4, "little")
    raw += b"\x01AppName\0" + name.encode() + b"\0\x01Exe\0/game\0"
    if options is not None:
        raw += b"\x01LaunchOptions\0" + options.encode() + b"\0"
    return raw + b"\x00tags\0\x010\0example\0\x08\x08"


class SteamLibraryTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / ".local/share/Steam"
        self.cfg = self.root / "userdata/77/config"
        self.cfg.mkdir(parents=True)
        self.local = self.cfg / "localconfig.vdf"
        self.initial = (b'// untouched\r\n"UserLocalConfigStore" { "Software" { "Valve" { "Steam" { "apps" {\r\n'
                        b'"570" { "LaunchOptions" "focusguard launch -- %command% -gamestateintegration" }\r\n'
                        b'"10" { "Other" "keep" "LaunchOptions" "MANGOHUD=1 gamemoderun %command% -x" }\r\n'
                        b'"20" { "LastPlayed" "10" } } } } } }\r\n')
        self.local.write_bytes(self.initial)
        self.binary = self.cfg / "shortcuts.vdf"
        self.shortcuts = (b"\x00shortcuts\0\x000\0" + shortcut(1000, "Shortcut", "-arg") +
                          b"\x001\0" + shortcut(1001, "Shortcut") + b"\x08\x08")
        self.binary.write_bytes(self.shortcuts)
        apps = self.root / "steamapps"
        apps.mkdir()
        alternate = self.home / "other library"
        (alternate / "steamapps").mkdir(parents=True)
        (apps / "libraryfolders.vdf").write_text(f'"libraryfolders" {{ "1" {{ "path" "{alternate}" }} }}')
        for appid, name in [(570, "Dota 2"), (10, "A"), (20, "B"), (30, "C"), (40, "Proton Experimental")]:
            folder = alternate / "steamapps" if appid == 20 else apps
            (folder / f"appmanifest_{appid}.acf").write_text(f'"AppState" {{ "appid" "{appid}" "name" "{name}" }}')
        self.running = self.enterContext(patch.object(steam, "steam_running", return_value=False))

    def games(self):
        return steam.Library(self.home).listing()

    def key(self, suffix):
        return next(game["key"] for game in self.games() if game["key"].endswith(":" + suffix))

    def test_existing_entry_and_environment_wrapper(self):
        key = self.key("app:10")
        self.assertEqual(steam.connect_game(self.home, key)["status"], "connected")
        self.assertTrue(next(g for g in self.games() if g["key"] == key)["connected"])
        wrapper = str(self.home / ".local/bin/focusguard").encode() + b" launch-timed -- "
        self.assertEqual(self.local.read_bytes(), self.initial.replace(b"gamemoderun %command%", b"gamemoderun " + wrapper + b"%command%"))
        backup, = self.cfg.glob("localconfig.vdf.focusguard-*.bak")
        self.assertEqual(backup.read_bytes(), self.initial)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        steam.connect_game(self.home, key)
        self.assertEqual(len(list(self.cfg.glob("*.bak"))), 1)

    def test_missing_app_and_missing_option_concurrent(self):
        keys = [self.key("app:20"), self.key("app:30")]
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda key: steam.connect_game(self.home, key), keys))
        games = self.games()
        self.assertTrue(all(g["connected"] for g in games if g["key"] in keys))
        self.assertIn(b'"LastPlayed" "10"', self.local.read_bytes())
        self.assertEqual(self.binary.read_bytes(), self.shortcuts)

    def test_first_app_in_profile(self):
        self.local.write_bytes(b'\xef\xbb\xbf"UserLocalConfigStore" { "Custom" "keep" }')
        key = self.key("app:20")
        steam.connect_game(self.home, key)
        self.assertTrue(next(g for g in self.games() if g["key"] == key)["connected"])

    def test_shortcut_binary_update_and_insert(self):
        for suffix in ("shortcut:1000", "shortcut:1001"):
            key = self.key(suffix)
            before = self.binary.read_bytes()
            steam.connect_game(self.home, key)
            game = steam.Library(self.home).games[key]
            self.assertEqual(steam.wrapper_mode(game.options, self.home / ".local/bin/focusguard"), "time")
            if suffix.endswith("1000"):
                self.assertEqual(self.binary.read_bytes(), before.replace(b"-arg\0", game.options.encode() + b"\0"))
            else:
                addition = b"\x01LaunchOptions\0" + game.options.encode() + b"\0"
                self.assertEqual(self.binary.read_bytes().replace(addition, b"", 1), before)
        self.assertEqual(self.local.read_bytes(), self.initial)

    def test_wait_and_changed_file(self):
        key = self.key("app:10")
        self.running.return_value = True
        self.assertEqual(steam.connect_game(self.home, key)["status"], "waiting")
        self.running.side_effect = [False, True]
        self.assertEqual(steam.connect_game(self.home, key)["status"], "waiting")
        self.assertEqual(self.local.read_bytes(), self.initial)
        def external_update(_):
            self.local.write_bytes(self.initial + b"// concurrent change")
            return False
        self.running.side_effect = external_update
        with self.assertRaisesRegex(steam.LibraryError, "Steam обновил файл"):
            steam.connect_game(self.home, key)
        self.assertEqual(self.local.read_bytes(), self.initial + b"// concurrent change")
        self.assertFalse(list(self.cfg.glob("*.bak")))

    def test_protect_dota_and_ambiguous_template(self):
        with self.assertRaisesRegex(steam.LibraryError, "по матчам"):
            steam.connect_game(self.home, self.key("app:570"))
        original = self.initial.replace(b"gamemoderun %command% -x", b"sh -c 'exec %command% -x'")
        self.local.write_bytes(original)
        with self.assertRaisesRegex(steam.LibraryError, "отдельный аргумент"):
            steam.connect_game(self.home, self.key("app:10"))
        self.assertEqual(self.local.read_bytes(), original)
        self.assertFalse(list(self.cfg.glob("*.bak")))

    def test_profile_switch_and_corrupt_shortcuts(self):
        key = self.key("shortcut:1000")
        other = self.root / "userdata/78/config"
        other.mkdir(parents=True)
        (other / self.local.name).write_bytes(self.initial)
        (self.root / "config").mkdir()
        login = self.root / "config/loginusers.vdf"
        login.write_text('"users" { "78" { "MostRecent" "1" } "77" { "Timestamp" "100" } }')
        with self.assertRaisesRegex(steam.LibraryError, "профиль изменились"):
            steam.connect_game(self.home, key)
        login.write_text('"users" { "78" { "Timestamp" "1" } "77" { "Timestamp" "100" } }')
        self.binary.write_bytes(self.shortcuts[:-1])
        with self.assertRaises(steam.LibraryError):
            steam.connect_game(self.home, key)
        self.assertEqual(self.binary.read_bytes(), self.shortcuts[:-1])
        self.assertEqual(self.local.read_bytes(), self.initial)

    def test_cli_listing_without_focusguard_database(self):
        result = subprocess.run([sys.executable, "-B", str(Path(steam.__file__).with_name("focusguard.py")), "steam-games"],
                                env={**os.environ, "HOME": str(self.home)}, capture_output=True, check=True, text=True)
        games = json.loads(result.stdout)["games"]
        self.assertEqual([g["name"] for g in games], ["Dota 2", "A", "B", "C", "Shortcut", "Shortcut"])
        self.assertEqual([g["name"] for g in games if g["connected"]], ["Dota 2"])
        self.assertFalse((self.home / ".local/share/focusguard/focusguard.db").exists())
