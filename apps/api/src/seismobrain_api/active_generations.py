"""
File: active_generations.py
Description: Answers being generated right now, so that stop can cancel one
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass
class ActiveGenerations:
    """Per process: Starter runs a single API process."""

    # Held while a stop is recorded and while an answer is saved, so a stop can
    # never be accepted for an answer that is then saved as complete.
    lock: threading.Lock = field(default_factory=threading.Lock)
    _running: dict[str, tuple[str, str, threading.Event]] = field(default_factory=dict)

    def start(self, message_id: str, conversation_id: str, user_id: str) -> threading.Event:
        cancelled = threading.Event()
        with self.lock:
            self._running[message_id] = (conversation_id, user_id, cancelled)
        return cancelled

    def finish(self, message_id: str) -> None:
        self._running.pop(message_id, None)

    def cancel(self, message_id: str, conversation_id: str, user_id: str) -> bool:
        with self.lock:
            entry = self._running.get(message_id)
            if entry is None or entry[:2] != (conversation_id, user_id):
                return False
            entry[2].set()
            return True
