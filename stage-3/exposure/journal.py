"""The append-only file that outlives the process.

One line per entry, in the order the service applied them. A line is handed to the operating
system before the response it backs is sent, so killing the process at any point loses only
requests nobody was answered about. A kill in the middle of a write leaves a last line without
its newline; reading the journal back cuts it off.
"""
import hashlib
import json
import os

FORMAT = "exposure-journal-3"


def _line(entry):
    """The one text form of an entry: it survives a parse and re-encode unchanged."""
    return json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


class Journal:
    def __init__(self, path):
        self._path = path
        self._draft_path = path + ".new"
        self._open(hashlib.sha256())

    def _open(self, seal):
        self._file = open(self._path, "a+b", buffering=0)
        self._seal = seal  # the running digest of every line in the file

    def close(self):
        self._file.close()

    def entries(self):
        """Read every complete entry back, oldest first. Call it once, before any append."""
        whole = 0
        with open(self._path, "rb") as lines:
            for line in lines:
                if not line.endswith(b"\n"):
                    break
                whole += len(line)
                self._seal.update(line)
                yield json.loads(line)
        self._file.truncate(whole)

    def append(self, entry):
        line = _line(entry)
        self._seal.update(line)
        rest = memoryview(line)
        while rest:
            rest = rest[self._file.write(rest):]

    def draft(self, entries):
        """Write another history next to this one, and return its seal."""
        self._draft_seal = hashlib.sha256()
        with open(self._draft_path, "wb") as draft:
            for entry in entries:
                line = _line(entry)
                self._draft_seal.update(line)
                draft.write(line)
            draft.flush()
            os.fsync(draft.fileno())
        return self._draft_seal.hexdigest()

    def discard_draft(self):
        os.remove(self._draft_path)

    def adopt_draft(self):
        """Make the draft the journal: a crash leaves either the old history or the new one."""
        self.close()
        os.replace(self._draft_path, self._path)
        self._open(self._draft_seal)

    def export(self):
        """The journal as one JSON document, sealed so that an altered copy is recognised."""
        self._file.seek(0)
        lines = self._file.read()
        return b'{"format":"%s","seal":"%s","entries":[%s]}' % (
            FORMAT.encode("ascii"), self._seal.hexdigest().encode("ascii"),
            lines[:-1].replace(b"\n", b","))
