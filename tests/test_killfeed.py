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


def new_tracker(**kw):
    return KillfeedTracker(clf(), newest_at="bottom", grace_seconds=1.0, **kw)


def simulate(tracker, events, end, fps=6, lifetime=4.0, misread=None):
    """Play a killfeed: events = [(time, text)], each entry visible for
    *lifetime* seconds, newest at the bottom. *misread(frame_no, text)* may
    change how a line is read in one frame. Returns the counted kill texts."""
    counted = []
    t, frame_no = 0.0, 0
    while t <= end:
        visible = [text for (et, text) in events if et <= t < et + lifetime]
        visible.reverse()
        if misread:
            visible = [misread(frame_no, i, text) for i, text in enumerate(visible)]
        lines = [l for l in feed(visible) if l.text is not None]
        counted += tracker.update(lines, t)
        t += 1 / fps
        frame_no += 1
    return counted


def test_each_entry_counted_once():
    events = [(0.0, "AapoKaapo == 343 Bot1"), (1.0, "AapoKaapo == 343 Bot2"),
              (1.5, "343 Bot3 == 343 Bot4"), (2.2, "AapoKaapo == 343 Bot5")]
    got = simulate(new_tracker(), events, end=8)
    assert len(got) == 3


def test_icon_junk_changing_every_frame():
    """Weapon / medal icons read as different junk in every frame."""
    junk = ["mee C)", "==- @", "mms =)", "e*", "~-", "@ (*)", "=", "mm"]

    def misread(frame_no, i, text):
        killer, victim = text.split(" == ")
        return f"{killer} {junk[(frame_no + i) % len(junk)]} {victim}"

    events = [(0.0, "AapoKaapo == 343 KaleDucky"), (1.2, "AapoKaapo == 343 BF Scrub"),
              (2.4, "AapoKaapo == 343 KaleDucky")]
    got = simulate(new_tracker(), events, end=8, misread=misread)
    assert len(got) == 3


def test_ocr_flicker_and_junk_many_runs():
    """Lines unreadable in 10 % of frames and icon junk changing every frame.

    Over many simulated runs almost every one must be counted exactly, and
    none may be off by more than one kill.
    """
    import random

    names = ["Marine", "KaleDucky", "BF Scrub", "Grunt", "Elite", "Jackal", "Brute", "Hunter"]
    junk = ["mee C)", "==- @", "mms =)", "e*", "~-", "@ (*)", "=", "mm", ""]
    exact, worst = 0, 0
    for seed in range(60):
        rnd = random.Random(seed)

        def misread(frame_no, i, text):
            if rnd.random() < 0.10:
                return None
            killer, victim = text.split(" == ")
            return f"{killer} {rnd.choice(junk)} {victim}"

        events, t = [], 0.5
        for _ in range(12):
            events.append((t, f"AapoKaapo == 343 {rnd.choice(names)}"))
            t += 1.1 * rnd.uniform(0.6, 1.4)
        err = len(simulate(new_tracker(), events, end=t + 6, misread=misread)) - 12
        exact += err == 0
        worst = max(worst, abs(err))
    assert exact >= 54, exact
    assert worst <= 1


def test_garbage_in_one_frame_is_not_a_kill():
    t = new_tracker()
    assert t.update(feed(["AapoKaapo == 343 Bot1"]), 0.0) == []      # not confirmed yet
    assert len(t.update(feed(["AapoKaapo == 343 Bot1"]), 0.2)) == 1
    # One frame with a bogus extra line, then it is gone.
    assert t.update(feed(["AapoKaap0 =- 3 Bxt", "AapoKaapo == 343 Bot1"]), 0.4) == []
    assert t.update(feed(["AapoKaapo == 343 Bot1"]), 0.6) == []
    assert t.update(feed(["AapoKaapo == 343 Bot1"]), 0.8) == []


def test_identical_lines():
    """Bots often share a name, so many feed lines read exactly the same."""
    same = "AapoKaapo == 343 Marine"
    events = [(0.0, same), (1.0, same), (2.0, same), (4.5, same)]
    got = simulate(new_tracker(), events, end=10)
    assert len(got) == 4


def test_new_entry_while_oldest_expires():
    events = [(0.0, "AapoKaapo == 343 Marine"), (1.0, "AapoKaapo == 343 Grunt"),
              (4.0, "AapoKaapo == 343 KaleDucky")]  # Marine expires as KaleDucky appears
    got = simulate(new_tracker(), events, end=9)
    assert len(got) == 3


def test_newest_at_top():
    t = KillfeedTracker(clf(), newest_at="top")
    lines = lambda entries: [OcrLine(x, 10 + i * PITCH) for i, x in enumerate(entries)]
    total = 0
    for now in (0.0, 0.2, 0.4):
        total += len(t.update(lines(["AapoKaapo == 343 A"]), now))
    for now in (0.6, 0.8, 1.0):
        total += len(t.update(lines(["AapoKaapo == 343 B", "AapoKaapo == 343 A"]), now))
    assert total == 2


def test_same_text_again_after_old_entry_gone():
    t = new_tracker()
    total = len(t.update(feed(["AapoKaapo == 343 A"]), 0.0))
    total += len(t.update(feed(["AapoKaapo == 343 A"]), 0.2))
    for now in (2.5, 3.0, 3.5):
        total += len(t.update([], now))
    total += len(t.update(feed(["AapoKaapo == 343 A"]), 6.0))
    total += len(t.update(feed(["AapoKaapo == 343 A"]), 6.2))
    assert total == 2


def test_unreadable_frame_does_not_recount():
    t = new_tracker()
    lines = ["AapoKaapo == 343 A", "AapoKaapo == 343 B"]
    total = len(t.update(feed(lines), 0.0)) + len(t.update(feed(lines), 0.2))
    assert total == 2
    assert len(t.update([], 0.4)) == 0                       # nothing read
    assert len(t.update([OcrLine("@#%", 120)], 0.6)) == 0    # garbage read
    assert len(t.update(feed(lines), 0.8)) == 0
    new = ["AapoKaapo == 343 C"] + lines
    assert len(t.update(feed(new), 1.0)) + len(t.update(feed(new), 1.2)) == 1


def test_medal_lines_are_not_kills():
    clf = KillClassifier("AapoKaapo")
    assert not clf.is_player_kill("AapoKaapo earned an OVERKILL")
    assert not clf.is_player_kill("AapoKaapo achieved a KILLTACULAR")
    assert not clf.is_player_kill("AapoKaapo eamed a Double Kill")  # OCR typo
    assert clf.is_player_kill("AapoKaapo 343 BF Scrub")


def test_lines_without_spaces():
    """PaddleOCR often drops the spaces between the name and the victim."""
    clf = KillClassifier("AapoKaapo")
    assert clf.is_player_kill("AapoKaapo0343PardonMy")
    assert clf.is_player_kill("I AapoKaapoC ★ 3433BrewDog")
    assert not clf.is_player_kill("AapoKaapoearnedanOVERKILL")
    assert not clf.is_player_kill("lAapoKaapcoearnedanOVERKILL")
    assert not clf.is_player_kill("343 PardonMlyAapokaapo")
    assert not clf.is_player_kill("AapoKaapo0")
