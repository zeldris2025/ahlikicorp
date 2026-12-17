"""Runs the LS Central sync automatically, inside the web server.

wsgi.py calls start() when the site starts (gunicorn on Azure, or
runserver locally), so nothing else has to be launched. A background thread
checks once a minute and sync.run_tick() decides whether a batch is due: one
every LS_CENTRAL_INTERVAL_MINUTES (all day for the first import, then inside
the nightly window). The last run and
a lock are kept in the database, so several server processes checking at
once still pull only one batch per interval.
"""

import logging
import threading
import time

from django.conf import settings
from django.db import close_old_connections

from . import sync

logger = logging.getLogger(__name__)

CHECK_SECONDS = 60
# Results not worth a log line every minute.
QUIET = {'Outside the sync window.', sync.NOT_DUE, sync.NO_NEW}

_started = False
_start_lock = threading.Lock()


def start():
    """Start the background thread once per process, if the sync is on."""
    global _started
    if not settings.LS_CENTRAL_ENABLED:
        return False
    with _start_lock:
        if _started:
            return False
        _started = True
    threading.Thread(target=run_forever, name='ls-central-sync', daemon=True).start()
    return True


def run_forever(write=None):
    write = write or (lambda line: print(line, flush=True))
    write(f'[ls-central] Automatic sync on: {settings.LS_CENTRAL_BATCH_SIZE} products every '
          f'{settings.LS_CENTRAL_INTERVAL_MINUTES} min; all day until the first import is done, '
          f'then between {settings.LS_CENTRAL_WINDOW_START} and {settings.LS_CENTRAL_WINDOW_END}.')
    while True:
        close_old_connections()
        try:
            result = sync.run_tick()
        except Exception as exc:  # never let one bad tick stop the schedule
            logger.exception('LS Central sync tick failed')
            result = f'Failed: {exc}'
        finally:
            close_old_connections()
        if result not in QUIET:
            write(f'[ls-central] {result}')
        time.sleep(CHECK_SECONDS)
