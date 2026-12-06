from aimtrainer_overlay.killfeed import KillClassifier, KillfeedTracker, OcrLine

PITCH = 30.0


def clf():
    return KillClassifier("AapoKaapo")


def test_classifier_halo_infinite_format():
    c = clf()
    # "<killer> [weapon icon] [medal icon] <victim>": icons read as junk.
    assert c.is_player_kill("AapoKaapo 343 BF Scrub")
    assert c.is_player_kill("| AapoKaapo ==- @ 343 BF Scrub")
    assert c.is_player_kill("AapoKaapo e* 343 KaleDucky")
    assert c.is_player_kill("ApoKaapo 343 KaleDucky")          # OCR typo
    # Not the player's kills:
    assert not c.is_player_kill("8 343 BF Scrub")              # skull = death
    assert not c.is_player_kill("343 BF Scrub ~- AapoKaapo")   # player was killed
    assert not c.is_player_kill("SomeoneElse =- 343 BF Scrub")
    assert not c.is_player_kill("Killed 343 BF Scrub")         # crosshair notice
    assert not c.is_player_kill("AapoKaapo")                   # no victim
    assert not c.is_player_kill("AapoKaapo e")                 # only icon junk
    assert not c.is_player_kill("")


def test_classifier_gamertag_with_spaces():
    c = KillClassifier("343 BF Scrub")
    assert c.is_player_kill("343 BF Scrub =- AapoKaapo")
    assert not c.is_player_kill("AapoKaapo =- 343 BF Scrub")


def feed(entries):
    """Lines for a bottom-anchored feed: entries[0] is the newest (lowest)."""
    return [OcrLine(text, 200 - i * PITCH) for i, text in enumerate(entries)]


def new_tracker():
    return KillfeedTracker(clf(), newest_at="bottom", grace_seconds=1.0)


def test_counts_each_entry_once_across_frames():
    t = new_tracker()
    total = 0
    total += len(t.update(feed(["AapoKaapo killed Bot1"]), 0.0))
    total += len(t.update(feed(["AapoKaapo killed Bot1"]), 0.1))
    total += len(t.update(feed(["AapoKaapo killed Bot2", "AapoKaapo killed Bot1"]), 0.2))
    total += len(t.update(feed(["AapoKaapo killed Bot2", "AapoKaapo killed Bot1"]), 0.3))
    total += len(t.update(feed(["Bot3 killed Other", "AapoKaapo killed Bot2", "AapoKaapo killed Bot1"]), 0.4))
    # Oldest expires.
    total += len(t.update(feed(["Bot3 killed Other", "AapoKaapo killed Bot2"]), 0.5))
    assert total == 2


def test_ocr_flicker_does_not_double_count():
    t = new_tracker()
    lines = ["AapoKaapo killed A", "AapoKaapo killed B", "AapoKaapo killed C"]
    total = len(t.update(feed(lines), 0.0))
    assert total == 3
    # Middle line unreadable for a frame (keep positions of the others).
    flicker = [OcrLine(lines[0], 200), OcrLine(lines[2], 200 - 2 * PITCH)]
    total += len(t.update(flicker, 0.1))
    total += len(t.update(feed(lines), 0.2))
    total += len(t.update(feed(lines), 0.3))
    assert total == 3


def test_identical_lines():
    """Bots often share a name, so many feed lines read exactly the same."""
    t = new_tracker()
    same = "AapoKaapo killed Marine"
    total = len(t.update(feed([same]), 0.0))
    total += len(t.update(feed([same, same]), 0.5))
    total += len(t.update(feed([same, same, same]), 1.0))
    for i in range(5):
        total += len(t.update(feed([same, same, same]), 1.1 + i * 0.1))
    total += len(t.update(feed([same, same]), 1.7))  # oldest expired
    total += len(t.update(feed([same, same, same]), 1.8))  # new kill
    assert total == 4


def test_new_entry_with_expiry_same_frame():
    t = new_tracker()
    t.update(feed(["AapoKaapo killed A", "AapoKaapo killed B"]), 0.0)
    got = t.update(feed(["AapoKaapo killed C", "AapoKaapo killed A"]), 0.1)
    assert got == ["AapoKaapo killed C"]


def test_newest_at_top():
    t = KillfeedTracker(clf(), newest_at="top")
    lines = lambda entries: [OcrLine(x, 10 + i * PITCH) for i, x in enumerate(entries)]
    assert len(t.update(lines(["AapoKaapo killed A"]), 0.0)) == 1
    assert len(t.update(lines(["AapoKaapo killed B", "AapoKaapo killed A"]), 0.1)) == 1
    assert len(t.update(lines(["AapoKaapo killed B", "AapoKaapo killed A"]), 0.2)) == 0


def test_entries_expire_after_grace():
    t = new_tracker()
    assert len(t.update(feed(["AapoKaapo killed A"]), 0.0)) == 1
    assert len(t.update([], 0.5)) == 0
    # Same text again long after the old one vanished = a new kill.
    assert len(t.update(feed(["AapoKaapo killed A"]), 3.0)) == 1


def test_unreadable_frame_does_not_recount():
    t = new_tracker()
    lines = ["AapoKaapo killed A", "AapoKaapo killed B"]
    assert len(t.update(feed(lines), 0.0)) == 2
    assert len(t.update([], 0.1)) == 0                       # nothing read
    assert len(t.update([OcrLine("@#%", 120)], 0.2)) == 0    # garbage read
    assert len(t.update(feed(lines), 0.3)) == 0
    assert len(t.update(feed(["AapoKaapo killed C"] + lines), 0.4)) == 1
