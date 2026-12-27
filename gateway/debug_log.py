"""An opt-in log of the shape of requests, to find out what a client sends. It never holds text and deletes itself."""
from datetime import datetime
import hmac
import json
import logging
import math
import os
from pathlib import Path
from secrets import token_bytes
from time import time

from gateway.auth import timestamp

MAX_SECONDS, MAX_BYTES, MAX_ITEMS = 86400, 16 * 1024 * 1024, 50
# Names and values that vLLM defines. Anything else could be a person's text, and so could a number in a prompt.
NUMBERS = {"max_tokens", "max_completion_tokens", "min_tokens", "n", "best_of", "temperature", "top_p", "top_k", "min_p", "logprobs",
           "top_logprobs", "frequency_penalty", "presence_penalty", "repetition_penalty", "priority"}
NAMES = NUMBERS | {"model", "prompt", "messages", "role", "content", "type", "text", "tools", "tool_choice", "tool_calls", "function",
                   "name", "description", "parameters", "arguments", "documents", "response_format", "json_schema", "stop",
                   "stop_token_ids", "seed", "user", "stream_options", "include_usage", "suffix", "echo", "cache_salt",
                   "ignore_eos", "skip_special_tokens", "stream", "tool_call_id", "image_url", "url", "chat_template",
                   "chat_template_kwargs", "logit_bias", "extra_body"}
ROLES = {"system", "developer", "user", "assistant", "tool"}


def outline(value, key, name=None, depth=0):
    """Replace text by its length and a keyed hash, which shows only that two texts are the same."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value if name in NUMBERS and math.isfinite(value) else "number"
    if isinstance(value, str):
        if name == "role" and value in ROLES:
            return value
        return {"chars": len(value), "same": hmac.digest(key, value.encode("utf-8", "surrogatepass"), "sha256").hex()[:12]}
    if depth > 8:
        return "deeper"
    if isinstance(value, list):
        if value and all(isinstance(item, (int, float)) for item in value):
            return {"numbers": len(value)}
        return [outline(item, key, name, depth + 1) for item in value[:MAX_ITEMS]] + ["more"] * (len(value) > MAX_ITEMS)
    known = {item: outline(value[item], key, item, depth + 1) for item in value if item in NAMES}
    return {**known, "other_fields": len(value) - len(known)} if len(value) > len(known) else known


class DebugLog:
    def __init__(self, data):
        if not isinstance(data, dict) or data.keys() != {"path", "tenants", "until"}:
            raise ValueError("debug_log needs path, tenants and until")
        tenants, until = data["tenants"], timestamp(data["until"])
        if not isinstance(data["path"], str) or not data["path"]:
            raise ValueError("debug_log.path must be a file name")
        if not isinstance(tenants, list) or not tenants or not all(isinstance(name, str) and name for name in tenants):
            raise ValueError("debug_log.tenants must list tenants")
        if until is None or until > time() + MAX_SECONDS:
            raise ValueError("debug_log.until must be a time within the next 24 hours")
        self.path, self.tenants, self.until, self.key = Path(data["path"]), frozenset(tenants), until, token_bytes(32)

    def write(self, trace, group, body):
        if group not in self.tenants or time() >= self.until:
            return
        row = {"ts": datetime.now().astimezone().isoformat(), "trace_id": trace, "group": group, "request": outline(body, self.key)}
        try:
            with open(self.path, "a", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
                if stream.tell() < MAX_BYTES:
                    stream.write(json.dumps(row) + "\n")
        except OSError as error:
            logging.getLogger(__name__).error("Debug log write failed: %s", type(error).__name__)

    def delete(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError as error:
            logging.getLogger(__name__).error("Debug log could not be deleted: %s", type(error).__name__)
