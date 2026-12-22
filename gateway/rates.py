"""Tokens and requests per minute for each tenant."""
from math import ceil

LIMITS = ("tokens_per_minute", "requests_per_minute")


def parse_limits(policy, name):
    limits = policy.get(name, {})
    if not isinstance(limits, dict) or any(not isinstance(tenant, str) or type(limit) is not int or limit < 1
                                           for tenant, limit in limits.items()):
        raise ValueError(f"{name} must map tenant names to positive integers")
    return limits


def parse_rates(policy):
    """Return the two per-minute limit maps of a policy file."""
    return tuple(parse_limits(policy, name) for name in LIMITS)


class Bucket:
    """Holds up to one minute's allowance and refills steadily. It may go below zero, because a request's real size is
    known only when it ends; the tenant then waits until the debt is refilled."""

    def __init__(self, limit, now):
        self.limit, self.level, self.at = limit, float(limit), now

    def wait(self, now):
        """Whole seconds until something may start, or 0."""
        self.level = min(self.limit, self.level + (now - self.at) * self.limit / 60)
        self.at = now
        return 0 if self.level > 0 else max(1, ceil(-self.level * 60 / self.limit))


class Rates:
    def __init__(self, tokens, requests, now):
        self.tokens = {tenant: Bucket(limit, now) for tenant, limit in tokens.items()}
        self.requests = {tenant: Bucket(limit, now) for tenant, limit in requests.items()}

    def limits_tokens(self, tenant):
        return tenant in self.tokens

    def admit(self, tenant, output_cap, now):
        """Return seconds to wait, or 0 after charging one request and the most tokens it may generate."""
        tokens, requests = self.tokens.get(tenant), self.requests.get(tenant)
        wait = max((bucket.wait(now) for bucket in (tokens, requests) if bucket), default=0)
        if not wait:
            if tokens:
                tokens.level -= output_cap
            if requests:
                requests.level -= 1
        return wait

    def settle(self, tenant, output_cap, used):
        """Replace the charge made at admission with what the request really used."""
        if tenant in self.tokens:
            self.tokens[tenant].level += output_cap - used
