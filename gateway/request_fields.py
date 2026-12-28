"""Which request fields a tenant may send on to vLLM.

vLLM 0.11.1 has known flaws that one ordinary request can use: a regex that never finishes compiling, a token id past the
vocabulary, a temperature of NaN, an image that runs code. Fields that are not needed for plain text are refused here.
"""
import math

FIELDS = {"model", "prompt", "messages", "stream", "stream_options", "max_tokens", "max_completion_tokens", "min_tokens", "n", "best_of",
          "temperature", "top_p", "top_k", "min_p", "presence_penalty", "frequency_penalty", "repetition_penalty", "stop", "seed",
          "echo", "ignore_eos", "logprobs", "top_logprobs", "response_format", "user", "priority", "cache_salt"}
NUMBERS = {"max_tokens", "max_completion_tokens", "min_tokens", "n", "best_of", "temperature", "top_p", "top_k", "min_p",
           "presence_penalty", "frequency_penalty", "repetition_penalty", "seed", "priority"}
MAX_COMPLETIONS = 128  # vLLM before 0.19.0 has no limit for n and runs out of memory.


class Refused(ValueError):
    """The message is safe to show to the client."""


def parse_fields(data):
    """Return (extra_request_fields, vocab_size) of the Gateway configuration."""
    extra, vocabulary = data.get("extra_request_fields", []), data.get("vocab_size")
    if not isinstance(extra, list) or any(not isinstance(name, str) or not name for name in extra):
        raise ValueError("extra_request_fields must be a list of field names")
    if vocabulary is not None and (type(vocabulary) is not int or vocabulary < 1):
        raise ValueError("vocab_size must be a positive whole number")
    return frozenset(extra), vocabulary


def check(body, extra=frozenset(), vocabulary=None):
    unknown = sorted(body.keys() - FIELDS - extra)
    if unknown:
        raise Refused(f"This Gateway does not accept the field {unknown[0][:40]!r}")
    if any(type(value) is float and not math.isfinite(value) for value in body.values()):
        raise Refused("Numbers must be finite")
    if any(isinstance(body.get(name), str) for name in NUMBERS):  # vLLM reads the text "NaN" as a number.
        raise Refused("Numbers must not be written as text")
    for name in ("n", "best_of"):
        if type(body.get(name)) is int and body[name] > MAX_COMPLETIONS:
            raise Refused(f"{name} may be at most {MAX_COMPLETIONS}")
    for name in ("max_tokens", "max_completion_tokens", "min_tokens", "n", "best_of"):
        value = body.get(name)
        if type(value) is int and (value < 0 or (value == 0 and name not in ("max_completion_tokens", "min_tokens"))):
            raise Refused(f"{name} must be a positive whole number")
    shape = body.get("response_format")
    if shape is not None and "response_format" not in extra and (
            not isinstance(shape, dict) or shape.keys() != {"type"} or shape["type"] not in ("text", "json_object")):
        raise Refused("response_format may only be text or json_object")
    text_only(body.get("messages"))
    token_ids(body.get("prompt"), vocabulary)


def text_only(messages):
    for message in messages if isinstance(messages, list) else ():
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(not isinstance(part, dict) or part.get("type") != "text" or part.keys() != {"type", "text"}
                                             for part in content):
            raise Refused("Messages may contain text only")


def token_ids(prompt, vocabulary):
    for item in prompt if isinstance(prompt, list) else ():
        for number in item if isinstance(item, list) else (item,):
            if type(number) in (int, float) and not 0 <= number < (vocabulary or math.inf):
                raise Refused("The prompt has a token id outside the vocabulary")
