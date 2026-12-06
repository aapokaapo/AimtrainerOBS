"""Turn OCR'd killfeed lines into a count of *your* kills.

The killfeed shows several entries at once and each entry stays on screen for
a few seconds, so every entry is read in many consecutive frames, and OCR
reads it a little differently each time (or not at all in some frames).

The Halo Infinite feed is anchored at the bottom: the newest entry is always
in the lowest row and each new entry pushes the older ones up one row. The
:class:`KillfeedTracker` therefore remembers which entry is in which row
("slot") and, for each frame, picks the shift (number of new entries) that
best explains what was read. A missing line proves nothing (a misread); only
lines that contradict a shift count against it.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Iterable, Optional, Sequence


@dataclass
class OcrLine:
    """One line of text read from the killfeed region."""

    text: str
    y: float  # vertical centre of the line in pixels (inside the region)
    left: float = 0.0  # left edge of the line in pixels (inside the region)
    height: float = 0.0  # text height in pixels (0 = unknown)


def normalize(text: str) -> str:
    text = re.sub(r"[^0-9a-zA-ZåäöÅÄÖ]+", " ", text.lower())
    return " ".join(text.split())


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


# Medal / announcement lines in the feed: "AapoKaapo earned an OVERKILL",
# "AapoKaapo achieved a KILLTACULAR". They start with the gamertag too.
NOT_A_VICTIM = ("earned", "achieved", "unlocked", "is", "was", "has", "got")


def _is_announcement(words: Sequence[str]) -> bool:
    if not words:
        return False
    first = words[0]
    for w in NOT_A_VICTIM:
        if first == w:
            return True
        # Allow a stray letter or two in front ("oearnedan..." when the
        # spaces were not read).
        if len(w) >= 5 and any(similarity(first[k:k + len(w)], w) >= 0.7 for k in range(3)):
            return True
    return False


class KillClassifier:
    """Decides whether a killfeed line is a kill made by the player.

    Halo Infinite killfeed lines have no verb: ``<killer> [weapon] [medal]
    <victim>``, e.g. ``AapoKaapo 🔫 ☆ 343 BF Scrub``. A death without a
    killer is ``☠ <victim>``. So a line is the player's kill when it *starts*
    with the player's gamertag and something (the victim) follows it.
    """

    def __init__(self, gamertag: str, name_similarity: float = 0.75) -> None:
        # Halo gamertags may carry a "#1234" suffix; it is never in the feed.
        self.gamertag = normalize(gamertag.split("#")[0]).replace(" ", "")
        self.name_similarity = name_similarity

    def is_player_kill(self, text: str) -> bool:
        if not self.gamertag:
            return False
        words = normalize(text).split()
        # OCR may read the bar or an icon in front of the name as a short
        # junk word, so the name may also start at the second word.
        starts = [0]
        if len(words) > 1 and len(words[0]) <= 2:
            starts.append(1)
        for start in starts:
            for end in range(start + 1, len(words)):
                candidate = "".join(words[start:end])
                if len(candidate) > len(self.gamertag) + 3:
                    break
                if similarity(candidate, self.gamertag) >= self.name_similarity:
                    if _is_announcement(words[end:]):
                        return False
                    victim = "".join(words[end:])
                    # The weapon/medal icons can read as 1-2 junk letters;
                    # a victim name is longer than that.
                    if len(victim) >= 3:
                        return True
        # Some OCR engines drop the spaces: "AapoKaapo0343PardonMy".
        for start in starts:
            joined = "".join(words[start:])
            n = len(self.gamertag)
            for cut in (n - 1, n, n + 1):
                head, rest = joined[:cut], joined[cut:]
                if similarity(head, self.gamertag) >= self.name_similarity and len(rest) >= 4:
                    return not _is_announcement([rest])
        return False


def entry_similarity(a: str, b: str) -> float:
    """How likely two OCR readings are the same killfeed entry.

    The weapon and medal icons in the middle of a line read as different
    junk in every frame, so besides the whole text the start (killer) and
    the end (victim) are compared on their own.
    """
    sa, sb = a.replace(" ", ""), b.replace(" ", "")
    if not sa or not sb:
        return 0.0
    full = similarity(sa, sb)
    # Both the killer and the victim must match: lines often differ only by
    # the victim's name.
    ends = min(similarity(sa[:8], sb[:8]), similarity(sa[-10:], sb[-10:]))
    return max(full, ends)


@dataclass
class _Entry:
    norm: str              # "" = an entry known to exist but not read yet
    last_seen: float
    first_seen: float
    seen: int = 0
    missed: int = 0        # frames in a row with other lines read but not this one
    is_kill: bool = False
    counted: bool = False  # True also for entries that must never count


@dataclass
class KillfeedTracker:
    classifier: KillClassifier
    newest_at: str = "bottom"
    # An entry not read for this long has left the feed.
    grace_seconds: float = 1.5
    # Scoring of a candidate shift: +1 per line that matches the entry
    # expected in its row, minus these.
    new_penalty: float = 0.5
    contradiction_cost: float = 2.0
    beyond_cost: float = 1.0       # line above all known entries
    match_threshold: float = 0.8
    max_new_per_frame: int = 4
    # Count a kill once its line has been read in this many frames, so a
    # single misread frame never adds a kill.
    confirm_frames: int = 2
    # The oldest (top) entry has left the feed once it has not been read in
    # this many frames in a row while the lines below it were.
    expire_frames: int = 2
    _slots: dict[int, _Entry] = field(default_factory=dict)
    _anchor: Optional[float] = None
    _gaps: list[float] = field(default_factory=list)
    _heights: list[float] = field(default_factory=list)

    def reset(self) -> None:
        self._slots.clear()
        self._anchor = None

    # -- geometry --------------------------------------------------------

    @property
    def line_pitch(self) -> float:
        if self._gaps:
            gaps = sorted(self._gaps[-60:])
            # Gaps across a missing line are multiples of the pitch: use the
            # small ones.
            small = [g for g in gaps if g <= gaps[0] * 1.5]
            return statistics.median(small)
        if self._heights:
            return statistics.median(self._heights[-60:]) * 1.35
        return 30.0

    def _learn_geometry(self, lines: Sequence[OcrLine]) -> None:
        ys = sorted(l.y for l in lines)
        for a, b in zip(ys, ys[1:]):
            if b - a > 2:
                self._gaps.append(b - a)
        self._heights += [l.height for l in lines if l.height > 0]
        del self._gaps[:-200], self._heights[:-200]

    def _slot_of(self, y: float, pitch: float) -> int:
        sign = 1 if self.newest_at == "bottom" else -1
        return max(0, round((self._anchor - y) * sign / pitch))

    def _update_anchor(self, lines: Sequence[OcrLine], pitch: float) -> None:
        sign = 1 if self.newest_at == "bottom" else -1
        edge = max(l.y * sign for l in lines) * sign  # newest-side line
        if self._anchor is None:
            self._anchor = edge
            return
        beyond = (edge - self._anchor) * sign
        if beyond > 0.5 * pitch:
            # A line below the remembered bottom row: the feed has moved.
            self._anchor = edge
        elif abs(beyond) < 0.5 * pitch:
            self._anchor = 0.8 * self._anchor + 0.2 * edge

    # -- main entry point -----------------------------------------------

    def _can_undo(self, m: int) -> bool:
        """Can the bottom *m* entries be dropped as misreads?"""
        for k in range(m):
            e = self._slots.get(k)
            if e is not None and (e.counted or e.seen >= self.confirm_frames):
                return False
        return True

    def _score(self, cur: dict[int, str], shift: int) -> float:
        known_top = max(self._slots) if self._slots else -1
        score = -self.new_penalty * abs(shift)
        for slot, norm in cur.items():
            if slot < shift:
                continue  # a new entry
            entry = self._slots.get(slot - shift)
            if entry is None:
                if slot - shift > known_top:
                    score -= self.beyond_cost
                continue
            if not entry.norm or entry_similarity(norm, entry.norm) >= self.match_threshold:
                score += 1
            else:
                score -= self.contradiction_cost
        return score

    def update(self, lines: Sequence[OcrLine], now: float) -> list[str]:
        """Feed one frame of OCR lines; return the texts of new player kills."""
        self._slots = {k: e for k, e in self._slots.items()
                       if now - e.last_seen <= self.grace_seconds}
        lines = [l for l in lines if normalize(l.text)]
        if not lines:
            return []  # nothing read: no information
        self._learn_geometry(lines)
        pitch = self.line_pitch
        self._update_anchor(lines, pitch)

        cur: dict[int, str] = {}
        texts: dict[int, str] = {}
        for line in lines:
            slot = self._slot_of(line.y, pitch)
            if slot not in cur:
                cur[slot] = normalize(line.text)
                texts[slot] = line.text

        if self._slots:
            # Negative shift: the newest entries were misreads that never
            # showed up again; drop them and move the rest back down.
            undo = [-m for m in range(self.max_new_per_frame, 0, -1) if self._can_undo(m)]
            shifts = [0] + list(range(1, self.max_new_per_frame + 1)) + undo
        else:
            shifts = [max(cur) + 1]  # empty feed before: every line is new
        best_shift, best_score = 0, None
        for shift in shifts:
            score = self._score(cur, shift)
            if best_score is None or score > best_score + 1e-9:
                best_shift, best_score = shift, score

        slots = {k + best_shift: e for k, e in self._slots.items() if k + best_shift >= 0}
        for k in range(best_shift):
            # New entries; rows that were not read get a placeholder that
            # takes the text of the first line read there.
            slots[k] = _Entry("", now, now)

        for slot, entry in slots.items():
            if slot not in cur:
                entry.missed += 1
        new_kills: list[str] = []
        for slot, norm in cur.items():
            entry = slots.get(slot)
            if entry is None:
                # A line in a row we knew nothing about: an old entry.
                entry = slots[slot] = _Entry(norm, now, now, seen=1, counted=True)
                continue
            if entry.norm and entry_similarity(norm, entry.norm) < self.match_threshold:
                continue  # misread this frame
            entry.norm = norm
            entry.last_seen = now
            entry.seen += 1
            entry.missed = 0
            if not entry.counted:
                entry.is_kill = entry.is_kill or self.classifier.is_player_kill(texts[slot])
                if entry.is_kill and entry.seen >= self.confirm_frames:
                    entry.counted = True
                    new_kills.append(texts[slot])
        # Drop expired entries from the top of the feed.
        while slots:
            top = max(slots)
            if slots[top].missed >= self.expire_frames and top > max(cur):
                del slots[top]
            else:
                break
        self._slots = slots
        return new_kills
