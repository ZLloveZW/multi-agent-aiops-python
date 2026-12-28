"""Authenticated local JSON messages between isolated Python environments.

Only send_bytes/recv_bytes are used. The channel never accepts pickle objects.
"""

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from pathlib import Path
from threading import BoundedSemaphore

logger = logging.getLogger(__name__)
REQUEST_LIMIT = 256 * 1024
RESPONSE_LIMIT = 8 * 1024 * 1024


def _endpoint(address):
    if address.startswith("127.0.0.1:"):
        return ("127.0.0.1", int(address.split(":")[1])), "AF_INET"
    return address, "AF_PIPE" if os.name == "nt" else "AF_UNIX"


def request(address, secret, payload, timeout):
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > REQUEST_LIMIT:
        raise ValueError("oversized investigation request")
    endpoint, family = _endpoint(address)
    with Client(endpoint, family=family, authkey=secret.encode()) as connection:
        connection.send_bytes(raw)
        if not connection.poll(timeout):
            raise TimeoutError
        return json.loads(connection.recv_bytes(RESPONSE_LIMIT))


def respond(connection, investigate):
    with connection:
        try:
            if not connection.poll(5):
                return
            payload = json.loads(connection.recv_bytes(REQUEST_LIMIT))
            result = investigate(payload)
            raw = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
            if len(raw) > RESPONSE_LIMIT:
                raw = b'{"channel_error":"response_too_large"}'
        except Exception as exc:  # noqa: BLE001 - isolate provider errors at the process boundary
            # Never return prompts, provider details or arbitrary exception text.
            logger.error("Local diagnosis failed (%s)", type(exc).__name__)
            raw = b'{"channel_error":"local_diagnosis_failed"}'
        try:
            connection.send_bytes(raw)
        except (EOFError, OSError):
            pass  # Caller timed out or stopped.


def listen(address, secret, ready, investigate, concurrency):
    endpoint, family = _endpoint(address)
    slots = BoundedSemaphore(concurrency)
    with (
        Listener(endpoint, family=family, authkey=secret.encode(), backlog=16) as listener,
        ThreadPoolExecutor(max_workers=concurrency) as pool,
    ):
        if family == "AF_INET":
            address = f"127.0.0.1:{listener.address[1]}"
        marker = Path(ready)
        pending = marker.with_suffix(".tmp")
        pending.write_text(address, encoding="utf-8")
        pending.replace(marker)
        while True:
            try:
                connection = listener.accept()
            except (AuthenticationError, EOFError, OSError):
                continue
            if not slots.acquire(blocking=False):
                with connection:
                    try:
                        connection.send_bytes(b'{"channel_error":"local_diagnosis_busy"}')
                    except OSError:
                        pass
                continue
            pool.submit(respond, connection, investigate).add_done_callback(lambda _: slots.release())
