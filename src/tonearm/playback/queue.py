"""The play queue: what plays, in which order, which one is playing, and what comes after it.

Entries wrap whatever the app plays (a library.FileItem in the desktop app, a path on the command line), so the same
file can be queued twice. Nothing here plays anything or imports Qt.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, field

REPEAT_MODES = ("off", "all", "one")

_ids = itertools.count(1)


@dataclass(eq=False)
class Entry:
    item: object
    uid: str = field(default_factory=lambda: f"q{next(_ids)}")


class PlayQueue:
    def __init__(self, rng: random.Random | None = None):
        self.entries: list[Entry] = []
        self.index = -1                   # the entry playing (or paused, or about to play); -1 for none
        self.repeat = "off"
        self.shuffle = False
        self._unshuffled: list[Entry] = []
        self._rng = rng or random.Random()

    # ------------------------------------------------------------------ reading

    def __len__(self) -> int:
        return len(self.entries)

    @property
    def current(self) -> Entry | None:
        return self.entries[self.index] if 0 <= self.index < len(self.entries) else None

    def find(self, uid: str) -> int:
        return next((i for i, e in enumerate(self.entries) if e.uid == uid), -1)

    def following(self, auto: bool = True) -> int | None:
        """Index of what plays after the current entry: `auto` when the current one ends by itself (repeat one plays
        it again), otherwise for the Next button."""
        n = len(self.entries)
        if n == 0:
            return None
        if self.index < 0:
            return 0
        if auto and self.repeat == "one":
            return self.index
        if self.index + 1 < n:
            return self.index + 1
        return 0 if self.repeat in ("all", "one") else None      # Next with repeat one goes round the list too

    def preceding(self) -> int | None:
        if not self.entries:
            return None
        if self.index > 0:
            return self.index - 1
        return len(self.entries) - 1 if self.repeat in ("all", "one") else (0 if self.index == 0 else None)

    @property
    def upcoming(self) -> list[Entry]:
        return self.entries[self.index + 1:] if self.index >= 0 else list(self.entries)

    # ------------------------------------------------------------------ changing

    def replace(self, items, start: int = 0) -> Entry | None:
        """Play these, starting with items[start]. With shuffle on, the others follow in a random order."""
        self.entries = [Entry(x) for x in items]
        self.index = min(max(start, 0), len(self.entries) - 1) if self.entries else -1
        self._unshuffled = list(self.entries)
        if self.shuffle:
            self._shuffle_upcoming()
        return self.current

    def add(self, items) -> list[Entry]:
        new = [Entry(x) for x in items]
        self.entries.extend(new)
        self._unshuffled.extend(new)
        return new

    def add_next(self, items) -> list[Entry]:
        new = [Entry(x) for x in items]
        at = self.index + 1 if self.index >= 0 else 0
        self.entries[at:at] = new
        cur = self.current if self.index >= 0 else None
        if cur is not None and cur in self._unshuffled:
            k = self._unshuffled.index(cur) + 1
            self._unshuffled[k:k] = new
        else:
            self._unshuffled[0:0] = new
        return new

    def remove(self, uids) -> None:
        """Take entries out; removing the one playing moves `index` to the entry after it (the caller decides whether
        to play that)."""
        gone = set(uids)
        cur = self.current
        keep = [e for e in self.entries if e.uid not in gone]
        if cur is not None and cur.uid in gone:
            after = [e for e in self.entries[self.index + 1:] if e.uid not in gone]
            self.entries = keep
            self.index = keep.index(after[0]) if after else -1
        else:
            self.entries = keep
            self.index = keep.index(cur) if cur is not None else -1
        self._unshuffled = [e for e in self._unshuffled if e.uid not in gone]

    def move(self, uid: str, to: int) -> None:
        i = self.find(uid)
        if i < 0:
            return
        cur = self.current
        e = self.entries.pop(i)
        to = max(0, min(to, len(self.entries)))
        self.entries.insert(to, e)
        self.index = self.entries.index(cur) if cur is not None else -1

    def clear(self, keep_current: bool = False) -> None:
        cur = self.current
        if keep_current and cur is not None:
            self.entries, self.index, self._unshuffled = [cur], 0, [cur]
        else:
            self.entries, self.index, self._unshuffled = [], -1, []

    def jump(self, index: int | None) -> Entry | None:
        if index is None or not 0 <= index < len(self.entries):
            return None
        self.index = index
        return self.current

    def set_repeat(self, mode: str) -> None:
        if mode in REPEAT_MODES:
            self.repeat = mode

    def cycle_repeat(self) -> str:
        self.repeat = REPEAT_MODES[(REPEAT_MODES.index(self.repeat) + 1) % len(REPEAT_MODES)]
        return self.repeat

    def set_shuffle(self, on: bool) -> None:
        on = bool(on)
        if on == self.shuffle:
            return
        self.shuffle = on
        if on:
            self._unshuffled = list(self.entries)
            self._shuffle_upcoming()
        else:
            # Back to the order they were added in, from the current entry on.
            cur = self.current
            known = set(map(id, self._unshuffled))
            order = [e for e in self._unshuffled if e in self.entries] + \
                    [e for e in self.entries if id(e) not in known]
            if cur is not None:
                played = self.entries[:self.index]
                rest = [e for e in order if e is not cur and e not in played]
                self.entries = played + [cur] + rest
                self.index = len(played)
            else:
                self.entries = order

    def _shuffle_upcoming(self) -> None:
        head = self.entries[:self.index + 1] if self.index >= 0 else []
        tail = self.entries[len(head):]
        self._rng.shuffle(tail)
        self.entries = head + tail
