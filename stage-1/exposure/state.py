"""Everything the service must remember, and how one journal entry changes it.

An entry is `{"change": [name, arguments] or None, "reply": {...} or None}`: what the request
did to the fleet, and the response its idempotency key now stands for. Live requests, a
restart and an import all go through `State.apply`, so they cannot disagree.
"""
import hashlib

from .fleet import Fleet

FLEET_CHANGES = {
    "release": Fleet.release,
    "publish": Fleet.publish,
    "flag_exploited": Fleet.flag_exploited,
    "scan": Fleet.scan,
    "change": Fleet.change,
    "record_plan": Fleet.record_plan,
}


def token_digest(token):
    """Tokens are kept, journalled and exported only as digests."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


class State:
    def __init__(self):
        self.fleet = Fleet()
        self.tokens = {}   # digest of every token ever held -> caller
        self.current = {}  # caller -> digest of the token it holds now
        self.replies = {}  # (caller, idempotency key) -> reply

    def caller(self, digest):
        caller = self.tokens.get(digest)
        return caller if caller and self.current[caller] == digest else None

    def apply(self, entry):
        if entry["change"]:
            name, arguments = entry["change"]
            if name == "reset":
                self._reset(**arguments)
            elif name == "give_token":
                self._give_token(**arguments)
            else:
                FLEET_CHANGES[name](self.fleet, **arguments)
        reply = entry["reply"]
        if reply:
            self.replies[reply["caller"], reply["key"]] = reply

    def _reset(self, teams, deployments, tokens):
        self.fleet.found(teams, deployments)
        for caller, digest in tokens.items():
            self.tokens[digest] = caller
            self.current[caller] = digest

    def _give_token(self, day, caller, digest):
        self.fleet.advance(day)
        self.tokens[digest] = caller
        self.current[caller] = digest
