import os
from pathlib import Path


def read_secret(name, *, file_path=None):
    file_name = f"{name}_FILE"
    if file_path is None:
        file_path = os.environ.get(file_name)
    if file_path is None:
        return os.environ.get(name)
    if name in os.environ:
        raise ValueError(f"Set only one of {name} and {file_name}")
    try:
        return Path(file_path).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, ValueError):
        raise ValueError(f"Cannot read secret from {file_name}") from None
