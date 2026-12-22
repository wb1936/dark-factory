"""Everything the service must remember, and how one journal entry changes it.

An entry says what a request did and which idempotency key its response belongs to:

    {"change": [name, arguments] or None,
     "reply": {"caller", "key", "path", "fingerprint"} or None}

The reply to a refusal also holds its "status" and "body". The answer to an accepted change
follows from the change, so it is worked out again instead of being stored. Live requests, a
restart and an import all go through `State.apply`, so they cannot disagree.
"""
import hashlib
from collections import namedtuple

from .fleet import Fleet
from .views import answer

FLEET_CHANGES = {
    "release": Fleet.release,
    "publish": Fleet.publish,
    "flag_exploited": Fleet.flag_exploited,
    "scan": Fleet.scan,
    "change": Fleet.change,
    "record_plan": Fleet.record_plan,
}

Reply = namedtuple("Reply", "path fingerprint status body")


def token_digest(token):
    """Tokens are kept, journalled and exported only as digests."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def holder_name(holder):
    """The caller that `{"role": ...}` or `{"team_id": ...}` stands for."""
    return holder["role"] if "role" in holder else f"team:{holder['team_id']}"


class State:
    def __init__(self):
        self.fleet = Fleet()
        self.tokens = {}   # digest of every token ever held -> caller
        self.current = {}  # caller -> digest of the token it holds now
        self.replies = {}  # (caller, idempotency key) -> Reply

    @classmethod
    def replay(cls, entries):
        state = cls()
        for entry in entries:
            state.apply(entry)
        return state

    def caller(self, digest):
        caller = self.tokens.get(digest)
        return caller if caller and self.current[caller] == digest else None

    def apply(self, entry):
        """Make the change, remember the reply, and return the reply."""
        if entry["change"]:
            self._make(*entry["change"])
        reply = entry["reply"]
        if reply is None:
            return None
        if entry["change"]:
            status, body = answer(self.fleet, *entry["change"])
        else:
            status, body = reply["status"], reply["body"]
        remembered = Reply(reply["path"], reply["fingerprint"], status, body)
        self.replies[reply["caller"], reply["key"]] = remembered
        return remembered

    def _make(self, name, arguments):
        if name == "reset":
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
