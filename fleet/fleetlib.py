from __future__ import annotations

import fcntl
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence

Row = Dict[str, Any]

MAX_LINE = 4000
COMPACT_OVER = 500
GONE_TTL = timedelta(hours=24)
PLUGIN_DIRS = "CLAUDE_CODE_PLUGIN_DIRS"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fleet_dir() -> Path:
    return Path(os.environ.get("FLEET_DIR") or Path.home() / "fleet")


def host() -> str:
    name = os.environ.get("FLEET_HOST", "")
    if not name:
        try:
            lines = (Path.home() / ".config/fleet/host").read_text().splitlines()
            name = lines[0].strip() if lines else ""
        except OSError:
            pass
    return name or socket.gethostname().split(".")[0]


def outbox_path() -> Path:
    return fleet_dir() / "outbox" / (host() + ".jsonl")


def inbox_path() -> Path:
    return fleet_dir() / "inbox" / (host() + ".jsonl")


def projects_path() -> Path:
    return fleet_dir() / "projects" / (host() + ".jsonl")


def asks_path() -> Path:
    return fleet_dir() / "asks" / (host() + ".jsonl")


def dispatch_path() -> Path:
    return fleet_dir() / "dispatch" / (host() + ".jsonl")


def state_dir() -> Path:
    """Host-local state that is not synced, so another host cannot reset it."""
    return Path(os.environ.get("FLEET_STATE_DIR") or Path.home() / ".local/state/fleet")


def write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(str(tmp), str(path))


def encode(row: Row) -> bytes:
    row = dict(row)
    while True:
        line = (json.dumps(row, ensure_ascii=False) + "\n").encode()
        if len(line) < MAX_LINE:
            return line
        texts = [k for k, v in row.items() if isinstance(v, str) and v and k != "id"]
        if not texts:
            return line
        key = max(texts, key=lambda k: len(row[k]))
        row[key] = row[key][: len(row[key]) // 2]


class Locked:
    def __init__(self, path: Path) -> None:
        self.path = Path(str(path) + ".lock")

    def __enter__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(self.fd, fcntl.LOCK_EX)

    def __exit__(self, *exc: object) -> None:
        os.close(self.fd)


def _write(path: Path, row: Row) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, encode(row))
    finally:
        os.close(fd)


def append(path: Path, row: Row) -> None:
    with Locked(path):
        _write(path, row)


def update(path: Path, key: str, change: Callable[[Optional[Row]], Row]) -> Row:
    # flock is per open file: calling append() here would block on our own lock.
    with Locked(path):
        row = change(fold(read(path)).get(key))
        _write(path, row)
    return row


def read(path: Path) -> Iterator[Row]:
    try:
        with open(str(path), encoding="utf-8") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and isinstance(obj.get("id"), str):
                    yield obj
    except OSError:
        return


def fold(rows: Iterator[Row]) -> Dict[str, Row]:
    out: Dict[str, Row] = {}
    for row in rows:
        out.pop(row["id"], None)
        out[row["id"]] = row
    return out


def fold_dir(name: str, first: Optional[str] = None, keep: Sequence[str] = ()) -> Dict[str, Row]:
    # A later file's row wins per id; `keep` keys it leaves empty keep the earlier value.
    files = sorted((fleet_dir() / name).glob("*.jsonl"), key=lambda p: (p.name != first, p.name))
    out: Dict[str, Row] = {}
    for path in files:
        for key, row in fold(read(path)).items():
            earlier = out.pop(key, {})
            kept = {k: earlier[k] for k in keep if earlier.get(k) and not row.get(k)}
            out[key] = dict(row, **kept)
    return out


def _expired(row: Row, cutoff: datetime) -> bool:
    if row.get("state") != "gone":
        return False
    try:
        at = datetime.strptime(str(row.get("at")), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return True
    return at.replace(tzinfo=timezone.utc) < cutoff


def compact(path: Path, over: int = COMPACT_OVER) -> bool:
    with Locked(path):
        rows = list(read(path))
        if len(rows) <= over:
            return False
        # Folding drops history that metrics need, so keep the full file first.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        archive = path.parent.parent / "archive" / path.parent.name
        archive.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(path), str(archive / "{}.{}".format(path.name, stamp)))
        cutoff = datetime.now(timezone.utc) - GONE_TTL
        keep = [r for r in fold(iter(rows)).values() if not _expired(r, cutoff)]
        tmp = path.with_name(path.name + ".tmp")
        with open(str(tmp), "wb") as fh:
            for row in keep:
                fh.write(encode(row))
        os.replace(str(tmp), str(path))
        return True


def crew_name(row: Row) -> str:
    """The tmux session name in a row's link, or ""."""
    link = str(row.get("link") or "")
    for prefix in ("tmux:", "devbox "):
        if link.startswith(prefix):
            return link[len(prefix) :].split(":", 1)[0]
    return ""


def crew(project: Row, rows: Iterable[Row]) -> List[str]:
    """Names of the sessions on a project: its rows not gone, then its busy steps."""
    names: Dict[str, str] = {}
    for row in rows:
        if row.get("project") == project.get("id") and row.get("state") != "gone":
            names[str(row["id"])] = crew_name(row) or str(row["id"])[:8]
    for step in project.get("steps") or []:
        if step.get("state") == "busy" and (step.get("session") or step.get("name")):
            sid = str(step.get("session") or step.get("name"))
            names[sid] = str(step.get("name") or "") or names.get(sid) or sid[:8]
    return sorted(names.values())


def crew_line(
    project: Row, rows: Iterable[Row], mark: Optional[Callable[[str], str]] = None
) -> str:
    lead = str(project.get("owner") or "lead").split(":", 1)[-1]
    names = crew(project, rows)
    if mark is not None:
        lead, names = mark(lead), [mark(n) for n in names]
    listed = " ({})".format(", ".join(names)) if names else ""
    return "Lead: {} · Crew: {}{}".format(lead, len(names), listed)


def run(argv: List[str], timeout: float = 5) -> str:
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def proc_start(pid: int) -> str:
    return run(["ps", "-o", "lstart=", "-p", str(pid)])


def proc_starts() -> Dict[str, str]:
    out = run(["ps", "-A", "-o", "pid=", "-o", "lstart="])
    pairs = (line.lstrip().partition(" ") for line in out.splitlines())
    return {pid: start.strip() for pid, _, start in pairs}


def alive(pid: int, start: str, starts: Dict[str, str]) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except (OSError, OverflowError):
        return False
    # Linux kill() also takes the id of a thread; ps -A lists processes only.
    if starts and str(pid) not in starts:
        return False
    seen = starts.get(str(pid), "") if start else ""
    return not seen or seen == start


def register_plugin(
    settings: Path, plugin: str, dry: bool = False, drop: Optional[str] = None
) -> int:
    # Resolve first: a settings.json symlinked into a dotfiles repo must stay a symlink.
    target = Path(os.path.realpath(str(settings)))
    try:
        raw: Optional[bytes] = target.read_bytes()
    except FileNotFoundError:
        raw = None
    try:
        data = json.loads(raw.decode("utf-8")) if raw is not None else {}
    except ValueError as exc:
        print(
            "Claude Code: {} is not valid JSON ({}), left as is".format(settings, exc),
            file=sys.stderr,
        )
        return 1
    env = data.get("env", {}) if isinstance(data, dict) else None
    if not isinstance(env, dict) or not isinstance(env.get(PLUGIN_DIRS, ""), str):
        print(
            "Claude Code: {} has no string env.{}, left as is".format(settings, PLUGIN_DIRS),
            file=sys.stderr,
        )
        return 1
    parts = [d for d in env.get(PLUGIN_DIRS, "").split(":") if d]
    if plugin in parts and drop not in parts:
        print("Claude Code: {} already in env.{}".format(plugin, PLUGIN_DIRS))
        return 0
    kept = [d for d in parts if d not in (plugin, drop)]
    data["env"] = dict(env, **{PLUGIN_DIRS: ":".join(kept + [plugin])})
    if dry:
        print("+ set env.{}={} in {}".format(PLUGIN_DIRS, data["env"][PLUGIN_DIRS], settings))
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        try:
            fd = os.open(str(target) + ".before-fleet", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, str(target))
    print("Claude Code: added {} to env.{} in {}".format(plugin, PLUGIN_DIRS, settings))
    return 0
