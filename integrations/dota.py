"""Locate Dota without reading Steam user profiles."""
from pathlib import Path
import re
import shutil
import sys

import steam_library

NAME = "gamestate_integration_focusguard.cfg"
STANDARD = Path.home() / ".local/share/Steam/steamapps/common/dota 2 beta/game/dota"


def locations():
    root = steam_library.steam_root(Path.home())
    try:
        libraries = steam_library.library_paths(root)
    except (OSError, ValueError):
        print(f"⚠ Проверь {root}/steamapps/libraryfolders.vdf. Проверена только основная библиотека.")
        libraries = [root]
    for base in libraries:
        game = base / "steamapps/common/dota 2 beta/game/dota"
        if game.is_dir():
            yield game


def destination(game):
    return game / "cfg/gamestate_integration" / NAME


def template(port):
    source = Path(__file__).with_name(NAME).read_bytes()
    return source.replace(b":53000/", f":{port}/".encode())


def archive(backup):
    try:
        games = list(locations())
    except (OSError, ValueError):
        return
    for index, game in enumerate(games):
        path = destination(game)
        if not path.is_file() or path.is_symlink():
            continue
        try:
            content = path.read_bytes()
            port = re.search(rb"127\.0\.0\.1:(\d{1,5})/", content)
            if port and content == template(int(port[1])):
                target = backup / (NAME if index == 0 else f"{index}-{NAME}")
                shutil.move(path, target)
            else:
                print(f"⚠ Изменённый файл оставлен на месте — {path}")
        except OSError as error:
            print(f"⚠ Проверь {path} вручную — {error}")


if __name__ == "__main__":
    archive(Path(sys.argv[1]))
