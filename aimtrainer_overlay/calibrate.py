"""Interactive calibration: draw the screen regions the overlay should read.

Takes a screenshot (or loads one) and lets you drag a rectangle for each
region with OpenCV's ROI selector. Press ENTER/SPACE to accept a rectangle,
``c`` or ESC to skip it.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np

from .config import save_config
from .killfeed import KillClassifier

STEPS = {
    "killfeed": "Killfeed: drag around the area where kill messages appear (several lines).",
    "score": "Score (optional): drag tightly around YOUR score number in the HUD.",
    "in_game": "In-game HUD (optional): drag around a HUD element that is always visible "
               "during a match but not in menus (saved as an image).",
    "end": "End screen (optional): drag around the 'VICTORY' / 'GAME OVER' text.",
}


def _grab(monitor: int, delay: float) -> np.ndarray:
    from .vision import ScreenGrabber

    for i in range(int(delay), 0, -1):
        print(f"Taking a screenshot in {i}… switch to the game now.")
        time.sleep(1)
    return ScreenGrabber(monitor).grab()


def _select(frame: np.ndarray, title: str) -> Optional[list[float]]:
    h, w = frame.shape[:2]
    # Fit the window on screen.
    scale = min(1.0, 1600 / w, 900 / h)
    shown = cv2.resize(frame, None, fx=scale, fy=scale) if scale < 1 else frame
    print("\n" + title + "\n  ENTER/SPACE = accept, c/ESC = skip")
    x, y, rw, rh = cv2.selectROI("AimtrainerOBS calibration", shown, showCrosshair=False)
    cv2.destroyAllWindows()
    if rw == 0 or rh == 0:
        print("  skipped")
        return None
    region = [x / scale / w, y / scale / h, rw / scale / w, rh / scale / h]
    return [round(v, 4) for v in region]


def calibrate(cfg: dict[str, Any], config_path: Path, image: Optional[str],
              monitor: int, delay: float, only: Optional[list[str]]) -> None:
    from . import vision

    if image:
        frame = cv2.imread(image)
        if frame is None:
            raise SystemExit(f"Could not read {image}")
    else:
        frame = _grab(monitor, delay)
    base_dir = config_path.resolve().parent
    shots = base_dir / "calibration"
    shots.mkdir(exist_ok=True)
    cv2.imwrite(str(shots / f"screenshot_{int(time.time())}.png"), frame)
    h, w = frame.shape[:2]

    steps = only or list(STEPS)
    for step in steps:
        region = _select(frame, STEPS[step])
        if region is None:
            continue
        if step == "killfeed":
            cfg["killfeed"]["region"] = region
            lines = vision.ocr_lines(vision.crop(frame, region), cfg["killfeed"]["text_threshold"])
            clf = KillClassifier(cfg.get("gamertag", ""), cfg["killfeed"]["kill_verbs"],
                                 cfg["killfeed"]["you_words"], cfg["killfeed"]["name_similarity"])
            print("  OCR read:")
            for line in lines:
                mark = "KILL" if clf.is_player_kill(line.text) else "    "
                print(f"   {mark} {line.text}")
            if not lines:
                print("   (nothing – try a screenshot with kills on screen, or lower text_threshold)")
        elif step == "score":
            cfg["score"] = {"region": region, "text_threshold": 170}
            print("  OCR read:", vision.ocr_number(vision.crop(frame, region)))
        elif step == "in_game":
            tdir = base_dir / "templates"
            tdir.mkdir(exist_ok=True)
            tpath = tdir / f"in_game@{w}x{h}.png"
            gray = cv2.cvtColor(vision.crop(frame, region), cv2.COLOR_BGR2GRAY)
            cv2.imwrite(str(tpath), gray)
            # Search a slightly larger area than the template itself.
            pad = 0.02
            search = [max(0.0, region[0] - pad), max(0.0, region[1] - pad),
                      min(1.0, region[2] + 2 * pad), min(1.0, region[3] + 2 * pad)]
            cfg["detection"]["in_game"] = {
                "type": "template",
                "region": [round(v, 4) for v in search],
                "template": str(tpath.relative_to(base_dir)).replace("\\", "/"),
                "threshold": 0.7,
            }
            print(f"  saved {tpath}")
        elif step == "end":
            end = cfg["detection"].get("end") or {"type": "text", "keywords": ["victory", "game over"]}
            end["type"] = "text"
            end["region"] = region
            cfg["detection"]["end"] = end
            print("  OCR read:", vision.ocr_text(vision.crop(frame, region)).strip())

    save_config(cfg, config_path)
    print(f"\nSaved {config_path}")
