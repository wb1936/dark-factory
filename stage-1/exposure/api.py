"""The HTTP API: who may call what, in which order requests are checked, and the answers.

`Service.handle` runs one request from start to finish without yielding, so requests take
effect one at a time, in the order they are handled.
"""
import hashlib
import json
import os
import re
import sys
from urllib.parse import parse_qs, unquote

from . import journal as journals
from . import planner, validation
from .state import State, token_digest

DEFAULT_PAGE = 100
MAX_PAGE = 500
MAX_KEY_LENGTH = 200


class Refusal(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def not_found(what):
    return Refusal(404, "not_found", f"{what} does not exist")


def invalid(message):
    return Refusal(422, "validation_failed", message)


def to_json(value):
    return json.dumps(value, separators=(",", ":"))


def error_body(refusal):
    return to_json({"error": {"code": refusal.code, "message": refusal.message}})


# What the API shows ---------------------------------------------------------------------------

def advisory_view(advisory):
    return {"advisory_id": advisory.id, "package": advisory.package, "ranges": advisory.ranges,
            "severity": advisory.severity, "likelihood": advisory.likelihood,
            "published_day": advisory.published_day, "exploited_day": advisory.exploited_day}


def deployment_view(deployment):
    return {"deployment_id": deployment.id, "team_id": deployment.team_id,
            "criticality": deployment.criticality, "windows": deployment.windows,
            "packages": [{"package": name, "version": deployment.packages[name]}
                         for name in sorted(deployment.packages)],
            "last_scan_day": deployment.last_scan_day}


def exposure_view(deployment, exposure, day):
    advisory = exposure.advisory
    return {"deployment_id": deployment.id, "advisory_id": advisory.id,
            "package": advisory.package, "version": deployment.packages[advisory.package],
            "opened_day": exposure.opened_day, "fix_by": exposure.fix_by,
            "exploited": advisory.exploited_day is not None, "overdue": day > exposure.fix_by}


# Changes --------------------------------------------------------------------------------------
# Each takes the state, the id in the path and the checked body. It refuses, or returns the
# state change to make, the status, and a function that gives the answer once it is made.

def post_token(state, _, body):
    subject = body["subject"]
    if "team_id" in subject:
        if subject["team_id"] not in state.fleet.teams:
            raise not_found("the team")
        caller = f"team:{subject['team_id']}"
    else:
        caller = subject["role"]
    digest = token_digest(body["token"])
    if digest in state.tokens:
        raise Refusal(409, "token_taken", "a caller holds or has held this token")
    change = ["give_token", {"day": body["day"], "caller": caller, "digest": digest}]
    return change, 200, lambda: {"token": {**subject, "day": body["day"]}}


def post_release(state, _, body):
    if state.fleet.is_released(body["package"], body["version"]):
        raise Refusal(409, "already_released", "this version of the package is released")
    return ["release", body], 201, lambda: {"release": {
        "package": body["package"], "version": body["version"], "day": body["day"]}}


def post_advisory(state, _, body):
    advisory_id = body["advisory_id"]
    if advisory_id in state.fleet.advisories:
        raise Refusal(409, "already_exists", "the advisory is already published")
    return ["publish", body], 201, lambda: {
        "advisory": advisory_view(state.fleet.advisories[advisory_id])}


def post_exploited(state, advisory_id, body):
    advisory = state.fleet.advisories[advisory_id]
    if advisory.exploited_day is not None:
        raise Refusal(409, "already_exploited", "the advisory is already flagged")
    change = ["flag_exploited", {**body, "advisory_id": advisory_id}]
    return change, 200, lambda: {"advisory": advisory_view(advisory)}


def post_scan(state, deployment_id, body):
    for name, version in body["packages"].items():
        if not state.fleet.is_released(name, version):
            raise Refusal(409, "unknown_release", f"{name} {version} has not been released")
    change = ["scan", {**body, "deployment_id": deployment_id}]
    return change, 200, lambda: {
        "deployment": deployment_view(state.fleet.deployments[deployment_id])}


def post_change(state, deployment_id, body):
    change = ["change", {**body, "deployment_id": deployment_id}]
    return change, 200, lambda: {
        "deployment": deployment_view(state.fleet.deployments[deployment_id])}


def post_plan(state, _, body):
    if body["day"] in state.fleet.plans:
        raise Refusal(409, "already_planned", "this day already has a plan")
    upgrades = planner.plan(state.fleet, body["day"], body["slots"])
    return ["record_plan", {**body, "upgrades": upgrades}], 201, lambda: {
        "plan": state.fleet.plans[body["day"]]}


# Reads ----------------------------------------------------------------------------------------

def visible_to(caller):
    if caller == "ops":
        return lambda deployment: True
    return lambda deployment: caller == f"team:{deployment.team_id}"


def get_deployment(state, caller, deployment_id, query):
    return {"deployment": deployment_view(state.fleet.deployments[deployment_id])}


def get_advisory(state, caller, advisory_id, query):
    return {"advisory": advisory_view(state.fleet.advisories[advisory_id])}


def get_summary(state, caller, _, query):
    return state.fleet.summary()


def get_exposures(state, caller, _, query):
    fleet = state.fleet
    visible = visible_to(caller)
    if "deployment_id" in query:
        only = fleet.deployments.get(query["deployment_id"])
        if only is None or not visible(only):
            raise not_found("the deployment")
        visible = lambda deployment: deployment is only
    limit = DEFAULT_PAGE
    if "limit" in query:
        if not re.fullmatch("[1-9][0-9]{0,2}", query["limit"]) or int(query["limit"]) > MAX_PAGE:
            raise invalid(f"limit must be an integer from 1 to {MAX_PAGE}")
        limit = int(query["limit"])
    after = None
    if "after" in query:
        after = tuple(query["after"].split("/"))
        if len(after) != 2 or not all(map(validation.IDENTIFIER.fullmatch, after)):
            raise invalid("after must be <deployment_id>/<advisory_id>")
    page, has_more = fleet.exposures_page(visible, after, limit)
    return {"exposures": [exposure_view(deployment, exposure, fleet.day)
                          for deployment, exposure in page],
            "has_more": has_more}


# Routes ---------------------------------------------------------------------------------------

class Route:
    def __init__(self, method, path, callers, action, parse=None):
        self.method = method
        self.segments = path.strip("/").split("/")
        self.callers = callers
        self.action = action
        self.parse = parse  # for changes: the check of the body
        self.id_kind = next((s[1:-1] for s in self.segments if s.startswith("{")), None)

    def match(self, method, segments):
        """The id in the path ("" when the route has none), or None if this is another route."""
        if method != self.method or len(segments) != len(self.segments):
            return None
        found = ""
        for expected, actual in zip(self.segments, segments):
            if expected.startswith("{"):
                found = actual
            elif expected != actual:
                return None
        return found


ROUTES = [
    Route("POST", "/tokens", {"ops"}, post_token, validation.token),
    Route("POST", "/releases", {"feed"}, post_release, validation.release),
    Route("POST", "/advisories", {"feed"}, post_advisory, validation.advisory),
    Route("POST", "/advisories/{advisory_id}/exploited", {"feed"}, post_exploited,
          validation.exploited),
    Route("POST", "/deployments/{deployment_id}/scans", {"scanner"}, post_scan, validation.scan),
    Route("POST", "/deployments/{deployment_id}/changes", {"ops"}, post_change,
          validation.change),
    Route("POST", "/plans", {"ops"}, post_plan, validation.plan),
    Route("GET", "/advisories/{advisory_id}", {"ops"}, get_advisory),
    Route("GET", "/deployments/{deployment_id}", {"ops", "team"}, get_deployment),
    Route("GET", "/exposures", {"ops", "team"}, get_exposures),
    Route("GET", "/summary", {"ops"}, get_summary),
]


def fingerprint(raw):
    """Equal for two bodies that hold the same JSON, whatever their spacing or field order."""
    try:
        raw = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")).encode("ascii")
    except (ValueError, RecursionError):
        pass
    return hashlib.sha256(raw).hexdigest()


class Service:
    def __init__(self, journal):
        self._journal = journal
        self._state = State()
        for entry in journal.read():
            self._state.apply(entry)

    def handle(self, request):
        """The (status, JSON text or None) that answers a request."""
        try:
            return self._dispatch(request)
        except Refusal as refusal:
            return refusal.status, error_body(refusal)
        except validation.Invalid as problem:
            refusal = invalid(str(problem))
            return refusal.status, error_body(refusal)

    def _dispatch(self, request):
        path, _, query = request.target.partition("?")
        if request.method == "GET" and path == "/health":
            return 200, '{"status":"ok"}'
        if path.startswith("/_test/"):
            return self._dispatch_test(request.method, path, request.body)
        segments = [unquote(segment) for segment in path[1:].split("/")]
        for route in ROUTES:
            path_id = route.match(request.method, segments)
            if path_id is not None:
                break
        else:
            raise not_found("the endpoint")

        caller = self._authenticate(request.headers.get("authorization", ""))
        if caller.partition(":")[0] not in route.callers:
            raise Refusal(403, "forbidden", "this caller may not make this call")
        if route.parse:
            return self._change(route, caller, "/" + "/".join(segments), path_id, request)
        self._locate(route, caller, path_id)
        fields = {name: values[0] for name, values
                  in parse_qs(query, keep_blank_values=True).items()}
        return 200, to_json(route.action(self._state, caller, path_id, fields))

    def _authenticate(self, header):
        scheme, _, token = header.partition(" ")
        caller = None
        if scheme.lower() == "bearer":
            caller = self._state.caller(token_digest(token.strip()))
        if caller is None:
            raise Refusal(401, "unauthenticated", "a known bearer token is required")
        return caller

    def _locate(self, route, caller, path_id):
        """Refuse an id in the path that does not exist as far as the caller may know."""
        if route.id_kind == "advisory_id" and path_id not in self._state.fleet.advisories:
            raise not_found("the advisory")
        if route.id_kind == "deployment_id":
            deployment = self._state.fleet.deployments.get(path_id)
            if deployment is None or (caller.startswith("team:")
                                      and not visible_to(caller)(deployment)):
                raise not_found("the deployment")

    # Changes and their retries ----------------------------------------------------------------

    def _change(self, route, caller, path, path_id, request):
        """Check a change and carry it out, then make its key stand for the response.

        A refusal is a response like any other, so its key is remembered as well.
        """
        key = request.headers.get("idempotency-key", "")
        usable_key = 1 <= len(key) <= MAX_KEY_LENGTH
        known = self._state.replies.get((caller, key))
        request_print = fingerprint(request.body)
        change = view = None
        try:
            self._locate(route, caller, path_id)
            body = route.parse(validation.parse_json(request.body))
            if not usable_key:
                raise invalid(f"Idempotency-Key must be 1 to {MAX_KEY_LENGTH} characters")
            if known:
                if (known["path"], known["fingerprint"]) != (path, request_print):
                    raise Refusal(409, "idempotency_key_reuse",
                                  "the key was used for a different request")
                return known["status"], known["body"]
            if body["day"] < self._state.fleet.day:
                raise Refusal(409, "stale_time",
                              "day is lower than the highest day already accepted")
            change, status, view = route.action(self._state, path_id, body)
        except validation.Invalid as problem:
            refusal = invalid(str(problem))
        except Refusal as error:
            refusal = error

        if change:
            self._state.apply({"change": change, "reply": None})
            text = to_json(view())
        else:
            status, text = refusal.status, error_body(refusal)
            if known or not usable_key:
                return status, text
        reply = {"caller": caller, "key": key, "path": path, "fingerprint": request_print,
                 "status": status, "body": text}
        self._state.apply({"change": None, "reply": reply})
        self._save({"change": change, "reply": reply})
        return status, text

    def _save(self, entry):
        try:
            self._journal.append(entry)
        except OSError as error:
            # Memory is now ahead of the disk. Nobody has been told, so stop before anyone is.
            print(f"cannot write the journal: {error}", file=sys.stderr, flush=True)
            os._exit(1)

    # Test control -----------------------------------------------------------------------------

    def _dispatch_test(self, method, path, raw):
        if (method, path) == ("POST", "/_test/reset"):
            body = validation.reset(validation.parse_json(raw))
            tokens = {caller: token_digest(token) for caller, token in body["tokens"].items()}
            self._replace([{"change": ["reset", {**body, "tokens": tokens}], "reply": None}])
            return 204, None
        if (method, path) == ("GET", "/_test/export"):
            return 200, self._journal.export()
        if (method, path) == ("POST", "/_test/import"):
            entries = journals.exported_entries(validation.parse_json(raw))
            if entries is None:
                raise invalid("this is not a document the service exported")
            self._replace(entries)
            return 204, None
        raise not_found("the endpoint")

    def _replace(self, entries):
        """Start over from other entries: all of them, or no change at all."""
        state = State()
        for entry in entries:
            state.apply(entry)
        self._journal.replace(entries)
        self._state = state
