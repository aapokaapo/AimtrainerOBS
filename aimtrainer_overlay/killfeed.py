"""Turn OCR'd killfeed lines into a count of *your* kills.

The killfeed shows several entries at once and each entry stays on screen for
a few seconds, so every entry is visible in many consecutive frames. The
:class:`KillfeedTracker` keeps a list of entries it has already seen and, for
each new frame, works out how many entries were added since the previous one
by aligning the new frame against that list. Only new entries in which you
are the killer are counted.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Iterable, Sequence


@dataclass
class OcrLine:
    """One line of text read from the killfeed region."""

    text: str
    y: float  # vertical centre of the line in pixels (inside the region)


def normalize(text: str) -> str:
    text = re.sub(r"[^0-9a-zA-ZåäöÅÄÖ]+", " ", text.lower())
    return " ".join(text.split())


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


class KillClassifier:
    """Decides whether a killfeed line is a kill made by the player."""

    def __init__(
        self,
        gamertag: str,
        kill_verbs: Iterable[str] = ("killed",),
        you_words: Iterable[str] = ("you",),
        name_similarity: float = 0.75,
        verb_similarity: float = 0.75,
    ) -> None:
        # Halo gamertags may carry a "#1234" suffix; it is never in the feed.
        self.gamertag = normalize(gamertag.split("#")[0]).replace(" ", "")
        self.kill_verbs = [normalize(v) for v in kill_verbs if v]
        self.you_words = {normalize(w) for w in you_words if w}
        self.name_similarity = name_similarity
        self.verb_similarity = verb_similarity

    def _verb_index(self, words: list[str]) -> int | None:
        for i, word in enumerate(words):
            for verb in self.kill_verbs:
                if word == verb or similarity(word, verb) >= self.verb_similarity:
                    return i
        return None

    def killer(self, text: str) -> str | None:
        """The killer part of a kill line, or ``None`` if it is not a kill line."""
        words = normalize(text).split()
        idx = self._verb_index(words)
        if not idx:  # None, or the verb is the first word (no killer)
            return None
        return " ".join(words[:idx])

    def is_player_kill(self, text: str) -> bool:
        killer = self.killer(text)
        if not killer:
            return False
        words = killer.split()
        # "You killed X"
        if words[-1] in self.you_words and len(words) <= 2:
            return True
        if not self.gamertag:
            return False
        # OCR often adds junk in front of the name (medal icons, clan tags),
        # so compare the gamertag against every suffix of the killer part.
        for start in range(len(words)):
            candidate = "".join(words[start:])
            if similarity(candidate, self.gamertag) >= self.name_similarity:
                return True
        return False


@dataclass
class _Entry:
    norm: str
    y: float
    last_seen: float
    is_kill: bool


@dataclass
class KillfeedTracker:
    classifier: KillClassifier
    newest_at: str = "bottom"
    grace_seconds: float = 1.2
    new_penalty: float = 0.6
    skip_cost: float = 0.3
    extra_cost: float = 1.0
    text_strictness: float = 8.0
    position_weight: float = 0.35
    max_new_per_frame: int = 4
    _entries: list[_Entry] = field(default_factory=list)  # newest first
    _pitches: list[float] = field(default_factory=list)

    def reset(self) -> None:
        self._entries.clear()

    # -- helpers ---------------------------------------------------------

    @property
    def line_pitch(self) -> float | None:
        if not self._pitches:
            return None
        return statistics.median(self._pitches[-50:])

    def _order(self, lines: Sequence[OcrLine]) -> list[OcrLine]:
        reverse = self.newest_at == "bottom"
        return sorted(lines, key=lambda l: l.y, reverse=reverse)

    def _match_cost(self, line_norm: str, line_y: float, entry: _Entry, shift: int) -> float:
        # Kill lines often differ only by the victim's name, so even a small
        # text difference must be expensive. A couple of OCR typos still
        # cost less than declaring a new entry.
        sim = similarity(line_norm, entry.norm)
        cost = min(1.0, (1.0 - sim) * self.text_strictness)
        pitch = self.line_pitch
        if pitch and self.position_weight:
            # Each new entry pushes the older ones one line away from the
            # anchor edge (up when the newest is at the bottom).
            direction = -1 if self.newest_at == "bottom" else 1
            expected = direction * shift * pitch
            off = abs((line_y - entry.y) - expected) / pitch
            cost += self.position_weight * min(1.0, off)
        return cost

    def _align(self, lines: list[tuple[str, float]], shift: int) -> tuple[float, list[tuple]]:
        """Align ``lines[shift:]`` against the tracked entries.

        Returns the cost and a list of operations, oldest-last:
        ``("match", line_idx, entry_idx)``, ``("skip", entry_idx)`` (entry not
        read this frame) and ``("extra", line_idx)`` (line that fits no
        entry). Tracked entries after the last operation were not read at
        all: they are the oldest ones and simply expired, so they cost
        nothing.
        """
        a = lines[shift:]
        b = self._entries
        n, m = len(a), len(b)
        inf = float("inf")
        dp = [[inf] * (m + 1) for _ in range(n + 1)]
        back: list[list[tuple | None]] = [[None] * (m + 1) for _ in range(n + 1)]
        dp[0][0] = 0.0
        for i in range(n + 1):
            for j in range(m + 1):
                cur = dp[i][j]
                if cur == inf:
                    continue
                if i < n and j < m:
                    c = cur + self._match_cost(a[i][0], a[i][1], b[j], shift)
                    if c < dp[i + 1][j + 1]:
                        dp[i + 1][j + 1] = c
                        back[i + 1][j + 1] = (i, j, "match")
                if j < m:
                    c = cur + self.skip_cost
                    if c < dp[i][j + 1]:
                        dp[i][j + 1] = c
                        back[i][j + 1] = (i, j, "skip")
                if i < n:
                    c = cur + self.extra_cost
                    if c < dp[i + 1][j]:
                        dp[i + 1][j] = c
                        back[i + 1][j] = (i, j, "extra")
        best_j = min(range(m + 1), key=lambda j: dp[n][j])
        ops: list[tuple] = []
        i, j = n, best_j
        while back[i][j] is not None:
            pi, pj, op = back[i][j]
            if op == "match":
                ops.append(("match", pi + shift, pj))
            elif op == "skip":
                ops.append(("skip", pj))
            else:
                ops.append(("extra", pi + shift))
            i, j = pi, pj
        ops.reverse()
        return dp[n][best_j], ops

    # -- main entry point -----------------------------------------------

    def update(self, lines: Sequence[OcrLine], now: float) -> list[str]:
        """Feed one frame of OCR lines; return the texts of new player kills."""
        ordered = self._order([l for l in lines if normalize(l.text)])
        for first, second in zip(ordered, ordered[1:]):
            gap = abs(first.y - second.y)
            if gap > 0:
                self._pitches.append(gap)
        self._pitches = self._pitches[-200:]

        # Forget entries that have not been read for a while.
        self._entries = [e for e in self._entries if now - e.last_seen <= self.grace_seconds]

        norm_lines = [(normalize(l.text), l.y) for l in ordered]
        max_shift = min(len(norm_lines), self.max_new_per_frame) if self._entries else len(norm_lines)
        best: tuple[float, int, list[tuple]] | None = None
        for shift in range(0, max_shift + 1):
            cost, ops = self._align(norm_lines, shift)
            cost += self.new_penalty * shift
            if best is None or cost < best[0] - 1e-9:
                best = (cost, shift, ops)
        assert best is not None
        _, shift, ops = best

        # Entries past the last operation were not read at all. Normally that
        # means they were the oldest and expired. But if most of the feed was
        # unreadable this frame (an explosion behind the text...), it is an
        # OCR glitch: keep them so they are not counted again next frame.
        matched = sum(1 for op in ops if op[0] == "match")
        glitch = matched < len(self._entries) / 2
        used = {op[2] if op[0] == "match" else op[1] for op in ops if op[0] != "extra"}
        tail = [e for idx, e in enumerate(self._entries) if idx not in used] if glitch else []

        new_kills: list[str] = []
        entries: list[_Entry] = []
        for line in ordered[:shift]:
            is_kill = self.classifier.is_player_kill(line.text)
            entries.append(_Entry(normalize(line.text), line.y, now, is_kill))
            if is_kill:
                new_kills.append(line.text)
        for op in ops:
            if op[0] == "match":
                entry = self._entries[op[2]]
                entry.norm, entry.y = norm_lines[op[1]]
                entry.last_seen = now
                entries.append(entry)
            elif op[0] == "skip":
                # Unreadable this frame (OCR flicker): keep it for a while.
                entry = self._entries[op[1]]
                if now - entry.last_seen <= self.grace_seconds:
                    entries.append(entry)
            else:
                # A line we cannot place (e.g. one that flickered back in at
                # the old end of the feed). Track it, but never count it.
                norm, y = norm_lines[op[1]]
                entries.append(_Entry(norm, y, now, False))
        self._entries = entries + tail
        return new_kills
