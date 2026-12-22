"""Request bodies: from JSON text to checked values, or `Invalid`."""
import json
import re

from .refusals import Invalid
from .fleet import package_id
from .versions import ECOSYSTEMS, order_key

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,64}")

# Python refuses to print integers of more than 4,300 digits. Days stop short of that, so
# every day the service accepts, and every sum it makes with one, can be written back out.
MAX_DAY = 10 ** 4000

MAX_RANGES = 10
MAX_REQUIREMENTS = 10
MAX_SLOTS = 1000


def _reject_constant(name):
    raise ValueError(name)


def parse_json(raw):
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise Invalid("the body is not valid JSON") from None


def _object(value, what, required, optional=()):
    if type(value) is not dict:
        raise Invalid(f"{what} must be an object")
    for field in required:
        if field not in value:
            raise Invalid(f"{what} is missing {field}")
    if len(value) > len(required):
        for field in value:
            if field not in required and field not in optional:
                raise Invalid(f"{what} has a field that is not part of it")
    return value


def _list(value, what):
    if type(value) is not list:
        raise Invalid(f"{what} must be a list")
    return value


def _integer(value, what, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Invalid(f"{what} must be an integer from {low} to {high}")
    return value


def _day(value):
    if type(value) is not int or not 0 <= value < MAX_DAY:
        raise Invalid("day must be an integer 0 or more")
    return value


def _match(pattern, value, what):
    if type(value) is not str or not pattern.fullmatch(value):
        raise Invalid(f"{what} is not valid")
    return value


def _ecosystem(value):
    """The ecosystem an object names; without one, its package is a plain one."""
    ecosystem = value.get("ecosystem", "plain")
    if type(ecosystem) is not str or ecosystem not in ECOSYSTEMS:
        raise Invalid(f"ecosystem must be one of {', '.join(ECOSYSTEMS)}")
    return ecosystem


def _version(ecosystem, value, what):
    if type(value) is not str or order_key(ecosystem, value) is None:
        raise Invalid(f"{what} must be a version as {ecosystem} packages write them")
    return value


def _token(value, what):
    if type(value) is not str or not value:
        raise Invalid(f"{what} must be a non-empty string")
    return value


def _criticality(value):
    return _integer(value, "criticality", 1, 5)


def _windows(value):
    windows = [_integer(day, "a window", 0, 6) for day in _list(value, "windows")]
    if not windows or len(set(windows)) != len(windows):
        raise Invalid("windows must be a non-empty list of distinct days")
    return windows


def _add_once(seen, value, what):
    if value in seen:
        raise Invalid(f"{what} is repeated")
    seen.add(value)


def reset(body):
    _object(body, "the body",
            ("teams", "deployments", "feed_token", "scanner_token", "ops_token"))
    tokens = {}
    for role in ("feed", "scanner", "ops"):
        tokens[role] = _token(body[f"{role}_token"], f"{role}_token")
    team_ids, deployment_ids = set(), set()
    for team in _list(body["teams"], "teams"):
        _object(team, "a team", ("team_id", "token"))
        team_id = _match(IDENTIFIER, team["team_id"], "team_id")
        _add_once(team_ids, team_id, "team_id")
        tokens[f"team:{team_id}"] = _token(team["token"], "token")
    if len(set(tokens.values())) != len(tokens):
        raise Invalid("a token is repeated")
    deployments = []
    for item in _list(body["deployments"], "deployments"):
        _object(item, "a deployment", ("deployment_id", "team_id", "criticality", "windows"))
        deployment_id = _match(IDENTIFIER, item["deployment_id"], "deployment_id")
        _add_once(deployment_ids, deployment_id, "deployment_id")
        team_id = _match(IDENTIFIER, item["team_id"], "team_id")
        if team_id not in team_ids:
            raise Invalid("a deployment names a team that is not listed")
        deployments.append({"deployment_id": deployment_id, "team_id": team_id,
                            "criticality": _criticality(item["criticality"]),
                            "windows": _windows(item["windows"])})
    return {"teams": sorted(team_ids), "deployments": deployments, "tokens": tokens}


def token(body):
    if type(body) is dict and "role" in body:
        _object(body, "the body", ("role", "token", "day"))
        if body["role"] not in ("feed", "scanner"):
            raise Invalid("role must be feed or scanner")
        holder = {"role": body["role"]}
    else:
        _object(body, "the body", ("team_id", "token", "day"))
        holder = {"team_id": _match(IDENTIFIER, body["team_id"], "team_id")}
    return {"day": _day(body["day"]), "holder": holder, "token": _token(body["token"], "token")}


def named_release(body, optional=("ecosystem",)):
    """The shared fields of a release and a yank."""
    _object(body, "the body", ("package", "version", "day"), optional)
    ecosystem = _ecosystem(body)
    return {"day": _day(body["day"]), "ecosystem": ecosystem,
            "package": _match(NAME, body["package"], "package"),
            "version": _version(ecosystem, body["version"], "version")}


def _range(ecosystem, value):
    _object(value, "a range", ("introduced", "fixed"))
    introduced, fixed = value["introduced"], value["fixed"]
    if introduced is not None:
        _version(ecosystem, introduced, "introduced")
    if fixed is not None:
        _version(ecosystem, fixed, "fixed")
    if (introduced is not None and fixed is not None
            and order_key(ecosystem, introduced) >= order_key(ecosystem, fixed)):
        raise Invalid("introduced must be older than fixed")
    return {"introduced": introduced, "fixed": fixed}


def release(body):
    result = named_release(body, ("ecosystem", "requires"))
    if "requires" in body:
        items = _list(body["requires"], "requires")
        if len(items) > MAX_REQUIREMENTS:
            raise Invalid(f"requires may hold at most {MAX_REQUIREMENTS} requirements")
        seen = {result["package"]}
        result["requires"] = []
        for item in items:
            _object(item, "a requirement", ("package", "range"))
            name = _match(NAME, item["package"], "a required package")
            _add_once(seen, name, "a package")
            bounds = _range(result["ecosystem"], item["range"])
            result["requires"].append({"package": name, "range": bounds})
    return result


def advisory(body):
    _object(body, "the body",
            ("advisory_id", "package", "ranges", "severity", "likelihood", "day"), ("ecosystem",))
    ecosystem = _ecosystem(body)
    ranges = _list(body["ranges"], "ranges")
    if not 1 <= len(ranges) <= MAX_RANGES:
        raise Invalid(f"ranges must hold 1 to {MAX_RANGES} ranges")
    return {"day": _day(body["day"]),
            "advisory_id": _match(IDENTIFIER, body["advisory_id"], "advisory_id"),
            "ecosystem": ecosystem,
            "package": _match(NAME, body["package"], "package"),
            "ranges": [_range(ecosystem, item) for item in ranges],
            "severity": _integer(body["severity"], "severity", 0, 100),
            "likelihood": _integer(body["likelihood"], "likelihood", 0, 1000)}


def amendment(body, ecosystem):
    _object(body, "the body", ("day",), ("ranges", "severity"))
    changes = {"day": _day(body["day"])}
    if "ranges" in body:
        ranges = _list(body["ranges"], "ranges")
        if not 1 <= len(ranges) <= MAX_RANGES:
            raise Invalid(f"ranges must hold 1 to {MAX_RANGES} ranges")
        changes["ranges"] = [_range(ecosystem, item) for item in ranges]
    if "severity" in body:
        changes["severity"] = _integer(body["severity"], "severity", 0, 100)
    if len(changes) == 1:
        raise Invalid("an amendment needs ranges or severity")
    return changes


def withdrawal(body):
    _object(body, "the body", ("day",))
    return {"day": _day(body["day"])}


def exploited(body):
    _object(body, "the body", ("day",), ("since",))
    day = _day(body["day"])
    if "since" in body and _day(body["since"]) > day:
        raise Invalid("since cannot be later than day")
    return body


def scan(body):
    _object(body, "the body", ("day", "packages"))
    packages = {}
    for item in _list(body["packages"], "packages"):
        _object(item, "a package", ("package", "version"), ("ecosystem",))
        ecosystem = _ecosystem(item)
        package = package_id(ecosystem, _match(NAME, item["package"], "package"))
        if package in packages:
            raise Invalid("a package is listed twice")
        packages[package] = _version(ecosystem, item["version"], "version")
    return {"day": _day(body["day"]), "packages": packages}


def change(body):
    _object(body, "the body", ("day",), ("criticality", "windows"))
    changes = {"day": _day(body["day"])}
    if "criticality" in body:
        changes["criticality"] = _criticality(body["criticality"])
    if "windows" in body:
        changes["windows"] = _windows(body["windows"])
    if len(changes) == 1:
        raise Invalid("a change needs criticality or windows")
    return changes


def plan(body):
    _object(body, "the body", ("day", "slots"))
    return {"day": _day(body["day"]), "slots": _integer(body["slots"], "slots", 0, MAX_SLOTS)}


def acceptance(body):
    _object(body, "the body", ("deployment_id", "advisory_id", "day", "until"))
    day, until = _day(body["day"]), _day(body["until"])
    if until < day:
        raise Invalid("until must be day or later")
    return {"deployment_id": _match(IDENTIFIER, body["deployment_id"], "deployment_id"),
            "advisory_id": _match(IDENTIFIER, body["advisory_id"], "advisory_id"),
            "day": day, "until": until}


def freeze(body):
    _object(body, "the body", ("deployment_id", "from", "until", "day"))
    day, first, last = _day(body["day"]), _day(body["from"]), _day(body["until"])
    if not day <= first <= last:
        raise Invalid("from must be day or later, and until must be from or later")
    return {"day": day, "from": first, "until": last,
            "deployment_id": _match(IDENTIFIER, body["deployment_id"], "deployment_id")}


def exported(body, formats):
    """The outside of an exported document. What is inside is checked as it is replayed."""
    _object(body, "the document", ("format", "seal", "entries"))
    if (type(body["format"]) is not str or body["format"] not in formats
            or type(body["seal"]) is not str):
        raise Invalid("this is not a document the service exported")
    _list(body["entries"], "entries")
    return body
