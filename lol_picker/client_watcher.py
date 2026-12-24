"""Notices in the background when champion select starts. It only reads."""

import threading

from lol_picker.lcu_client import LCUClient, LCUClientError, account_identity_match


class ClientWatcher(threading.Thread):
    POLL_SECONDS = 2

    def __init__(self, user):
        super().__init__(name="client-watcher", daemon=True)
        self.user = user
        self.phase = None
        self._client = None
        self._last_phase = None
        self._current = 0  # Number of champion selects noticed so far.
        self._seen = 0  # The last one that was already opened.
        self._lock = threading.Lock()
        self._stopped = threading.Event()

    def in_champ_select(self):
        return self.phase == "ChampSelect"

    def pending(self):
        """Is there a champion select that has not been opened yet?"""
        return self.in_champ_select() and self._current != self._seen

    def mark_seen(self):
        """Do not open the current champion select again."""
        self.check()  # It may have started after the last look.
        self._seen = self._current

    def check(self):
        with self._lock:
            try:
                if self._client is None:
                    client = LCUClient()
                    if not account_identity_match(self.user, client.current_summoner() or {}):
                        client.session.close()
                        self.phase = None
                        return
                    self._client = client
                phase = self._client.gameflow_phase()
            except (LCUClientError, OSError, ValueError):
                # The last known phase is kept: a hiccup is not a new champion select.
                if self._client:
                    self._client.session.close()
                    self._client = None
                self.phase = None
                return
            if phase == "ChampSelect" and self._last_phase != "ChampSelect":
                self._current += 1
            self._last_phase = phase
            self.phase = phase

    def stop(self):
        self._stopped.set()

    def run(self):
        while not self._stopped.is_set():
            self.check()
            self._stopped.wait(self.POLL_SECONDS)
        with self._lock:
            if self._client:
                self._client.session.close()
                self._client = None
