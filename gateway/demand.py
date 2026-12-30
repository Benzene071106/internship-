"""How much of the GPU one request asks for. It reads the body the way vLLM 0.11.1 does, so the limits count what will run."""
from hashlib import sha256
import json

MAX_COUNT = 2 ** 31 - 1
COMPLETIONS_DEFAULT = 16  # What vLLM uses when /v1/completions has no max_tokens. A chat may fill the whole context.


def count(body, name):
    """Return a whole number or None. vLLM would also convert "5", 5.0 and true, which the limits would then miss."""
    value = body.get(name)
    if value is not None and (type(value) is not int or not 0 <= value <= MAX_COUNT):
        raise ValueError(f"{name} must be a whole number")
    return value


def output_cap(body, chat):
    """The most tokens one sequence may generate, or None if the body sets no limit."""
    completion_cap, cap = count(body, "max_completion_tokens"), count(body, "max_tokens")
    if chat:
        return completion_cap or cap  # vLLM also skips a 0 here.
    return cap if "max_tokens" in body else COMPLETIONS_DEFAULT


def sequences(body):
    """Return (generations this request runs side by side, completions for each prompt)."""
    each = max(count(body, "n") or 1, 1)
    prompts = 0
    for name in ("prompt", "prompt_embeds"):
        value = body.get(name)
        if isinstance(value, list):
            prompts += sum(type(item) is not int for item in value)  # A list of numbers is one tokenized prompt.
    return max(each, count(body, "best_of") or 1) * max(prompts, 1), each


def isolate(body, tenant):
    """Give each tenant its own part of the prefix cache. In a shared one, a fast first token shows that someone sent the
    same prompt before. A client's own salt still separates its users, but cannot name another tenant's part."""
    salt = body.get("cache_salt")
    if salt is not None and (not isinstance(salt, str) or not salt):
        raise ValueError("cache_salt must be a nonempty string")
    body["cache_salt"] = sha256(json.dumps([tenant, salt]).encode()).hexdigest()


class Usage:
    """Token counts reported so far for each choice, for a request that ends before the final report."""

    def __init__(self, completions_per_prompt):
        self.each, self.choices = completions_per_prompt, {}

    def add(self, event):
        for choice in event["choices"]:
            if type(choice.get("index")) is int:
                self.choices[choice["index"]] = event["usage"]

    def total(self, name):
        first = {}
        for index, usage in self.choices.items():
            value = usage.get(name)
            if type(value) is int and value >= 0:
                # The choices of one prompt all report that prompt.
                first[index // self.each if name == "prompt_tokens" else index] = value
        return sum(first.values()) if first else None
