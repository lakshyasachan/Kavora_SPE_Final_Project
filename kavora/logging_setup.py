"""Structured JSON logging to stdout and (optionally) straight to Logstash.

Every log record becomes one JSON document. Fields passed through ``extra=``
(event, transaction_id, fraud_probability, ...) are kept as top-level keys so
Kibana can aggregate on them without any grok parsing.
"""
from __future__ import annotations

import json
import logging
import queue
import socket
import sys
import threading
import time
from datetime import datetime, timezone

from kavora.config import Settings

_STANDARD_ATTRS = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def __init__(self, static_fields: dict):
        super().__init__()
        self.static_fields = static_fields

    def format(self, record: logging.LogRecord) -> str:
        doc = {
            "@timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            **self.static_fields,
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                # "event" is an object in Elastic Common Schema - keep our flat label separate
                doc["event_type" if key == "event" else key] = value
        if record.exc_info:
            doc["exception"] = self.formatException(record.exc_info)
        return json.dumps(doc, default=str)


class LogstashTCPHandler(logging.Handler):
    """Non-blocking TCP shipper: records are queued and sent by a daemon thread.

    If Logstash is down the application keeps working; records are dropped once
    the in-memory buffer is full instead of slowing down fraud scoring.
    """

    def __init__(self, host: str, port: int, max_queue: int = 20000):
        super().__init__()
        self.host, self.port = host, port
        self.queue: queue.Queue[str] = queue.Queue(maxsize=max_queue)
        self.dropped = 0
        self._sock: socket.socket | None = None
        threading.Thread(target=self._run, name="logstash-shipper", daemon=True).start()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(self.format(record))
        except queue.Full:
            self.dropped += 1
        except Exception:  # pragma: no cover - never let logging break the app
            self.handleError(record)

    def _connect(self) -> socket.socket:
        sock = socket.create_connection((self.host, self.port), timeout=5)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        return sock

    def _run(self) -> None:
        backoff = 1.0
        while True:
            line = self.queue.get()
            batch = [line]
            while len(batch) < 500:
                try:
                    batch.append(self.queue.get_nowait())
                except queue.Empty:
                    break
            payload = ("\n".join(batch) + "\n").encode()
            while True:
                try:
                    if self._sock is None:
                        self._sock = self._connect()
                    self._sock.sendall(payload)
                    backoff = 1.0
                    break
                except OSError:
                    if self._sock is not None:
                        try:
                            self._sock.close()
                        except OSError:
                            pass
                    self._sock = None
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 30)
                    if self.queue.full():  # give up on this batch under pressure
                        self.dropped += len(batch)
                        break


_configured = False


def setup_logging(settings: Settings, service: str | None = None) -> logging.Logger:
    global _configured
    root = logging.getLogger()
    if _configured:
        return logging.getLogger("kavora")
    static = {
        "service": service or settings.service_name,
        "pod": settings.pod_name,
        "app_version": settings.app_version,
        "build": settings.build_number,
        "git_commit": settings.git_commit,
    }
    formatter = JsonFormatter(static)
    root.handlers.clear()
    stdout = logging.StreamHandler(sys.stdout)
    stdout.setFormatter(formatter)
    root.addHandler(stdout)
    if settings.logstash_host:
        shipper = LogstashTCPHandler(settings.logstash_host, settings.logstash_port)
        shipper.setFormatter(formatter)
        root.addHandler(shipper)
    root.setLevel(settings.log_level.upper())
    # uvicorn's access log is replaced by our own request middleware
    logging.getLogger("uvicorn.access").disabled = True
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True
    return logging.getLogger("kavora")
