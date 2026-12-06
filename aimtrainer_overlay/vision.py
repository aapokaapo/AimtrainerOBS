"""Screen capture, OCR and the probes that detect match start / end."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Optional, Sequence

import cv2
import numpy as np
import pytesseract

from .killfeed import OcrLine, normalize, similarity
from .ocr import get_engine

logger = logging.getLogger(__name__)

Region = Sequence[float]  # [x, y, w, h] as fractions of the frame


TESSERACT_INSTALL_HELP = """Tesseract OCR is not installed (or not found).
pytesseract is only a wrapper: the 'tesseract' program must be installed separately.
  Fedora:         sudo dnf install tesseract tesseract-langpack-eng
  Ubuntu/Debian:  sudo apt install tesseract-ocr
  Arch:           sudo pacman -S tesseract tesseract-data-eng
  Windows:        https://github.com/UB-Mannheim/tesseract/wiki
                  and set "capture": {"tesseract_cmd": "C:/Program Files/Tesseract-OCR/tesseract.exe"}
Check with:  tesseract --version"""


def tesseract_problem() -> Optional[str]:
    """``None`` if Tesseract works, otherwise a message telling how to fix it."""
    try:
        pytesseract.get_tesseract_version()
    except pytesseract.TesseractNotFoundError:
        return TESSERACT_INSTALL_HELP
    except Exception as exc:  # e.g. broken install
        return f"Tesseract does not run: {exc}\n\n{TESSERACT_INSTALL_HELP}"
    return None


def crop(frame: np.ndarray, region: Region) -> np.ndarray:
    h, w = frame.shape[:2]
    x0 = int(round(region[0] * w))
    y0 = int(round(region[1] * h))
    x1 = int(round((region[0] + region[2]) * w))
    y1 = int(round((region[1] + region[3]) * h))
    return frame[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]


def text_mask(img: np.ndarray, threshold: int = 170, scale: float = 2.0) -> np.ndarray:
    """Bright HUD text -> black text on white, upscaled for Tesseract."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    if scale != 1.0:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    _, mask = cv2.threshold(gray, threshold, 255, cv2.THRESH_BINARY_INV)
    return mask


def tesseract_lines(img: np.ndarray, threshold: int = 170, scale: float = 2.0) -> list[OcrLine]:
    """OCR a block of text and return its lines with their vertical position."""
    mask = text_mask(img, threshold, scale)
    data = pytesseract.image_to_data(
        mask, config="--psm 6", output_type=pytesseract.Output.DICT
    )
    lines: dict[tuple[int, int, int], dict[str, Any]] = {}
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not word or conf < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        entry = lines.setdefault(key, {"words": [], "tops": [], "bottoms": []})
        entry["words"].append((data["left"][i], word))
        entry["tops"].append(data["top"][i])
        entry["bottoms"].append(data["top"][i] + data["height"][i])
    out = []
    for entry in lines.values():
        text = " ".join(w for _, w in sorted(entry["words"]))
        y = (min(entry["tops"]) + max(entry["bottoms"])) / 2 / scale
        left = min(x for x, _ in entry["words"]) / scale
        height = (max(entry["bottoms"]) - min(entry["tops"])) / scale
        out.append(OcrLine(text=text, y=y, left=left, height=height))
    return sorted(out, key=lambda l: l.y)


# The functions below use the configured OCR engine (see ocr.py).

def ocr_lines(img: np.ndarray, threshold: int = 170) -> list[OcrLine]:
    """Lines of text in *img*, top to bottom, with their position."""
    return get_engine().lines(img, threshold)


def ocr_text(img: np.ndarray, threshold: int = 170) -> str:
    return get_engine().text(img, threshold)


def ocr_number(img: np.ndarray, threshold: int = 170) -> Optional[int]:
    return get_engine().number(img, threshold)


def killfeed_lines(frame: np.ndarray, kf: dict) -> list[OcrLine]:
    """OCR the killfeed region.

    Killfeed lines all start at the left edge of the region. Lines starting
    further right are something else, e.g. the "Killed <name>" notification
    next to the crosshair, and are dropped.
    """
    area = crop(frame, kf["region"])
    lines = ocr_lines(area, int(kf.get("text_threshold", 170)))
    max_left = float(kf.get("max_line_left", 0.25)) * area.shape[1]
    return [l for l in lines if l.left <= max_left]


def tesseract_text(img: np.ndarray, threshold: int = 170, scale: float = 2.0) -> str:
    mask = text_mask(img, threshold, scale)
    return pytesseract.image_to_string(mask, config="--psm 6")


def tesseract_number(img: np.ndarray, threshold: int = 170) -> Optional[int]:
    mask = text_mask(img, threshold, 3.0)
    # White border so digits touching the crop edge are still read.
    mask = cv2.copyMakeBorder(mask, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)
    text = pytesseract.image_to_string(
        mask, config="--psm 7 -c tessedit_char_whitelist=0123456789"
    )
    digits = re.sub(r"\D", "", text)
    return int(digits) if digits else None


class Probe:
    """Something that is either visible on screen or not."""

    def check(self, frame: np.ndarray) -> bool:  # pragma: no cover - interface
        raise NotImplementedError

    @staticmethod
    def from_config(cfg: Optional[dict], base_dir: Path) -> Optional["Probe"]:
        if not cfg:
            return None
        kind = cfg.get("type", "text")
        if kind == "text":
            return TextProbe(cfg["region"], cfg.get("keywords", []),
                             cfg.get("threshold", 0.8), cfg.get("text_threshold", 170),
                             match=cfg.get("match", "any"))
        if kind == "text_amount":
            return TextAmountProbe(cfg["region"], cfg.get("min_words", 5),
                                   cfg.get("min_word_length", 3), cfg.get("text_threshold", 170),
                                   min_lines=cfg.get("min_lines", 2),
                                   max_line_left=cfg.get("max_line_left", 0.1))
        if kind == "color":
            return ColorProbe(cfg.get("region", [0, 0, 1, 1]),
                              min_blue_minus_red=cfg.get("min_blue_minus_red", 25),
                              min_blue_fraction=cfg.get("min_blue_fraction", 0.6),
                              brightness=cfg.get("brightness", [30, 60]),
                              max_white_fraction=cfg.get("max_white_fraction", 0.01))
        if kind == "all":
            probes = [Probe.from_config(c, base_dir) for c in cfg.get("probes", [])]
            return AllProbe([p for p in probes if p is not None])
        if kind == "template":
            path = Path(cfg["template"])
            if not path.is_absolute():
                path = base_dir / path
            return TemplateProbe(cfg["region"], path, cfg.get("threshold", 0.7))
        raise ValueError(f"Unknown probe type: {kind}")


class AllProbe(Probe):
    """Fires when every sub-probe fires; cheap probes should come first."""

    def __init__(self, probes: Sequence[Probe]) -> None:
        self.probes = list(probes)

    def check(self, frame: np.ndarray) -> bool:
        return bool(self.probes) and all(p.check(frame) for p in self.probes)


class ColorProbe(Probe):
    """Fires on a dark, blue picture: the space loading screen.

    Halo Infinite shows the same space picture (dark blue nebula) before and
    after every match. Gameplay is far brighter and rarely mostly blue, so
    the colour alone separates the two; it is cheap enough to run on every
    frame.
    """

    def __init__(self, region: Region, min_blue_minus_red: float = 25,
                 min_blue_fraction: float = 0.6, brightness: Sequence[float] = (30, 60),
                 max_white_fraction: float = 0.01) -> None:
        self.region = region
        self.min_blue_minus_red = min_blue_minus_red
        self.min_blue_fraction = min_blue_fraction
        self.brightness = brightness
        self.max_white_fraction = max_white_fraction

    def measure(self, frame: np.ndarray) -> dict[str, float]:
        area = crop(frame, self.region)
        small = cv2.resize(area, (160, 90), interpolation=cv2.INTER_AREA).astype(np.float32)
        b, r = small[..., 0], small[..., 2]
        gray = small.mean(axis=2)
        diff = b - r
        return {
            "blue_minus_red": float(diff.mean()),
            "blue_fraction": float((diff > 15).mean()),
            "brightness": float(gray.mean()),
            "white_fraction": float((gray > 200).mean()),
        }

    def check(self, frame: np.ndarray) -> bool:
        m = self.measure(frame)
        lo, hi = self.brightness
        return (m["blue_minus_red"] >= self.min_blue_minus_red
                and m["blue_fraction"] >= self.min_blue_fraction
                and lo <= m["brightness"] <= hi
                and m["white_fraction"] <= self.max_white_fraction)


class TextProbe(Probe):
    """Fires when the keywords are read in the region.

    ``match="any"``: one keyword is enough; ``"all"``: every keyword must be
    there (much harder to trigger by accident).
    """

    def __init__(self, region: Region, keywords: Sequence[str], threshold: float = 0.8,
                 text_threshold: int = 170, match: str = "any") -> None:
        self.region = region
        self.keywords = [normalize(k) for k in keywords if k]
        self.threshold = threshold
        self.text_threshold = text_threshold
        self.match_all = match == "all"

    def _has(self, squashed: str, kw: str) -> bool:
        kw_sq = kw.replace(" ", "")
        if kw_sq in squashed:
            return True
        # Fuzzy: slide a window of the keyword's length over the text.
        n = len(kw_sq)
        for i in range(0, max(1, len(squashed) - n + 1)):
            if similarity(squashed[i:i + n], kw_sq) >= self.threshold:
                return True
        return False

    def matches(self, text: str) -> bool:
        squashed = normalize(text).replace(" ", "")
        if not squashed or not self.keywords:
            return False
        found = (self._has(squashed, kw) for kw in self.keywords)
        return all(found) if self.match_all else any(found)

    def check(self, frame: np.ndarray) -> bool:
        return self.matches(ocr_text(crop(frame, self.region), self.text_threshold))


class TextAmountProbe(Probe):
    """Fires when the region holds a lot of readable text.

    Used for the loading screen, whose tip text changes every time: there are
    no fixed words to look for, but a whole sentence of text in the lower
    left is something the in-game HUD never shows.
    """

    def __init__(self, region: Region, min_words: int = 5, min_word_length: int = 3,
                 text_threshold: int = 170, min_lines: int = 2,
                 max_line_left: float = 0.1) -> None:
        self.region = region
        self.min_words = min_words
        self.min_word_length = min_word_length
        self.text_threshold = text_threshold
        self.min_lines = min_lines
        self.max_line_left = max_line_left

    def count_words(self, text: str) -> int:
        words = re.findall(r"[A-Za-zÅÄÖåäö]+", text)
        return sum(1 for w in words if len(w) >= self.min_word_length)

    def check(self, frame: np.ndarray) -> bool:
        # The loading tip is a title and a sentence, both left-aligned at the
        # same x. Centred text (death / respawn messages) does not count.
        area = crop(frame, self.region)
        max_left = self.max_line_left * area.shape[1]
        lines = [l for l in ocr_lines(area, self.text_threshold)
                 if l.left <= max_left and self.count_words(l.text) > 0]
        if len(lines) < self.min_lines:
            return False
        return sum(self.count_words(l.text) for l in lines) >= self.min_words


class TemplateProbe(Probe):
    """Fires when a saved image (e.g. a HUD element) is found in the region."""

    def __init__(self, region: Region, template_path: Path, threshold: float = 0.7) -> None:
        self.region = region
        self.threshold = threshold
        template = cv2.imread(str(template_path), cv2.IMREAD_GRAYSCALE)
        if template is None:
            raise FileNotFoundError(f"Template image not found: {template_path}")
        self.template = template
        self._scaled: dict[int, np.ndarray] = {}
        # Size of the frame the template was cut from, from the file name
        # suffix written by the calibration tool ("name@1920x1080.png").
        m = re.search(r"@(\d+)x(\d+)", template_path.stem)
        self.source_height = int(m.group(2)) if m else None

    def _template_for(self, frame_height: int) -> np.ndarray:
        if not self.source_height or self.source_height == frame_height:
            return self.template
        if frame_height not in self._scaled:
            f = frame_height / self.source_height
            self._scaled[frame_height] = cv2.resize(self.template, None, fx=f, fy=f)
        return self._scaled[frame_height]

    def score(self, frame: np.ndarray) -> float:
        area = crop(frame, self.region)
        gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY) if area.ndim == 3 else area
        tpl = self._template_for(frame.shape[0])
        if gray.shape[0] < tpl.shape[0] or gray.shape[1] < tpl.shape[1]:
            return 0.0
        result = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
        return float(result.max())

    def check(self, frame: np.ndarray) -> bool:
        return self.score(frame) >= self.threshold
