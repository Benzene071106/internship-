import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
from datetime import datetime, timezone

GENESIS = "0" * 64
FIELDS = {"ts", "actor", "action", "target", "outcome", "prev_hash", "hash"}
DETAILS = {"key_id", "source", "route", "request_id"}  # Optional. Records written before 2026-12-24 have none.


class BrokenChain(ValueError):
    def __init__(self, line, reason):
        location = "last record" if line is None else f"line {line}"
        super().__init__(f"{location}: {reason}")


class AuditFull(ValueError):
    pass


def canonical(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def record_hash(record):
    return hashlib.sha256(record["prev_hash"].encode("ascii") + canonical(record)).hexdigest()


def check_record(raw, line):
    if not raw.endswith(b"\n"):
        raise BrokenChain(line, "truncated mid-record")
    try:
        record = json.loads(raw)
        if (not isinstance(record, dict) or not FIELDS <= record.keys() <= FIELDS | DETAILS
                or not all(isinstance(value, str) for value in record.values())
                or canonical(record) + b"\n" != raw
                or not re.fullmatch(r"[0-9a-f]{64}", record["prev_hash"])):
            raise ValueError
        digest = record.pop("hash")
        if record_hash(record) != digest:
            raise ValueError
    except (ValueError, RecursionError):
        raise BrokenChain(line, "edited or invalid record") from None
    return record["prev_hash"], digest


def scan(stream, prev_head=GENESIS):
    head, count = prev_head, 0
    for count, raw in enumerate(stream, 1):
        prev_hash, digest = check_record(raw, count)
        if prev_hash != head:
            raise BrokenChain(count, "record deleted or reordered")
        head = digest
    return head, count


def tail_hash(stream, size):
    if size == 0:
        return GENESIS
    offset = size - 1
    stream.seek(offset)
    if stream.read(1) != b"\n":
        raise BrokenChain(None, "truncated mid-record")
    chunks = [b"\n"]
    while offset:
        start = max(0, offset - 4096)
        stream.seek(start)
        chunk = stream.read(offset - start)
        boundary = chunk.rfind(b"\n")
        chunks.append(chunk[boundary + 1:])
        if boundary >= 0:
            break
        offset = start
    return check_record(b"".join(reversed(chunks)), None)[1]


def verify(path, *, prev_head=GENESIS, expect_head=None, expect_count=None):
    with open(path, "rb") as stream:
        head, count = scan(stream, prev_head)
    if expect_count is not None and count != expect_count:
        raise BrokenChain(min(count, expect_count) + 1, "record count differs from checkpoint")
    if expect_head is not None and head != expect_head:
        raise BrokenChain(count + 1, "head differs from checkpoint")
    return head, count


def lock_writer(stream):
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
    else:
        from fcntl import LOCK_EX, flock

        flock(stream.fileno(), LOCK_EX)


def open_audit(path):
    flags = os.O_APPEND | os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    return open(path, "a+b", opener=lambda name, _: os.open(name, flags, 0o600))


def write_record(stream, raw):
    stream.write(raw)
    stream.flush()
    os.fsync(stream.fileno())


def rotate(path, raw, keep):
    # Stage the next record before moving the active file. A write failure leaves it in place.
    fd, staged = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".new")
    try:
        with os.fdopen(fd, "wb") as stream:
            write_record(stream, raw)
        prefix = f"{path.name}."
        for older in path.parent.iterdir():
            if older.name.startswith(prefix):
                index = older.name[len(prefix):]
                if index.isascii() and index.isdecimal() and int(index) > keep:
                    older.unlink()
        for index in range(keep, 1, -1):
            older = path.with_name(f"{path.name}.{index - 1}")
            if older.exists():
                older.replace(path.with_name(f"{path.name}.{index}"))
        newest = path.with_name(path.name + ".1")
        path.replace(newest)
        try:
            os.replace(staged, path)
        except OSError:
            newest.replace(path)
            raise
    finally:
        Path(staged).unlink(missing_ok=True)


def append(path, *, max_bytes=None, keep=5, on_rotation=None, **event):
    needed = {"actor", "action", "target", "outcome"}
    if (not needed <= event.keys() <= needed | DETAILS
            or not all(isinstance(value, str) for value in event.values()) or keep < 1):
        raise ValueError("Invalid audit fields or retention")
    path = Path(path)
    # Lock a separate inode so every writer holds the same lock through renames.
    with open_audit(path.with_name(path.name + ".lock")) as lock:
        lock_writer(lock)
        with open_audit(path) as stream:
            if os.name != "nt":
                os.fchmod(stream.fileno(), 0o600)
            size = stream.seek(0, os.SEEK_END)
            if size:
                head = tail_hash(stream, size)
            else:
                previous = path.with_name(path.name + ".1")
                if previous.exists():
                    with previous.open("rb") as prior:
                        head = tail_hash(prior, prior.seek(0, os.SEEK_END))
                else:
                    head = GENESIS
            record = dict(event, ts=datetime.now(timezone.utc).isoformat(), prev_hash=head)
            record["hash"] = record_hash(record)
            raw = canonical(record) + b"\n"
            reload_event = event["action"] == "key_reload"
            if max_bytes is not None and len(raw) > max_bytes and not reload_event:
                raise AuditFull
            if not size or max_bytes is None or size + len(raw) <= max_bytes:
                write_record(stream, raw)
                return record["hash"]

        try:
            rotate(path, raw, keep)
        except OSError:
            if on_rotation is not None:
                on_rotation(False)
            if not reload_event:
                raise AuditFull from None
            with open_audit(path) as stream:
                write_record(stream, raw)
        else:
            if on_rotation is not None:
                on_rotation(True)
        return record["hash"]
