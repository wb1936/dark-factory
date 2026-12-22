"""Start the service. `PORT` is the port to listen on, `DATA_DIR` where the journal lives."""
import asyncio
import gc
import os
import signal

from . import http_server
from .api import Service
from .journal import Journal


async def main():
    data_dir = os.environ.get("DATA_DIR", "/data")
    os.makedirs(data_dir, exist_ok=True)
    service = Service(Journal(os.path.join(data_dir, "journal.jsonl")))
    # The domain objects hold no reference cycles, and walking them all would stall requests.
    gc.freeze()
    gc.set_threshold(100_000, 50, 1000)

    stop = asyncio.Event()
    if os.name == "posix":
        for signum in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(signum, stop.set)
    server = await http_server.start(service.handle, int(os.environ.get("PORT", "8080")))
    await stop.wait()
    server.close()


asyncio.run(main())
