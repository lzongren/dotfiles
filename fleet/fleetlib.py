from __future__ import annotations

import fcntl
import json
import os
import socket
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence

Row = Dict[str, Any]

MAX_LINE = 4000
COMPACT_OVER = 500
GONE_TTL = timedelta(hours=24)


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


def append(path: Path, row: Row) -> None:
    with Locked(path):
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, encode(row))
        finally:
            os.close(fd)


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
        cutoff = datetime.now(timezone.utc) - GONE_TTL
        keep = [r for r in fold(iter(rows)).values() if not _expired(r, cutoff)]
        tmp = path.with_name(path.name + ".tmp")
        with open(str(tmp), "wb") as fh:
            for row in keep:
                fh.write(encode(row))
        os.replace(str(tmp), str(path))
        return True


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


def alive(pid: int, start: str = "") -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except (OSError, OverflowError):
        return False
    seen = proc_start(pid) if start else ""
    return not seen or seen == start
