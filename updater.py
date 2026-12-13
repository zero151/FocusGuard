"""Explicit, fast-forward-only releases with a local recovery copy."""
from contextlib import closing, ExitStack
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import focusguard as fg
import install
from maintenance import BIN, ERRORS, ROOT, SERVICE, UNIT, database, service, systemctl

# ROOT is the temporary checkout while applying a candidate.
PROJECT = (fg.HOME / "focusguard").resolve()
PROC = Path("/proc")


def git(*args, **env):
    result = subprocess.run(["git", *args], cwd=PROJECT, capture_output=True, text=True,
                            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **env}, timeout=90)
    if result.returncode:
        raise ValueError(f"Ошибка git {args[0]}. Проверь git status, доступ к origin и историю main.")
    return result.stdout.strip()


def clean():
    if git("rev-parse", "--show-toplevel") != str(PROJECT) or git("branch", "--show-current") != "main":
        raise ValueError("Для обновления нужна установка из Git на ветке main.")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Есть локальные изменения. Сохрани их и проверь git status перед обновлением.")


def idle():
    with closing(database()) as db:
        flags = db.execute("""
            SELECT json_extract(data,'$.mode') IN ('locked','unlocked'),
                   coalesce(json_extract(data,'$.active_match_id'),'') != '',
                   json_extract(data,'$.match_last_seen')
            FROM state WHERE id=1
        """).fetchone()
    if not flags or flags[0] != 1:
        raise ValueError("Заверши занятие и заполни отчёт перед обновлением.")
    if flags[1]:
        seen = flags[2]
        grace = fg.config()["gaming"].get("reconnect_grace_minutes", 15)
        if (not isinstance(seen, (int, float)) or not math.isfinite(seen) or seen <= 0
                or time.time() - seen <= max(0, grace) * 60):
            raise ValueError("Проверь активный матч и дождись конца срока переподключения.")
    for path in PROC.glob("[0-9]*/comm"):
        try:
            if path.stat().st_uid == os.getuid() and path.read_bytes().strip() == b"dota2":
                raise ValueError("Закрой Dota 2 перед обновлением.")
        except (FileNotFoundError, ProcessLookupError):
            continue
    if systemctl("list-units", "--no-legend", "--state=active", "focusguard-game-*.scope").strip():
        raise ValueError("Закрой подключённые игры перед обновлением.")


def backup(old):
    folder = Path(tempfile.mkdtemp(prefix="focusguard-backup-", dir=fg.HOME))
    print(f"Создаю резервную копию в {folder}")
    git("archive", "--format=zip", f"--output={folder / 'project.zip'}", old)
    shutil.copy2(fg.CONFIG, folder / "config.toml")
    with closing(database()) as source, closing(sqlite3.connect(folder / "focusguard.db")) as target:
        source.backup(target)
    (folder / "revision").write_text(old + "\n")
    print("✓ Сохранены версия, настройки и снимок SQLite.")


def rollback(old, new, restarted, previous):
    clean()
    if git("rev-parse", "HEAD") != new:
        raise ValueError("HEAD изменился. Проверь git status и резервную копию.")
    git("reset", "--keep", old)
    print(f"Восстановлен код {old[:8]}. Проверь focusguard doctor.")
    if restarted:
        if UNIT.is_symlink() or UNIT.read_bytes() != previous[UNIT]:
            raise ValueError("Файл службы изменился. Проверь его перед перезапуском.")
        systemctl("daemon-reload")
        idle()
        systemctl("restart", SERVICE)


def apply_candidate(old, new, active, files):
    """Run entirely from the new checkout, with the parent holding the live directory lock."""
    previous = {Path(path): bytes.fromhex(data) for path, data in files.items()}
    fg.config()
    fg.config(ROOT / "config.example.toml")
    for name in ("focusguard-gui", "focusguard-menu", "focusguard-uninstall"):
        subprocess.run(["bash", "-n", ROOT / "integrations" / name], check=True, timeout=5)
    prepared = install.plan(previous, PROJECT)
    if (prepared.service["ActiveState"] == "active") != active:
        raise ValueError("Состояние службы изменилось. Повтори обновление.")
    clean()
    if git("rev-parse", "HEAD") != old:
        raise ValueError("Версия изменилась. Повтори обновление.")
    idle()
    restarted = False
    with ExitStack() as undo:
        git("merge", "--ff-only", "--no-overwrite-ignore", new)
        undo.callback(lambda: install.recover(rollback, old, new, restarted, previous))
        install.install(undo, prepared, previous, PROJECT)
        if (service()["ActiveState"] == "active") != active:
            raise ValueError("Состояние службы изменилось. Повтори обновление.")
        if active:
            if UNIT.is_symlink() or UNIT.read_bytes() != prepared.files[UNIT]:
                raise ValueError("Файл службы изменился. Проверь его перед перезапуском.")
            idle()
            restarted = True
            systemctl("restart", SERVICE)
            install.ready(prepared.port)
        undo.pop_all()


def run_candidate():
    try:
        apply_candidate(**json.load(sys.stdin))
    except ERRORS as error:
        sys.exit(str(error))


def update():
    if not shutil.which("git") or not (ROOT / ".git").is_dir():
        raise ValueError("Нужны Git и клон проекта в ~/focusguard. Установка из ZIP не обновляется через Git.")
    if (BIN / "focusguard").resolve() != ROOT / "focusguard.py":
        raise ValueError("Сначала выполни python ~/focusguard/install.py.")
    clean()
    old = git("rev-parse", "HEAD")
    git("fetch", "--no-tags", "origin", "main")
    new = git("rev-parse", "FETCH_HEAD")
    if old == new:
        print("Установлена последняя версия main.")
        return
    if git("merge-base", old, new) != old:
        raise ValueError("Истории Git разошлись. Проверь git log, автоматическое слияние отменено.")
    previous = install.managed_files()
    fg.config()
    active = service()["ActiveState"] == "active"
    idle()
    print(f"Обновление main {old[:8]} → {new[:8]}. Закрой окно FocusGuard.")
    if active:
        print("После обновления служба будет перезапущена.")
    if input("Установить обновление? [y/N] ").strip().lower() not in ("y", "д", "да"):
        print("Обновление отменено.")
        return
    backup(old)
    with tempfile.TemporaryDirectory(prefix="focusguard-update-") as tmp:
        staging = Path(tmp) / "candidate"
        staging.mkdir()
        index = str(Path(tmp) / "index")
        git("read-tree", new, GIT_INDEX_FILE=index)
        git("checkout-index", "--all", f"--prefix={staging}/", GIT_INDEX_FILE=index)
        payload = dict(old=old, new=new, active=active,
                       files={str(path): data.hex() for path, data in previous.items()})
        print("Проверяю новый выпуск до замены файлов.", flush=True)
        result = subprocess.run([sys.executable, "-B", "-c", "import updater; updater.run_candidate()"],
                                cwd=staging, input=json.dumps(payload), text=True,
                                stderr=subprocess.PIPE)
        if result.returncode:
            message = result.stderr.strip().splitlines()
            for line in message[:-1]:
                if line.startswith("⚠"):
                    print(line, file=sys.stderr)
            reason = message[-1] if message else "проверь git status и резервную копию"
            raise ValueError(f"Обновление не завершено — {reason}")
    print(f"✓ Обновлено до {new[:8]}. Открой окно заново и проверь focusguard doctor.")
