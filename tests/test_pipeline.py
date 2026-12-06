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

REGION = [0.015, 0.60, 0.33, 0.22]
LIFETIME = 4.0  # seconds a feed entry stays on screen
MAX_LINES = 5


def render(entries, rng):
    """A noisy dark 'game' frame with the killfeed drawn bottom-anchored."""
    frame = rng.integers(20, 90, size=(1080, 1920, 3), dtype=np.uint8)
    x0 = int(REGION[0] * 1920) + 10
    bottom = int((REGION[1] + REGION[3]) * 1080) - 15
    for i, text in enumerate(entries):  # entries[0] = newest
        y = bottom - i * 34
        cv2.putText(frame, text, (x0, y), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (245, 245, 245), 2, cv2.LINE_AA)
    return frame


def test_simulated_match_counts_kills():
    rng = np.random.default_rng(1)
    target = 12
    victims = ["Marine", "Marine", "Grunt", "Marine", "Elite", "Marine"]
    # A kill every 1.1 s, some kills by others mixed in.
    events = []  # (time, text, is_mine)
    t = 1.0
    mine = 0
    while mine < target:
        events.append((t, f"AapoKaapo killed {victims[mine % len(victims)]}", True))
        mine += 1
        if mine % 4 == 0:
            events.append((t + 0.5, "Marine killed Grunt", False))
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
        lines = vision.ocr_lines(vision.crop(frame, REGION))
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
    frame[:] = (60, 35, 15)  # BGR dark blue
    cv2.circle(frame, (int(w * 0.65), int(h * 0.55)), int(h * 0.35), (230, 200, 170), -1)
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
    cv2.putText(game, "AapoKaapo killed Marine", (40, 860), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (245, 245, 245), 2)
    assert not probe.check(game)


def test_full_match_loading_to_post_game():
    """Loading screen -> 5 kills -> post-game screen, with real OCR."""
    from aimtrainer_overlay.app import Overlay
    from aimtrainer_overlay.config import DEFAULT_CONFIG
    import copy

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["gamertag"] = "AapoKaapo"
    cfg["target_kills"] = 5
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
    while t < 12.0:
        if t < 2.0:
            frame = _loading_frame(seed=int(t * 10))
        elif t < 10.0:
            visible = [f"AapoKaapo killed Bot{i}" for i, kt in enumerate(kills_at) if kt <= t < kt + 4]
            frame = render(list(reversed(visible)), rng)
        else:
            frame = post_game()
        lines = vision.ocr_lines(vision.crop(frame, REGION))
        s = Signals(new_kills=len(tracker.update(lines, t)),
                    loading=loading.check(frame), end=end.check(frame))
        overlay.machine.update(s, t)
        t += 0.25

    run = overlay.run
    assert run.state == FINISHED
    assert run.kills == 5
    assert run.started_at == pytest.approx(2.0)
    assert run.elapsed(99) == pytest.approx(8.0)  # 2.0 -> post-game screen at 10.0
