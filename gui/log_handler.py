"""
Thread-safe logging handler routing log messages to the GUI terminal queue.
"""

import logging
from queue import Queue
import time


class QueueLogHandler(logging.Handler):
    """
    Custom logging Handler that sends formatted log records to a Queue.
    """

    def __init__(self, log_queue: Queue):
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.log_queue.put({
                "type": "LOG_ENTRY",
                "time": time.time(),
                "level": record.levelname,
                "name": record.name,
                "message": msg,
            })
        except Exception:
            self.handleError(record)
