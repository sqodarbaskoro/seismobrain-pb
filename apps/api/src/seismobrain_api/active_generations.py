"""
File: active_generations.py
Description: Answers being generated right now, so that stop can cancel one
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from seismobrain_api.conversations import MessageRecord


@dataclass
class ActiveGenerations:
    """Per process: Starter runs a single API process."""

    # Held while a stop is recorded and while an answer is saved, so a stop can
    # never be accepted for an answer that is then saved as complete.
    lock: threading.Lock = field(default_factory=threading.Lock)
    _running: dict[str, tuple[str, str, threading.Event]] = field(default_factory=dict)
    # What stop saves at once, so history is right before the provider call returns.
    markers: dict[str, MessageRecord] = field(default_factory=dict)

    def start(
        self,
        message_id: str,
        conversation_id: str,
        user_id: str,
        marker: MessageRecord | None,
    ) -> threading.Event:
        """`marker` is None for a regenerate, which leaves the old answer in place."""
        cancelled = threading.Event()
        with self.lock:
            self._running[message_id] = (conversation_id, user_id, cancelled)
            if marker is not None:
                self.markers[message_id] = marker
        return cancelled

    def finish(self, message_id: str) -> None:
        self._running.pop(message_id, None)
        self.markers.pop(message_id, None)

    def cancel(
        self,
        message_id: str,
        conversation_id: str,
        user_id: str,
        on_first_cancel: Callable[[], object],
    ) -> bool:
        with self.lock:
            entry = self._running.get(message_id)
            if entry is None or entry[:2] != (conversation_id, user_id):
                return False
            if not entry[2].is_set():
                entry[2].set()
                on_first_cancel()
            return True
