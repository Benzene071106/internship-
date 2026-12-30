"""Say on arrival that a request will miss its first-token target. See docs/f4_after_the_gpu_tests.md.

vLLM reads prompts in order of arrival, so a request waits for every prompt token that came earlier and has no first token
yet. This is the rule of forecast/burst.py (F4 v4), kept as a running sum. The Gateway image has no forecast code.
"""
import math
from typing import NamedTuple

TARGET_S = 3.0
SECONDS_PER_TOKEN = 5e-5  # best case for Qwen3-32B-FP8 on one B200


class LateWarning(NamedTuple):
    target_s: float = TARGET_S
    seconds_per_token: float = SECONDS_PER_TOKEN
    refuse: bool = False
    learn_tokens: bool = False  # F4 v5: correct the size of a prompt by what vLLM counted before


def parse_late_warning(data):
    """None when the setting is absent."""
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) - set(LateWarning._fields):
        raise ValueError("late_warning takes target_s, seconds_per_token, refuse and learn_tokens")
    setting = LateWarning(**data)
    if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in setting[:2]):
        raise ValueError("late_warning target_s and seconds_per_token must be positive numbers")
    if type(setting.refuse) is not bool or type(setting.learn_tokens) is not bool:
        raise ValueError("late_warning refuse and learn_tokens must be true or false")
    return setting


class Unread:
    """Prompt tokens at the servers without a first token. No awaits inside, so one event loop needs no lock."""

    def __init__(self, seconds_per_token):
        self.cost, self.tokens = seconds_per_token, 0

    def expect(self, prompt, servers=1):
        """Seconds until the first token if this request were sent now, at the servers' best speed."""
        return (self.tokens + prompt) * self.cost / servers

    def enter(self, prompt):
        """Count a request. Call the result at its first token or its end; a second call does nothing."""
        self.tokens += prompt
        inside = True

        def leave():
            nonlocal inside
            if inside:
                inside = False
                self.tokens -= prompt
        return leave


class PromptSize:
    """Learns real tokens per estimated token from finished requests, for each group and for all together.

    The estimate assumes four characters per token. English has about 4.6 and Hindi far fewer, and vLLM reports the real number.
    """
    KEEP = 0.98  # each request counts 2% less than the next one, so the last 50 or so decide

    def __init__(self):
        self.seen = {}  # group, or None for all -> (real tokens, estimated tokens)

    def correct(self, group, estimate):
        real, estimated = self.seen.get(group) or self.seen.get(None) or (1, 1)
        return max(1, round(estimate * real / estimated))

    def learn(self, group, estimate, real):
        for key in (group, None):
            before = self.seen.get(key, (0, 0))
            self.seen[key] = before[0] * self.KEEP + real, before[1] * self.KEEP + estimate
