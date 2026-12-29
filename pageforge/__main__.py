"""Run in combined mode, API-only mode or as an independent worker."""

import argparse
import os
import signal
import threading

from .settings import Settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["serve", "worker", "api"], default="serve", nargs="?")
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.mode == "worker":
        from .database import Database
        from .queue import Queue
        from .worker import Pool

        quit_event = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: quit_event.set())
        db = Database(settings.dsn, settings.root)
        workers = Pool(Queue(db, settings.limits), settings.storage, settings.workers, settings.timeout)
        try:
            workers.start()
            quit_event.wait()
        finally:
            workers.close()
            db.close()
    else:
        import uvicorn

        from .api import create_app

        if args.mode == "api":
            settings.workers = 0
        uvicorn.run(
            create_app(settings),
            host=settings.host,
            port=int(os.getenv("PORT", "8211")),
            proxy_headers=False,
        )


if __name__ == "__main__":
    main()
