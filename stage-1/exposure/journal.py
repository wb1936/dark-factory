"""The append-only file that outlives the process.

One line per entry, in the order the service applied them. A line is handed to the operating
system before the response it backs is sent, so killing the process at any point loses only
requests nobody was answered about. A kill in the middle of a write leaves a last line without
its newline; opening the journal cuts it off.
"""
import hashlib
import json
import os

FORMAT = "exposure-journal-1"


def encode(entry):
    """The one text form of an entry: it survives a parse and re-encode unchanged."""
    return json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("ascii")


def _digest(lines):
    return hashlib.sha256(FORMAT.encode("ascii") + b"\n" + lines).hexdigest()


class Journal:
    def __init__(self, path):
        self._path = path
        self._file = open(path, "a+b", buffering=0)

    def read(self):
        """Every complete entry, oldest first, after dropping an unfinished last line."""
        lines = self._lines()
        self._file.truncate(len(lines))
        return [json.loads(line) for line in lines.splitlines()]

    def append(self, entry):
        self._write(self._file, encode(entry) + b"\n")

    def replace(self, entries):
        """Swap in a whole new history; a crash leaves either the old one or the new one."""
        fresh_path = self._path + ".new"
        with open(fresh_path, "wb", buffering=0) as fresh:
            self._write(fresh, b"".join(encode(entry) + b"\n" for entry in entries))
            os.fsync(fresh.fileno())
        self._file.close()
        os.replace(fresh_path, self._path)
        self._file = open(self._path, "a+b", buffering=0)

    def export(self):
        """The journal as one JSON document, sealed with a digest of its lines."""
        lines = self._lines()
        return b'{"format":"%s","digest":"%s","entries":[%s]}' % (
            FORMAT.encode("ascii"), _digest(lines).encode("ascii"),
            lines[:-1].replace(b"\n", b","))

    def _lines(self):
        self._file.seek(0)
        data = self._file.read()
        return data[:data.rfind(b"\n") + 1]

    @staticmethod
    def _write(file, data):
        view = memoryview(data)
        while view:
            view = view[file.write(view):]


def exported_entries(document):
    """The entries of an exported document, or None if this service did not produce it."""
    if type(document) is not dict or set(document) != {"format", "digest", "entries"}:
        return None
    entries = document["entries"]
    if document["format"] != FORMAT or type(entries) is not list:
        return None
    lines = b"".join(encode(entry) + b"\n" for entry in entries)
    return entries if _digest(lines) == document["digest"] else None
