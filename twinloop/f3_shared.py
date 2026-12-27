"""F3 shared blame, a candidate next to v4: when v4 says UNSURE, name every team with a real part of the delay.

It only reads v4's output, so v4 and its J6 plan stay as they are. See docs/evidence/f3_shared_prereg.md.
"""
NAME_SHARE = 0.30  # chosen on the tuning cases of scripts/f3_shared_cases.py


def shares(parts: dict[str, float]) -> dict[str, float]:
    """Each part of the delay as a fraction. A part below zero (the team did not hurt) counts as nothing."""
    total = sum(max(0.0, value) for value in parts.values())
    return {name: max(0.0, value) / total for name, value in parts.items()} if total else {}


def named(victim: str, found: dict, least: float = NAME_SHARE) -> tuple[str, ...]:
    """`found`: v4's entry for the victim. One or more names, SELF for the victim; v4's own answer if it was sure."""
    if found["answer"] != "UNSURE":
        return (found["answer"],)
    split = shares({victim: found["own_s"], **found["rise_s"]})
    names = sorted((t for t in split if split[t] >= least), key=lambda t: -split[t])
    return tuple("SELF" if t == victim else t for t in names) or ("UNSURE",)
