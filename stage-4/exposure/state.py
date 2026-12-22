"""Everything the service must remember, and how one journal entry changes it.

An entry says what a request did and which idempotency key its response belongs to:

    {"change": [name, arguments] or None,
     "reply": {"caller", "key", "path", "fingerprint"} or None}

The reply to a refusal also holds its "status" and "body". The answer to an accepted change
follows from the change, so it is worked out again instead of being stored. Live requests, a
restart and an import all go through `State.apply`, so they cannot disagree.

A history begins as one of the stage-1 service, whose entries and answers know no ecosystems.
A stage marker switches subsequent entries and answers to a new format. Old entries stay
as they were written, even when an import spans several such transitions.
"""
import hashlib
from collections import namedtuple

from .fleet import Fleet, package_id
from .timeline import LATENESS
from .views import answer

STAGE = 4  # the stage this service implements
TAKE_OVER = {"change": ["stage", {"number": STAGE}], "reply": None}

FLEET_CHANGES = {
    "release": Fleet.release,
    "yank": Fleet.yank,
    "publish": Fleet.publish,
    "amend": Fleet.amend,
    "withdraw": Fleet.withdraw,
    "flag_exploited": Fleet.flag_exploited,
    "scan": Fleet.scan,
    "change": Fleet.change,
    "freeze": Fleet.freeze,
    "accept": Fleet.accept,
    "record_plan": Fleet.record_plan,
}

Reply = namedtuple("Reply", "path fingerprint status body")


def token_digest(token):
    """Tokens are kept, journalled and exported only as digests."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def holder_name(holder):
    """The caller that `{"role": ...}` or `{"team_id": ...}` stands for."""
    return holder["role"] if "role" in holder else f"team:{holder['team_id']}"


def from_stage_1(name, arguments):
    """The arguments of a stage-1 change as this service has them: every package is plain."""
    if name in ("release", "publish"):
        return {**arguments, "ecosystem": "plain"}
    if name == "scan":
        return {**arguments,
                "changed": {package_id("plain", package): version
                            for package, version in arguments["changed"].items()},
                "gone": [package_id("plain", package) for package in arguments["gone"]]}
    if name == "record_plan":
        return {**arguments, "upgrades": [
            [package_id("plain", upgrade["package"]), upgrade["version"],
             [upgrade["deployment_id"]]] for upgrade in arguments["upgrades"]]}
    return arguments


class State:
    def __init__(self):
        self.stage = 1  # the service that writes the entries from here on
        self.fleet = Fleet()
        self.history_floor = 0
        self.knowledge_floor = 0
        self.tokens = {}   # digest of every token ever held -> caller
        self.current = {}  # caller -> digest of the token it holds now
        self.replies = {}  # (caller, idempotency key) -> Reply

    @classmethod
    def replay(cls, entries):
        state = cls()
        for entry in entries:
            state.apply(entry)
        return state

    def earliest_scan(self):
        if self.stage < 4:
            return self.fleet.day
        return max(self.knowledge_floor, self.fleet.day - LATENESS)

    def caller(self, digest):
        caller = self.tokens.get(digest)
        return caller if caller and self.current[caller] == digest else None

    def change_in(self, entry):
        """The (name, arguments) of an entry's change in the terms of this service, or None."""
        if entry["change"] is None:
            return None
        name, arguments = entry["change"]
        return name, from_stage_1(name, arguments) if self.stage == 1 else arguments

    def apply(self, entry):
        """Make the change, remember the reply, and return the reply."""
        change, reply = self.change_in(entry), entry["reply"]
        if change:
            self._make(*change)
        if reply is None:
            return None
        if change:
            status, body = answer(self.fleet, self.stage, *change)
        else:
            status, body = reply["status"], reply["body"]
        remembered = Reply(reply["path"], reply["fingerprint"], status, body)
        self.replies[reply["caller"], reply["key"]] = remembered
        return remembered

    def _make(self, name, arguments):
        if name == "stage":
            if self.stage == 2:
                self.history_floor = self.fleet.day
            if self.stage == 3:
                self.knowledge_floor = self.fleet.day
            self.stage = arguments["number"]
        elif name == "reset":
            self._reset(**arguments)
        elif name == "give_token":
            self._give_token(**arguments)
        else:
            FLEET_CHANGES[name](self.fleet, **arguments)

    def _reset(self, teams, deployments, tokens):
        self.fleet.found(teams, deployments)
        for caller, digest in tokens.items():
            self._hold(caller, digest)

    def _give_token(self, day, holder, digest):
        self.fleet.advance(day)
        self._hold(holder_name(holder), digest)

    def _hold(self, caller, digest):
        self.tokens[digest] = caller
        self.current[caller] = digest
