"""A small HTTP/1.1 server on asyncio: keep-alive, sized and chunked bodies, nothing else."""
import asyncio
import sys
import traceback
from http import HTTPStatus

MAX_HEAD = 64 * 1024
MAX_BODY = 1024 * 1024 * 1024

REASONS = {status.value: status.phrase for status in HTTPStatus}
INTERNAL_ERROR = '{"error":{"code":"internal_error","message":"the service failed"}}'
BAD_REQUEST = '{"error":{"code":"validation_failed","message":"the request is not valid HTTP"}}'


JSON_HEADERS = "Content-Type: application/json\r\n"
# A page may run what is written in it and read from this service, and nothing else.
HTML_HEADERS = (
    "Content-Type: text/html; charset=utf-8\r\n"
    "Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; img-src data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'\r\n"
    "Referrer-Policy: no-referrer\r\n"
    "X-Content-Type-Options: nosniff\r\n"
    "Cache-Control: no-cache\r\n")


class Html(bytes):
    """A body that is a web page; every other body is JSON."""


class Request:
    __slots__ = ("method", "target", "headers", "body", "keep_alive")

    def __init__(self, method, target, headers, keep_alive):
        self.method = method
        self.target = target
        self.headers = headers
        self.keep_alive = keep_alive
        self.body = b""


class BadRequest(Exception):
    pass


def _header_text(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _parse_head(head):
    first, *lines = head[:-4].split(b"\r\n")
    parts = first.split(b" ")
    if len(parts) != 3 or not parts[1].startswith(b"/") or not parts[2].startswith(b"HTTP/1."):
        raise BadRequest
    headers = {}
    for line in lines:
        name, colon, value = line.partition(b":")
        if not colon:
            raise BadRequest
        headers[_header_text(name).lower()] = _header_text(value.strip(b" \t"))
    connection = headers.get("connection", "").lower()
    keep_alive = connection != "close" if parts[2] == b"HTTP/1.1" else connection == "keep-alive"
    return Request(parts[0].decode("latin-1"), parts[1].decode("latin-1"), headers, keep_alive)


async def _read_body(reader, headers):
    if "chunked" in headers.get("transfer-encoding", "").lower():
        chunks, total = [], 0
        while True:
            size = int((await reader.readuntil(b"\r\n")).split(b";")[0], 16)
            total += size
            if size < 0 or total > MAX_BODY:
                raise BadRequest
            if size == 0:
                while await reader.readuntil(b"\r\n") != b"\r\n":
                    pass  # trailers
                return b"".join(chunks)
            chunks.append(await reader.readexactly(size))
            if await reader.readexactly(2) != b"\r\n":
                raise BadRequest
    size = int(headers.get("content-length") or 0)
    if not 0 <= size <= MAX_BODY:
        raise BadRequest
    return await reader.readexactly(size) if size else b""


def _response(status, body, keep_alive):
    head = f"HTTP/1.1 {status} {REASONS[status]}\r\n"
    if not keep_alive:
        head += "Connection: close\r\n"
    if body is None:
        return (head + "\r\n").encode("ascii")
    if type(body) is str:
        body = body.encode("utf-8")
    head += HTML_HEADERS if isinstance(body, Html) else JSON_HEADERS
    head += f"Content-Length: {len(body)}\r\n\r\n"
    return head.encode("ascii") + body


async def _serve(handle, reader, writer):
    try:
        while True:
            request = _parse_head(await reader.readuntil(b"\r\n\r\n"))
            if request.headers.get("expect", "").lower() == "100-continue":
                writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            request.body = await _read_body(reader, request.headers)
            try:
                status, body = handle(request)
            except Exception:
                traceback.print_exc(file=sys.stderr)
                status, body = 500, INTERNAL_ERROR
            writer.write(_response(status, body, request.keep_alive))
            await writer.drain()
            if not request.keep_alive:
                return
    except (BadRequest, ValueError, asyncio.LimitOverrunError):
        writer.write(_response(422, BAD_REQUEST, keep_alive=False))
    except (asyncio.IncompleteReadError, ConnectionError):
        pass  # the client went away
    finally:
        writer.close()


async def start(handle, port):
    """Serve `handle(request) -> (status, body)` on every interface."""
    return await asyncio.start_server(
        lambda reader, writer: _serve(handle, reader, writer),
        host="0.0.0.0", port=port, limit=MAX_HEAD, backlog=1024)
