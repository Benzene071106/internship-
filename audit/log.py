import hashlib
import json
import os
import re
from datetime import datetime, timezone

GENESIS = "0" * 64
FIELDS = {"ts", "actor", "action", "target", "outcome", "prev_hash", "hash"}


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
        if (not isinstance(record, dict) or record.keys() != FIELDS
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


def scan(stream):
    head, count = GENESIS, 0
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


def verify(path, *, expect_head=None, expect_count=None):
    with open(path, "rb") as stream:
        head, count = scan(stream)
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


def append(path, *, max_bytes=None, **event):
    if (event.keys() != {"actor", "action", "target", "outcome"}
            or not all(isinstance(value, str) for value in event.values())):
        raise ValueError("Invalid audit fields")
    flags = os.O_APPEND | os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with open(path, "a+b", opener=lambda name, _: os.open(name, flags, 0o600)) as stream:
        lock_writer(stream)
        if os.name != "nt":
            os.fchmod(stream.fileno(), 0o600)
        size = stream.seek(0, os.SEEK_END)
        if max_bytes is not None and size >= max_bytes:
            raise AuditFull
        head = tail_hash(stream, size)
        record = dict(event, ts=datetime.now(timezone.utc).isoformat(), prev_hash=head)
        record["hash"] = record_hash(record)
        raw = canonical(record) + b"\n"
        if max_bytes is not None and size + len(raw) > max_bytes:
            raise AuditFull
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
        return record["hash"]
