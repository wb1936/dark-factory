"""The HTTP API: who may call what, in which order requests are checked, and the answers.

`Service.handle` runs one request from start to finish without yielding, so requests take
effect one at a time, in the order they are handled.
"""
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote

from . import planner, transfer, validation
from .http_server import Html
from .refusals import Invalid, NotFound, Refusal
from .state import STAGE, TAKE_OVER, State, token_digest
from .versions import ECOSYSTEMS
from .views import advisory_view, deployment_text, exposure_view, to_json

DASHBOARD = Html(Path(__file__).with_name("dashboard.html").read_bytes())

DEFAULT_PAGE = 100
MAX_PAGE = 500
MAX_KEY_LENGTH = 200


def error_body(refusal):
    return to_json({"error": {"code": refusal.code, "message": refusal.message}})


def visible_to(caller):
    """Which deployments the caller may know about: a team's own, or for the others all."""
    if caller.startswith("team:"):
        return lambda deployment: caller == f"team:{deployment.team_id}"
    return lambda deployment: True


def find_deployment(state, caller, deployment_id):
    """The deployment, if it exists as far as the caller may know."""
    deployment = state.fleet.deployments.get(deployment_id)
    if deployment is None or not visible_to(caller)(deployment):
        raise NotFound("the deployment")
    return deployment


# Changes --------------------------------------------------------------------------------------
# Each takes the state, the caller, the id in the path and the checked body. It refuses, or
# returns the name and arguments of the change to make.

def post_token(state, caller, _, body):
    holder = body["holder"]
    if "team_id" in holder and holder["team_id"] not in state.fleet.teams:
        raise NotFound("the team")
    digest = token_digest(body["token"])
    if digest in state.tokens:
        raise Refusal(409, "token_taken", "a caller holds or has held this token")
    return "give_token", {"day": body["day"], "holder": holder, "digest": digest}


def named_release(state, body):
    return state.fleet.find_release(body["ecosystem"], body["package"], body["version"])


def post_release(state, caller, _, body):
    if named_release(state, body):
        raise Refusal(409, "already_released", "this version of the package is released")
    return "release", body


def post_yank(state, caller, _, body):
    release = named_release(state, body)
    if release is None:
        raise Refusal(409, "unknown_release", "this version of the package is not released")
    if release.yanked:
        raise Refusal(409, "already_yanked", "the release is already yanked")
    return "yank", body


def post_advisory(state, caller, _, body):
    if body["advisory_id"] in state.fleet.advisories:
        raise Refusal(409, "already_exists", "the advisory is already published")
    return "publish", body


def active_advisory(state, advisory_id):
    advisory = state.fleet.advisories[advisory_id]
    if advisory.withdrawn_day is not None:
        raise Refusal(409, "withdrawn", "the advisory has been withdrawn")
    return advisory


def post_amendment(state, caller, advisory_id, body):
    active_advisory(state, advisory_id)
    return "amend", {**body, "advisory_id": advisory_id}


def post_withdrawal(state, caller, advisory_id, body):
    active_advisory(state, advisory_id)
    return "withdraw", {**body, "advisory_id": advisory_id}


def post_exploited(state, caller, advisory_id, body):
    advisory = active_advisory(state, advisory_id)
    if body.get("since", body["day"]) < advisory.published_day:
        raise Refusal(409, "before_publication", "since is before the advisory was published")
    if advisory.exploited_day is not None:
        raise Refusal(409, "already_exploited", "the advisory is already flagged")
    return "flag_exploited", {**body, "advisory_id": advisory_id}


def post_scan(state, caller, deployment_id, body):
    packages, known = body["packages"], state.fleet.packages
    for id, version in packages.items():
        if id not in known or known[id].find(version) is None:
            raise Refusal(409, "unknown_release", f"{id} {version} has not been released")
    # Most of a scan repeats the one before it: journal only the difference.
    running = state.fleet.deployments[deployment_id].packages
    return "scan", {
        "day": body["day"], "deployment_id": deployment_id,
        "changed": {id: version for id, version in packages.items()
                    if id not in running or running[id].version != version},
        "gone": [id for id in running if id not in packages]}


def post_change(state, caller, deployment_id, body):
    return "change", {**body, "deployment_id": deployment_id}


def post_freeze(state, caller, _, body):
    find_deployment(state, caller, body["deployment_id"])
    return "freeze", body


def post_acceptance(state, caller, _, body):
    deployment = find_deployment(state, caller, body["deployment_id"])
    advisory = state.fleet.advisories.get(body["advisory_id"])
    if advisory is None or advisory.id not in deployment.exposures.get(advisory.package_id, ()):
        raise Refusal(409, "not_exposed", "the deployment is not exposed to this advisory")
    return "accept", body


def post_plan(state, caller, _, body):
    if body["day"] in state.fleet.planned_days:
        raise Refusal(409, "already_planned", "this day already has a plan")
    return "record_plan", {**body, "upgrades": planner.plan(state.fleet, **body)}


# Reads ----------------------------------------------------------------------------------------
# Each takes the state, the caller, the id in the path and the query, and returns JSON text.

def read_day(state, query):
    if "as_of" not in query:
        return state.fleet.day
    text = query["as_of"]
    if re.fullmatch("[0-9]+", text):
        digits = text.lstrip("0") or "0"
        if len(digits) <= 4000 and state.history_floor <= int(digits) <= state.fleet.day:
            return int(digits)
    raise Invalid("as_of must be an integer within the available history")


def read_moment(state, query):
    day = read_day(state, query)
    if "known" not in query:
        return day, state.fleet.day
    text = query["known"]
    if "as_of" in query and re.fullmatch("[0-9]+", text):
        digits = text.lstrip("0") or "0"
        if len(digits) <= 4000:
            known = int(digits)
            if max(day, state.knowledge_floor) <= known <= state.fleet.day:
                return day, known
    raise Invalid("known requires as_of and a day within the available knowledge history")


def get_deployment(state, caller, deployment_id, query):
    return deployment_text(state.fleet.deployments[deployment_id].at(read_day(state, query)))


def get_advisory(state, caller, advisory_id, query):
    return to_json({"advisory": advisory_view(state.fleet.advisories[advisory_id])})


def get_summary(state, caller, _, query):
    return to_json(state.fleet.summary(*read_moment(state, query)))


def get_exposures(state, caller, _, query):
    fleet = state.fleet
    visible = visible_to(caller)
    if "deployment_id" in query:
        only = find_deployment(state, caller, query["deployment_id"])
        visible = lambda deployment: deployment is only
    ecosystem = query.get("ecosystem")
    if ecosystem is not None and ecosystem not in ECOSYSTEMS:
        raise Invalid(f"ecosystem must be one of {', '.join(ECOSYSTEMS)}")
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
    day, known = read_moment(state, query)
    page, has_more = fleet.exposures_page(visible, ecosystem, after, limit, day, known)
    return to_json({"exposures": [exposure_view(deployment, exposure, day, known)
                                  for deployment, exposure in page],
                    "has_more": has_more})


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
    Route("POST", "/yanks", {"feed"}, post_yank, validation.named_release),
    Route("POST", "/advisories", {"feed"}, post_advisory, validation.advisory),
    Route("POST", "/advisories/{advisory_id}/amendments", {"feed"}, post_amendment,
          validation.amendment),
    Route("POST", "/advisories/{advisory_id}/withdrawal", {"feed"}, post_withdrawal,
          validation.withdrawal),
    Route("POST", "/advisories/{advisory_id}/exploited", {"feed"}, post_exploited,
          validation.exploited),
    Route("POST", "/deployments/{deployment_id}/scans", {"scanner"}, post_scan, validation.scan),
    Route("POST", "/deployments/{deployment_id}/changes", {"ops"}, post_change,
          validation.change),
    Route("POST", "/freezes", {"team", "ops"}, post_freeze, validation.freeze),
    Route("POST", "/acceptances", {"team", "ops"}, post_acceptance, validation.acceptance),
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
        self._take_over()

    def handle(self, request):
        """The (status, body) that answers a request: JSON text, the dashboard or None."""
        try:
            return self._dispatch(request)
        except Refusal as refusal:
            return refusal.status, error_body(refusal)

    def _dispatch(self, request):
        path, _, query = request.target.partition("?")
        if request.method == "GET" and path == "/health":
            return 200, '{"status":"ok"}'
        if request.method == "GET" and path == "/dashboard":
            return 200, DASHBOARD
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
        return 200, route.action(self._state, caller, path_id, fields)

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
            find_deployment(self._state, caller, path_id)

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
        if known and (known.path, known.fingerprint) == (path, reply["fingerprint"]):
            return known.status, known.body  # the same request fails or passes the same checks
        change = None
        try:
            self._locate(route, caller, path_id)
            raw = validation.parse_json(request.body)
            if route.parse is validation.amendment:
                body = route.parse(raw, self._state.fleet.advisories[path_id].ecosystem)
            else:
                body = route.parse(raw)
            if not usable_key:
                raise Invalid(f"Idempotency-Key must be 1 to {MAX_KEY_LENGTH} characters")
            if known:
                raise Refusal(409, "idempotency_key_reuse",
                              "the key was used for a different request")
            minimum = (self._state.earliest_scan() if route.action is post_scan
                       else self._state.fleet.day)
            if body["day"] < minimum:
                raise Refusal(409, "stale_time", "day is earlier than the allowed minimum")
            change = route.action(self._state, caller, path_id, body)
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

    def _take_over(self):
        """Mark the end of a history that an earlier service wrote."""
        if self._state.stage != STAGE:
            self._state.apply(TAKE_OVER)
            self._save(TAKE_OVER)

    # Test control -----------------------------------------------------------------------------

    def _dispatch_test(self, method, path, raw):
        if (method, path) == ("POST", "/_test/reset"):
            self._reset(validation.reset(validation.parse_json(raw)))
            return 204, None
        if (method, path) == ("GET", "/_test/export"):
            return 200, self._journal.export()
        if (method, path) == ("POST", "/_test/import"):
            self._import(**validation.exported(validation.parse_json(raw), transfer.FORMATS))
            return 204, None
        raise NotFound("the endpoint")

    def _reset(self, body):
        tokens = {caller: token_digest(token) for caller, token in body["tokens"].items()}
        entries = [TAKE_OVER, {"change": ["reset", {**body, "tokens": tokens}], "reply": None}]
        self._journal.draft(entries)
        self._adopt(State.replay(entries))

    def _import(self, format, seal, entries):
        """Take over all of an exported history, or refuse it and change nothing."""
        try:
            if self._journal.draft(entries) != seal:
                raise ValueError("the seal is another document's")
            replacement = transfer.restore(entries, format, MAX_KEY_LENGTH)
        except (Invalid, ValueError, RecursionError):
            self._journal.discard_draft()
            raise Invalid("this is not a document the service exported") from None
        self._adopt(replacement)

    def _adopt(self, state):
        """Continue from the history drafted in the journal, which leads to this state."""
        self._journal.adopt_draft()
        self._state = state
        self._take_over()
