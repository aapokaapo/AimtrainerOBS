"""End-to-end: synthetic 1080p frames -> Tesseract OCR -> tracker -> run.

Skipped when Tesseract is not installed.
"""

import shutil

import cv2
import numpy as np
import pytest

from aimtrainer_overlay import vision
from aimtrainer_overlay.killfeed import KillClassifier, KillfeedTracker
from aimtrainer_overlay.run import FINISHED, GameStateMachine, Run, Signals

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")

from aimtrainer_overlay.config import DEFAULT_CONFIG

KF = DEFAULT_CONFIG["killfeed"]
REGION = KF["region"]
LIFETIME = 4.0  # seconds a feed entry stays on screen
MAX_LINES = 5
FONT = cv2.FONT_HERSHEY_SIMPLEX


def _feed_line(frame, x, y, killer, victim, s):
    """'| killer [weapon] [medal] victim' like the Halo Infinite killfeed."""
    h = int(26 * s)
    end = x + int(530 * s)
    overlay = frame.copy()
    cv2.rectangle(overlay, (x, y - h + 4), (end, y + 6), (90, 60, 30), -1)
    cv2.addWeighted(overlay, 0.6, frame, 0.4, 0, frame)
    cv2.line(frame, (x + 2, y - h + 8), (x + 2, y + 4), (240, 240, 240), 2)
    cv2.putText(frame, killer, (x + int(12 * s), y), FONT, 0.75 * s, (245, 245, 245), 2, cv2.LINE_AA)
    wx = x + int(185 * s)
    cv2.rectangle(frame, (wx, y - int(14 * s)), (wx + int(55 * s), y - int(6 * s)), (235, 235, 235), -1)
    cv2.circle(frame, (wx + int(95 * s), y - int(8 * s)), int(10 * s), (235, 235, 235), 2)
    cv2.putText(frame, victim, (wx + int(125 * s), y), FONT, 0.75 * s, (60, 205, 245), 2, cv2.LINE_AA)


def render(entries, rng, score=None, notice=None, size=(1920, 1080)):
    """A noisy 'game' frame with the killfeed drawn bottom-anchored.

    entries[0] is the newest feed line; each entry is (killer, victim).
    """
    w, h = size
    s = h / 1080
    frame = rng.integers(30, 110, size=(h, w, 3), dtype=np.uint8)
    x0 = int(0.03 * w)
    newest_y = int(0.615 * h)
    for i, (killer, victim) in enumerate(entries):
        _feed_line(frame, x0, newest_y - i * int(28 * s), killer, victim, s)
    if notice:
        cv2.putText(frame, f"Killed {notice}", (int(0.237 * w), int(0.512 * h)), FONT, 0.8 * s,
                    (245, 235, 215), 2, cv2.LINE_AA)
    if score is not None:
        x1, y1 = int(0.405 * w), int(0.864 * h)
        cv2.rectangle(frame, (x1, y1), (int(0.47 * w), int(0.892 * h)), (190, 110, 40), -1)
        text = str(score)
        (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_DUPLEX, 0.95 * s, 2)
        cv2.putText(frame, text, (int(0.4685 * w) - tw, int(0.888 * h)), cv2.FONT_HERSHEY_DUPLEX,
                    0.95 * s, (250, 250, 250), 2, cv2.LINE_AA)
        cv2.putText(frame, "4:04", (int(0.483 * w), int(0.888 * h)), cv2.FONT_HERSHEY_DUPLEX,
                    0.95 * s, (250, 250, 250), 2, cv2.LINE_AA)
    return frame


def test_killfeed_frame_ocr():
    rng = np.random.default_rng(7)
    clf = KillClassifier("AapoKaapo")
    for size in ((1920, 1080), (2560, 1440)):
        frame = render([("AapoKaapo", "343 KaleDucky"), ("Marine", "343 BF Scrub")], rng,
                       score=35, notice="343 KaleDucky", size=size)
        lines = vision.killfeed_lines(frame, KF)
        texts = [l.text for l in lines]
        assert len(lines) == 2, texts                      # "Killed ..." notice dropped
        assert [clf.is_player_kill(t) for t in texts] == [False, True], texts
        score = vision.ocr_number(vision.crop(frame, DEFAULT_CONFIG["score"]["region"]))
        assert score == 35


def test_simulated_match_counts_kills():
    rng = np.random.default_rng(1)
    target = 12
    victims = ["Marine", "Marine", "Grunt", "Marine", "Elite", "Marine"]
    # A kill every 1.1 s, some kills by others mixed in.
    events = []  # (time, text, is_mine)
    t = 1.0
    mine = 0
    while mine < target:
        events.append((t, ("AapoKaapo", f"343 {victims[mine % len(victims)]}"), True))
        mine += 1
        if mine % 4 == 0:
            events.append((t + 0.5, ("Marine", "343 Grunt"), False))
        t += 1.1

    tracker = KillfeedTracker(KillClassifier("AapoKaapo"), newest_at="bottom")
    machine = GameStateMachine(run=Run(target_kills=target))
    fps = 8
    now = 0.0
    end = events[-1][0] + 2
    while now < end:
        visible = [text for (et, text, _) in events if et <= now < et + LIFETIME]
        visible = list(reversed(visible))[:MAX_LINES]  # newest first
        frame = render(visible, rng)
        lines = vision.killfeed_lines(frame, KF)
        kills = tracker.update(lines, now)
        machine.update(Signals(new_kills=len(kills)), now)
        now += 1 / fps

    run = machine.run
    assert run.state == FINISHED
    assert run.kills == target
    # Run starts on the first kill (t=1.0) and ends on the last one.
    last_mine = max(et for (et, _, is_mine) in events if is_mine)
    assert run.elapsed(999) == pytest.approx(last_mine - 1.0, abs=0.3)


def test_post_game_screen_detected():
    """Mimics the Halo Infinite post-game carousel (OPERATION / CHALLENGES)."""
    from aimtrainer_overlay.config import DEFAULT_CONFIG

    end_cfg = DEFAULT_CONFIG["detection"]["end"]
    probe = vision.TextProbe(end_cfg["region"], end_cfg["keywords"], end_cfg["threshold"])
    for w, h in ((1920, 1080), (2560, 1440)):
        frame = np.full((h, w, 3), 25, dtype=np.uint8)
        s = h / 1125
        cv2.rectangle(frame, (int(880 * s * 1.0), int(212 * s)), (int(1115 * s), int(242 * s)), (225, 225, 225), -1)
        cv2.putText(frame, "O P E R A T I O N", (int(895 * s), int(236 * s)), cv2.FONT_HERSHEY_SIMPLEX, 0.75 * s, (40, 40, 40), 2)
        cv2.putText(frame, "L A S T   S T A N D", (int(760 * s), int(305 * s)), cv2.FONT_HERSHEY_SIMPLEX, 1.8 * s, (240, 240, 240), 3)
        cv2.putText(frame, "CHALLENGES", (int(895 * s), int(500 * s)), cv2.FONT_HERSHEY_DUPLEX, 1.1 * s, (240, 240, 240), 2)
        frame = cv2.resize(frame, (w, h))
        assert probe.check(frame), (w, h)
        # A normal in-game frame must not trigger it.
        assert not probe.check(np.full((h, w, 3), 60, dtype=np.uint8))


def _loading_frame(w=1920, h=1080, seed=0):
    """Mimics the loading screen: dark blue space, bright nebula, tip text lower left."""
    rng = np.random.default_rng(seed)
    frame = np.zeros((h, w, 3), dtype=np.uint8)
    frame[:] = (50, 25, 10)  # BGR dark blue
    cv2.circle(frame, (int(w * 0.65), int(h * 0.55)), int(h * 0.25), (150, 110, 70), -1)
    frame = cv2.GaussianBlur(frame, (0, 0), h * 0.08)
    frame = cv2.add(frame, rng.integers(0, 25, size=frame.shape, dtype=np.uint8))
    s = h / 1125
    cv2.putText(frame, "DRIP, SKIP OR FLIP", (int(278 * s), int(972 * s)),
                cv2.FONT_HERSHEY_SIMPLEX, 1.25 * s, (240, 240, 240), 2, cv2.LINE_AA)
    cv2.putText(frame, "Switch weapons, grenades, and equipment depending on your enemies and the environment.",
                (int(278 * s), int(1025 * s)), cv2.FONT_HERSHEY_SIMPLEX, 0.85 * s, (240, 240, 240), 2, cv2.LINE_AA)
    return frame


def test_loading_screen_detected():
    from aimtrainer_overlay.config import DEFAULT_CONFIG

    probe = vision.Probe.from_config(DEFAULT_CONFIG["detection"]["loading"], None)
    for w, h in ((1920, 1080), (2560, 1440)):
        assert probe.check(_loading_frame(w, h)), (w, h)
    # A gameplay-like frame with the killfeed (above the tip area) must not trigger it.
    game = np.random.default_rng(3).integers(20, 90, size=(1080, 1920, 3), dtype=np.uint8)
    game = render([("AapoKaapo", "343 Marine")] * 5, np.random.default_rng(3), score=40)
    assert not probe.check(game)


def test_full_match_space_screen_to_space_screen():
    """Space screen -> 5 kills -> space screen again, with real OCR."""
    from aimtrainer_overlay.app import Overlay
    from aimtrainer_overlay.config import DEFAULT_CONFIG
    import copy

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["gamertag"] = "AapoKaapo"
    cfg["target_kills"] = 5
    cfg["detection"]["end_offset_seconds"] = 1.0
    overlay = Overlay(cfg)
    det = cfg["detection"]
    loading = vision.Probe.from_config(det["loading"], None)
    end = vision.Probe.from_config(det["end"], None)
    tracker = KillfeedTracker(KillClassifier("AapoKaapo"))
    rng = np.random.default_rng(5)

    def post_game():
        f = np.full((1080, 1920, 3), 25, dtype=np.uint8)
        cv2.putText(f, "O P E R A T I O N", (860, 226), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (240, 240, 240), 2)
        cv2.putText(f, "CHALLENGES", (860, 480), cv2.FONT_HERSHEY_DUPLEX, 1.1, (240, 240, 240), 2)
        return f

    kills_at = [3.0, 4.2, 5.4, 6.6, 7.8]
    t = 0.0
    while t < 14.0:
        if t < 2.0:
            frame = _loading_frame(seed=int(t * 10))
        elif t < 10.0:
            visible = [("AapoKaapo", f"343 Bot{i}") for i, kt in enumerate(kills_at) if kt <= t < kt + 4]
            frame = render(list(reversed(visible)), rng)
        elif t < 12.0:
            frame = _loading_frame(seed=int(t * 10))
        else:
            frame = post_game()
        lines = vision.killfeed_lines(frame, KF)
        s = Signals(new_kills=len(tracker.update(lines, t)),
                    loading=loading.check(frame), end=end.check(frame))
        overlay.machine.update(s, t)
        t += 0.25

    run = overlay.run
    assert run.state == FINISHED
    assert run.kills == 5
    assert run.started_at == pytest.approx(2.0)
    # 2.0 -> space screen at 10.0, minus end_offset_seconds
    assert run.elapsed(99) == pytest.approx(7.0)


def test_end_probe_needs_both_words():
    from aimtrainer_overlay.config import DEFAULT_CONFIG

    probe = vision.Probe.from_config(DEFAULT_CONFIG["detection"]["end"], None)
    assert probe.matches("OPERATION\nLAST STAND\nCHALLENGES")
    assert not probe.matches("CHALLENGES")
    assert not probe.matches("Respawn in 3 OPERATOR")


def test_centred_death_text_is_not_a_loading_screen():
    from aimtrainer_overlay.config import DEFAULT_CONFIG

    probe = vision.Probe.from_config(DEFAULT_CONFIG["detection"]["loading"], None)
    frame = np.random.default_rng(2).integers(30, 100, size=(1080, 1920, 3), dtype=np.uint8)
    # Two centred lines with plenty of words, like a death / respawn message.
    for y, text in ((925, "Killed by 343 BF Scrub with the Commando"),
                    (975, "Press button to respawn when you are ready")):
        (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.9, 2)
        cv2.putText(frame, text, ((1920 - tw) // 2, y), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (240, 240, 240), 2)
    assert not probe.check(frame)
    assert probe.check(_loading_frame())


def test_tip_text_on_a_bright_frame_is_not_a_loading_screen():
    """The tip-text check alone fired during gameplay: the colour check stops it."""
    from aimtrainer_overlay.config import DEFAULT_CONFIG

    probe = vision.Probe.from_config(DEFAULT_CONFIG["detection"]["loading"], None)
    frame = _loading_frame()
    sky = np.full_like(frame, (200, 160, 120))  # bright blue sky, like a map
    mixed = cv2.addWeighted(frame, 0.4, sky, 0.6, 0)
    assert not probe.check(mixed)
    assert vision.ColorProbe([0, 0, 1, 1]).check(_loading_frame())
