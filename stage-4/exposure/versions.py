"""How each ecosystem writes and orders its versions.

`order_key(ecosystem, text)` turns a version into a tuple. Tuples of one ecosystem compare as the
versions do, and are equal exactly when two texts are the same version. Records keep the text;
every rule compares the tuples.
"""
import re
from functools import lru_cache

MAX_LENGTH = 64

_NUMBER = r"(?:0|[1-9][0-9]{0,8})"
_CORE = rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})"
_IDENTIFIERS = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"

_PLAIN = re.compile(_CORE)
_WREN = re.compile(rf"{_CORE}(?:-({_IDENTIFIERS}))?(?:\+{_IDENTIFIERS})?")
_HERON = re.compile(rf"(?:({_NUMBER})!)?({_NUMBER}(?:\.{_NUMBER}){{0,4}})"
                    rf"(?:(a|b|rc|\.post|\.dev)({_NUMBER}))?")
_CRANE = re.compile(rf"(?:({_NUMBER}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")

_IS_NUMBER = re.compile(_NUMBER)
_TOO_MANY_DIGITS = re.compile(r"[0-9]{10}")
_RUNS = re.compile(r"([^0-9]*)([0-9]*)")

_SUFFIXES = {".dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, ".post": 5}

# The order of the characters in a crane version. The end of a run comes between `~` and `A`.
_END = 1
_CHARACTERS = {"~": 0, ".": 1000, "+": 1001,
               **{letter: ord(letter) for letter in
                  "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"}}


def _plain(text):
    found = _PLAIN.fullmatch(text)
    return found and tuple(map(int, found.groups()))


def _wren(text):
    found = _WREN.fullmatch(text)
    if not found:
        return None
    *core, pre_release = found.groups()
    core = tuple(map(int, core))
    if pre_release is None:
        return *core, 1
    identifiers = []
    for identifier in pre_release.split("."):
        if not identifier.isdigit():
            identifiers.append((0, identifier))
        elif _IS_NUMBER.fullmatch(identifier):
            identifiers.append((1, int(identifier)))  # newer than any alphanumeric one
        else:
            return None
    return *core, 0, tuple(identifiers)


def _heron(text):
    found = _HERON.fullmatch(text)
    if not found:
        return None
    epoch, release, suffix, number = found.groups()
    release = [int(part) for part in release.split(".")]
    release += [0] * (5 - len(release))
    return int(epoch or 0), *release, _SUFFIXES[suffix], int(number or 0)


def _crane_part(part):
    """The runs of one part, flattened: characters, `_END`, number, characters, `_END`, ..."""
    key = []
    for characters, digits in _RUNS.findall(part)[:-1]:  # the last match is always empty
        key += map(_CHARACTERS.__getitem__, characters)
        key += _END, int(digits or 0)
    key.append(_END)  # against a longer part, the shorter one has only an empty run left
    return tuple(key)


def _crane(text):
    found = _CRANE.fullmatch(text)
    if not found or _TOO_MANY_DIGITS.search(text):
        return None
    epoch, upstream, revision = found.groups()
    return int(epoch or 0), _crane_part(upstream), _crane_part(revision or "0")


ECOSYSTEMS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


@lru_cache(maxsize=65536)
def order_key(ecosystem, text):
    """The place of a version in its ecosystem's order, or None if it is not a version there."""
    return ECOSYSTEMS[ecosystem](text) if len(text) <= MAX_LENGTH else None
