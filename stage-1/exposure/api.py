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

from . import planner, transfer, validation
from .journal import FORMAT
from .refusals import Invalid, NotFound, Refusal
from .state import State, token_digest
from .views import advisory_view, deployment_view, exposure_view, to_json

DEFAULT_PAGE = 100
MAX_PAGE = 500
MAX_KEY_LENGTH = 200


def error_body(refusal):
    return to_json({"error": {"code": refusal.code, "message": refusal.message}})


# Changes --------------------------------------------------------------------------------------
# Each takes the state, the id in the path and the checked body. It refuses, or returns the
# name and arguments of the change to make.

def post_token(state, _, body):
    holder = body["holder"]
    if "team_id" in holder and holder["team_id"] not in state.fleet.teams:
        raise NotFound("the team")
    digest = token_digest(body["token"])
    if digest in state.tokens:
        raise Refusal(409, "token_taken", "a caller holds or has held this token")
    return "give_token", {"day": body["day"], "holder": holder, "digest": digest}


def post_release(state, _, body):
    if state.fleet.is_released(body["package"], body["version"]):
        raise Refusal(409, "already_released", "this version of the package is released")
    return "release", body


def post_advisory(state, _, body):
    if body["advisory_id"] in state.fleet.advisories:
        raise Refusal(409, "already_exists", "the advisory is already published")
    return "publish", body


def post_exploited(state, advisory_id, body):
    if state.fleet.advisories[advisory_id].exploited_day is not None:
        raise Refusal(409, "already_exploited", "the advisory is already flagged")
    return "flag_exploited", {**body, "advisory_id": advisory_id}


def post_scan(state, deployment_id, body):
    packages = body["packages"]
    for name, version in packages.items():
        if not state.fleet.is_released(name, version):
            raise Refusal(409, "unknown_release", f"{name} {version} has not been released")
    # Most of a scan repeats the one before it: journal only the difference.
    running = state.fleet.deployments[deployment_id].packages
    return "scan", {
        "day": body["day"], "deployment_id": deployment_id,
        "changed": {name: version for name, version in packages.items()
                    if running.get(name) != version},
        "gone": [name for name in running if name not in packages]}


def post_change(state, deployment_id, body):
    return "change", {**body, "deployment_id": deployment_id}


def post_plan(state, _, body):
    if body["day"] in state.fleet.plans:
        raise Refusal(409, "already_planned", "this day already has a plan")
    return "record_plan", {**body, "upgrades": planner.plan(state.fleet, **body)}


# Reads ----------------------------------------------------------------------------------------

def visible_to(caller):
    """Which deployments the caller may know about: a team's own, or for the others all."""
    if caller.startswith("team:"):
        return lambda deployment: caller == f"team:{deployment.team_id}"
    return lambda deployment: True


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
            raise NotFound("the deployment")
        visible = lambda deployment: deployment is only
    limit = DEFAULT_PAGE
    if "limit" in query:
        if not re.fullmatch("[1-9][0-9]{0,2}", query["limit"]) or int(query["limit"]) > MAX_PAGE:
            raise Invalid(f"limit must be an integer from 1 to {MAX_PAGE}")
        limit = int(query["limit"])
    after = None
    if "after" in query:
        after = tuple(query["after"].split("/"))
        if len(after) != 2 or not all(map(validation.IDENTIFIER.fullmatch, after)):
            raise Invalid("after must be <deployment_id>/<advisory_id>")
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
        self._state = State.replay(journal.entries())

    def handle(self, request):
        """The (status, JSON text or None) that answers a request."""
        try:
            return self._dispatch(request)
        except Refusal as refusal:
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
            raise NotFound("the endpoint")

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
            raise NotFound("the advisory")
        if route.id_kind == "deployment_id":
            deployment = self._state.fleet.deployments.get(path_id)
            if deployment is None or not visible_to(caller)(deployment):
                raise NotFound("the deployment")

    # Changes and their retries ----------------------------------------------------------------

    def _change(self, route, caller, path, path_id, request):
        """Check a change and carry it out, then make its key stand for the response.

        A refusal is a response like any other, so its key is remembered as well.
        """
        key = request.headers.get("idempotency-key", "")
        usable_key = 1 <= len(key) <= MAX_KEY_LENGTH
        known = self._state.replies.get((caller, key))
        reply = {"caller": caller, "key": key, "path": path,
                 "fingerprint": fingerprint(request.body)}
        change = None
        try:
            self._locate(route, caller, path_id)
            body = route.parse(validation.parse_json(request.body))
            if not usable_key:
                raise Invalid(f"Idempotency-Key must be 1 to {MAX_KEY_LENGTH} characters")
            if known:
                if (known.path, known.fingerprint) != (path, reply["fingerprint"]):
                    raise Refusal(409, "idempotency_key_reuse",
                                  "the key was used for a different request")
                return known.status, known.body
            if body["day"] < self._state.fleet.day:
                raise Refusal(409, "stale_time",
                              "day is lower than the highest day already accepted")
            change = route.action(self._state, path_id, body)
        except Refusal as refusal:
            if known or not usable_key:
                raise
            reply.update(status=refusal.status, body=error_body(refusal))
        entry = {"change": change, "reply": reply}
        remembered = self._state.apply(entry)
        self._save(entry)
        return remembered.status, remembered.body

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
            self._replace([{"change": ("reset", {**body, "tokens": tokens}), "reply": None}])
            return 204, None
        if (method, path) == ("GET", "/_test/export"):
            return 200, self._journal.export()
        if (method, path) == ("POST", "/_test/import"):
            document = validation.exported(validation.parse_json(raw), FORMAT)
            self._replace(document["entries"], document["seal"])
            return 204, None
        raise NotFound("the endpoint")

    def _replace(self, entries, seal=None):
        """Start over from other entries: all of them, or no change at all."""
        try:
            actual = self._journal.draft(entries)
        except (ValueError, RecursionError):
            raise Invalid("this is not a document the service exported") from None
        if seal is None:  # reset: the server built this entry
            replacement = State.replay(entries)
        elif actual != seal:
            raise Invalid("this is not a document the service exported")
        else:
            replacement = transfer.restore(entries, MAX_KEY_LENGTH)
        self._journal.adopt_draft()
        self._state = replacement
