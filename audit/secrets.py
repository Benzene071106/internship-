import os
from pathlib import Path


def secret_file(name, *, file_path=None):
    file_name = f"{name}_FILE"
    if file_path is None:
        file_path = os.environ.get(file_name)
    if file_path is not None and name in os.environ:
        raise ValueError(f"Set only one of {name} and {file_name}")
    return file_path


def read_secret(name, *, file_path=None):
    path = secret_file(name, file_path=file_path)
    if path is None:
        return os.environ.get(name)
    try:
        return Path(path).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, ValueError):
        raise ValueError(f"Cannot read secret from {name}_FILE") from None
