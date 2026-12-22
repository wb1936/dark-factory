"""Versions stay text everywhere; `parse` gives the key that puts them in order."""
import re
from functools import lru_cache

_COMPONENT = r"(0|[1-9][0-9]{0,8})"
_VERSION = re.compile(rf"{_COMPONENT}\.{_COMPONENT}\.{_COMPONENT}")


def is_version(value):
    return type(value) is str and _VERSION.fullmatch(value) is not None


@lru_cache(maxsize=65536)
def parse(text):
    major, minor, patch = text.split(".")
    return int(major), int(minor), int(patch)
