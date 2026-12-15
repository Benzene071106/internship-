"""Check the inline numeric evidence links in docs/RESULTS.md against Git HEAD."""

from decimal import Decimal
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = ROOT / "docs/RESULTS.md"
LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
NUMBER = re.compile(r"(?<![\w.])-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?%?(?!\w|\.[0-9])")


def value(token):
    return Decimal(token.rstrip("%").replace(",", "")), token.endswith("%")


@lru_cache(maxsize=None)
def evidence(relative_path, fragment):
    result = subprocess.run(["git", "show", f"HEAD:{relative_path}"], cwd=ROOT,
                            capture_output=True, check=False)
    if result.returncode:
        raise ValueError(f"{relative_path} is missing from Git HEAD")
    content = result.stdout.decode("utf-8")
    if not fragment:
        return {value(match.group()) for match in NUMBER.finditer(content)}

    data = json.loads(content, parse_float=Decimal)
    if fragment in {"panel-count", "row-count"}:
        count = sum((item["type"] == "row") == (fragment == "row-count") for item in data["panels"])
        return {(Decimal(count), False)}
    if fragment == "inner_median_ape_percent":
        return {(round(data["inner_median_ape"] * 100, 1), True)}
    raise ValueError(f"unsupported evidence fragment #{fragment}")


def check(document, content):
    errors, count = [], 0
    for lineno, line in enumerate(content.splitlines(), 1):
        if NUMBER.search(LINK.sub("", line)):
            errors.append(f"{lineno}: number outside an inline evidence link")
        for label, link in LINK.findall(line):
            numbers = NUMBER.findall(label)
            if not numbers:
                continue
            count += len(numbers)
            try:
                url = urlsplit(link)
                if url.scheme or url.netloc or url.query or not url.path:
                    raise ValueError(f"expected a relative file citation, got {link}")
                path = (document.parent / unquote(url.path)).resolve().relative_to(ROOT).as_posix()
                available = evidence(path, url.fragment)
                for number in numbers:
                    if value(number) not in available:
                        errors.append(f"{lineno}: {number} missing from {link}")
            except (ValueError, KeyError, TypeError) as exc:
                errors.append(f"{lineno}: {exc}")
    if not count:
        errors.append("no cited figures found")
    return count, errors


def main():
    count, errors = check(DOCUMENT, DOCUMENT.read_text(encoding="utf-8"))
    if errors:
        print("\n".join(f"docs/RESULTS.md:{error}" for error in errors), file=sys.stderr)
        return 1
    print(f"Verified {count} cited numbers in docs/RESULTS.md against Git HEAD.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
