"""OCR engines: Tesseract, or PaddleOCR (PP-OCR) models on CPU or a Rockchip NPU.

PaddleOCR is two small neural networks: a *detector* that finds text boxes
and a *recogniser* that reads one box. They run with onnxruntime on any CPU,
or on the RK3588 NPU (e.g. NanoPi R6C) with rknn-toolkit-lite2 when the
models have been converted to ``.rknn`` (``tools/convert_rknn.py``).

All engines return :class:`~aimtrainer_overlay.killfeed.OcrLine` lists, so the
rest of the program does not care which one is used.
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path
from typing import Any, Optional, Sequence

import cv2
import numpy as np

from .killfeed import OcrLine

logger = logging.getLogger(__name__)

DET_SHAPE = (480, 960)  # H, W: fixed, so one compiled NPU model fits all regions
REC_SHAPE = (48, 320)  # H, W
DET_MEAN, DET_STD = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)  # RGB, 0..1
REC_MEAN, REC_STD = (0.5, 0.5, 0.5), (0.5, 0.5, 0.5)

DEFAULT_MODEL_DIR = Path(__file__).resolve().parent.parent / "models"


# ---------------------------------------------------------------------------
# Runtimes: run a model on uint8 RGB NHWC images
# ---------------------------------------------------------------------------

_RUN_LOCK = threading.Lock()  # one model run at a time (the NPU runtime is not thread-safe)


GPU_PROVIDERS = ("CUDAExecutionProvider", "DmlExecutionProvider")  # NVIDIA, DirectML (Windows)


def gpu_providers() -> list[str]:
    """GPU backends of the installed onnxruntime (onnxruntime-gpu / -directml)."""
    try:
        import onnxruntime as ort
    except ImportError:
        return []
    return [p for p in GPU_PROVIDERS if p in ort.get_available_providers()]


class OnnxRunner:
    def __init__(self, path: Path, mean: Sequence[float], std: Sequence[float],
                 threads: int = 0, gpu: bool = False) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        providers = ["CPUExecutionProvider"]
        if gpu:
            if hasattr(ort, "preload_dlls"):
                try:  # CUDA / cuDNN installed as pip packages (onnxruntime-gpu[cuda,cudnn])
                    ort.preload_dlls()
                except Exception:
                    pass
            providers = gpu_providers()[:1] + providers
        self.session = ort.InferenceSession(str(path), opts, providers=providers)
        # onnxruntime falls back to the CPU when the GPU libraries are missing.
        self.on_gpu = any(p in GPU_PROVIDERS for p in self.session.get_providers())
        self.input = self.session.get_inputs()[0].name
        self.mean = np.array(mean, np.float32) * 255
        self.std = np.array(std, np.float32) * 255
        self.batch = True

    def metadata(self) -> dict[str, str]:
        return dict(self.session.get_modelmeta().custom_metadata_map)

    def run(self, images: np.ndarray) -> np.ndarray:
        x = (images.astype(np.float32) - self.mean) / self.std
        with _RUN_LOCK:
            return self.session.run(None, {self.input: x.transpose(0, 3, 1, 2)})[0]


class RknnRunner:
    """A model on the Rockchip NPU. Normalisation is built into the model."""

    def __init__(self, path: Path, core: str = "auto") -> None:
        from rknnlite.api import RKNNLite

        self.rknn = RKNNLite(verbose=False)
        if self.rknn.load_rknn(str(path)) != 0:
            raise RuntimeError(f"Could not load {path}")
        cores = {"auto": RKNNLite.NPU_CORE_AUTO, "0": RKNNLite.NPU_CORE_0,
                 "1": RKNNLite.NPU_CORE_1, "2": RKNNLite.NPU_CORE_2}
        if self.rknn.init_runtime(core_mask=cores.get(str(core), RKNNLite.NPU_CORE_AUTO)) != 0:
            raise RuntimeError("Could not start the NPU runtime (is /dev/dri or /dev/rknpu "
                               "available in the container?)")
        self.batch = False

    def run(self, images: np.ndarray) -> np.ndarray:
        with _RUN_LOCK:
            outs = [self.rknn.inference(inputs=[img[None]], data_format=["nhwc"])[0]
                    for img in images]
        return np.concatenate(outs, axis=0)


def npu_available() -> bool:
    """rknn-toolkit-lite2 is installed (the runtime itself reports a missing NPU)."""
    try:
        import rknnlite.api  # noqa: F401
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------------
# Engines
# ---------------------------------------------------------------------------

class OcrEngine:
    name = "?"

    def lines(self, img: np.ndarray, threshold: int = 170) -> list[OcrLine]:
        raise NotImplementedError

    def text(self, img: np.ndarray, threshold: int = 170) -> str:
        return "\n".join(l.text for l in self.lines(img, threshold))

    def number(self, img: np.ndarray, threshold: int = 170) -> Optional[int]:
        raise NotImplementedError


class TesseractEngine(OcrEngine):
    name = "tesseract"

    def lines(self, img, threshold=170):
        from . import vision

        return vision.tesseract_lines(img, threshold)

    def text(self, img, threshold=170):
        from . import vision

        return vision.tesseract_text(img, threshold)

    def number(self, img, threshold=170):
        from . import vision

        return vision.tesseract_number(img, threshold)


def _ctc_decode(probs: np.ndarray, chars: list[str]) -> tuple[str, float]:
    idx = probs.argmax(-1)
    conf = probs.max(-1)
    out, scores, prev = [], [], 0
    for i, c in zip(idx, conf):
        if i != prev and i != 0 and i < len(chars):
            out.append(chars[i])
            scores.append(float(c))
        prev = i
    return "".join(out), (float(np.mean(scores)) if scores else 0.0)


class PaddleEngine(OcrEngine):
    """PP-OCR text detection + recognition."""

    name = "paddle"

    # Tunables (found on real Halo Infinite footage).
    box_threshold = 0.6   # mean detector score inside a text box
    unclip_x = 0.6        # box growth sideways, in box heights
    unclip_y = 0.3        # box growth up and down, in box heights

    def __init__(self, det, rec, chars: list[str], min_score: float = 0.3) -> None:
        self.det = det
        self.rec = rec
        self.chars = chars
        self.min_score = min_score
        self.runtime = "npu" if isinstance(det, RknnRunner) else "cpu"  # set again by load()

    @classmethod
    def load(cls, model_dir: Optional[Path] = None, runtime: str = "auto",
             threads: int = 0) -> "PaddleEngine":
        model_dir = Path(model_dir or DEFAULT_MODEL_DIR)
        det_onnx, rec_onnx = model_dir / "det.onnx", model_dir / "rec.onnx"
        det_rknn, rec_rknn = model_dir / "det.rknn", model_dir / "rec.rknn"
        if not rec_onnx.exists():
            raise FileNotFoundError(
                f"PaddleOCR models not found in {model_dir}. Run: python tools/fetch_models.py")
        chars = load_charset(model_dir, rec_onnx)
        use_npu = runtime == "npu" or (runtime == "auto" and det_rknn.exists()
                                       and rec_rknn.exists() and npu_available())
        if use_npu:
            try:
                engine = cls(RknnRunner(det_rknn), RknnRunner(rec_rknn), chars)
                logger.info("OCR: PaddleOCR on the NPU")
                return engine
            except Exception as exc:
                if runtime == "npu":
                    raise
                logger.warning("NPU not usable (%s); trying the GPU / CPU", exc)
        want_gpu = runtime in ("gpu", "cuda") or (runtime == "auto" and bool(gpu_providers()))
        if runtime in ("gpu", "cuda") and not gpu_providers():
            raise RuntimeError("ocr.runtime is 'gpu' but onnxruntime has no GPU support: "
                               "pip install onnxruntime-gpu[cuda,cudnn]")
        det = OnnxRunner(det_onnx, DET_MEAN, DET_STD, threads, gpu=want_gpu)
        rec = OnnxRunner(rec_onnx, REC_MEAN, REC_STD, threads, gpu=want_gpu)
        engine = cls(det, rec, chars)
        if want_gpu and not (det.on_gpu and rec.on_gpu):
            if runtime in ("gpu", "cuda"):
                raise RuntimeError("The GPU could not be used (CUDA / cuDNN libraries missing?): "
                                   "pip install onnxruntime-gpu[cuda,cudnn]")
            logger.warning("GPU not usable (CUDA / cuDNN libraries missing?); using the CPU")
        engine.runtime = "gpu" if det.on_gpu and rec.on_gpu else "cpu"
        logger.info("OCR: PaddleOCR on the %s (onnxruntime)", engine.runtime.upper())
        return engine

    # -- detection -----------------------------------------------------------

    def detect(self, img: np.ndarray) -> list[tuple[int, int, int, int]]:
        """Text boxes ``(x0, y0, x1, y1)`` in *img* pixels."""
        h, w = img.shape[:2]
        dh, dw = DET_SHAPE
        scale = min(dw / w, dh / h)
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        canvas = np.zeros((dh, dw, 3), np.uint8)
        canvas[:nh, :nw] = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), (nw, nh))
        prob = self.det.run(canvas[None])[0, 0][:nh, :nw]
        mask = (prob > 0.3).astype(np.uint8)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        boxes = []
        for i in range(1, n):
            x, y, bw, bh, area = stats[i]
            if area < 12 or bh < 3:
                continue
            if float(prob[labels == i].mean()) < self.box_threshold:
                continue
            # DB boxes are shrunk text cores: grow them back (unclip).
            ex, ey = bh * self.unclip_x, bh * self.unclip_y
            x0, y0 = (x - ex) / scale, (y - ey) / scale
            x1, y1 = (x + bw + ex) / scale, (y + bh + ey) / scale
            boxes.append((max(0, int(x0)), max(0, int(y0)), min(w, int(x1)), min(h, int(y1))))
        return boxes

    # -- recognition ---------------------------------------------------------

    def _rec_input(self, crop: np.ndarray) -> np.ndarray:
        rh, rw = REC_SHAPE
        h, w = crop.shape[:2]
        nw = min(rw, max(1, int(round(rh * w / max(1, h)))))
        out = np.zeros((rh, rw, 3), np.uint8)
        out[:, :nw] = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB), (nw, rh))
        # Padding must be the normalised zero (grey 127.5 -> 0), like PaddleOCR.
        out[:, nw:] = 127
        return out

    def _pieces(self, crop: np.ndarray) -> list[np.ndarray]:
        """Long boxes are cut into pieces the recogniser can read unsquashed."""
        h, w = crop.shape[:2]
        max_w = int(h * REC_SHAPE[1] / REC_SHAPE[0])
        if w <= max_w:
            return [crop]
        return [crop[:, x:x + max_w] for x in range(0, w, max_w)]

    def recognize(self, crops: Sequence[np.ndarray]) -> list[tuple[str, float]]:
        if not crops:
            return []
        groups = [self._pieces(c) for c in crops]
        flat = [self._rec_input(p) for g in groups for p in g]
        probs = self.rec.run(np.stack(flat))
        decoded = [_ctc_decode(p, self.chars) for p in probs]
        out, i = [], 0
        for g in groups:
            parts = decoded[i:i + len(g)]
            i += len(g)
            out.append(("".join(t for t, _ in parts), min(s for _, s in parts)))
        return out

    # -- engine API ----------------------------------------------------------

    def rows(self, img: np.ndarray) -> list[tuple[int, int, int, int]]:
        """Detected text boxes merged into rows ``(x0, y0, x1, y1)``.

        The killfeed's icons split "killer [icons] victim" into separate
        boxes; the recogniser reads the whole row better than the pieces.
        """
        boxes = sorted(self.detect(img), key=lambda b: (b[1] + b[3]) / 2)
        rows: list[list[int]] = []
        for x0, y0, x1, y1 in boxes:
            cy, bh = (y0 + y1) / 2, y1 - y0
            for row in rows:
                if abs(cy - (row[1] + row[3]) / 2) < max(bh, row[3] - row[1]) * 0.4:
                    row[:] = [min(row[0], x0), min(row[1], y0), max(row[2], x1), max(row[3], y1)]
                    break
            else:
                rows.append([x0, y0, x1, y1])
        return [tuple(r) for r in sorted(rows, key=lambda r: r[1])]

    @staticmethod
    def _tighten(img: np.ndarray, row: tuple[int, int, int, int],
                 threshold: int) -> tuple[int, int, int, int]:
        """Fit the row's height to its bright text (HUD text is white).

        The detector's boxes include part of the coloured bar behind the
        text, which the recogniser reads much worse.
        """
        x0, y0, x1, y1 = row
        gray = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        ys = np.where((gray > threshold).sum(axis=1) >= 2)[0]
        if len(ys) < 3:
            return row
        top, bottom = y0 + int(ys[0]), y0 + int(ys[-1]) + 1
        pad = int((bottom - top) * 0.35)
        return x0, max(0, top - pad), x1, min(img.shape[0], bottom + pad)

    def lines(self, img, threshold=170):
        if img.size == 0:
            return []
        rows = [self._tighten(img, r, threshold) for r in self.rows(img)]
        texts = self.recognize([img[y0:y1, x0:x1] for x0, y0, x1, y1 in rows])
        out = []
        for (x0, y0, x1, y1), (text, score) in zip(rows, texts):
            text = " ".join(text.split())
            if text and score >= self.min_score:
                out.append(OcrLine(text=text, y=(y0 + y1) / 2, left=float(x0), height=float(y1 - y0)))
        return out

    def number(self, img, threshold=170):
        if img.size == 0:
            return None
        h = img.shape[0]
        pad = max(2, h // 4)
        padded = cv2.copyMakeBorder(img, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
        text, score = self.recognize([padded])[0]
        digits = re.sub(r"\D", "", text.replace("O", "0").replace("o", "0"))
        if not digits or score < self.min_score:
            return None
        return int(digits)


def load_charset(model_dir: Path, rec_onnx: Path) -> list[str]:
    """PP-OCR recogniser alphabet: blank, the dictionary, then space."""
    path = model_dir / "rec_chars.txt"
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()
    else:
        import onnxruntime as ort

        meta = ort.InferenceSession(str(rec_onnx), providers=["CPUExecutionProvider"])
        lines = meta.get_modelmeta().custom_metadata_map["character"].splitlines()
    return ["blank"] + lines + [" "]


# ---------------------------------------------------------------------------

_engine: Optional[OcrEngine] = None


def get_engine() -> OcrEngine:
    global _engine
    if _engine is None:
        _engine = TesseractEngine()
    return _engine


def set_engine(engine: OcrEngine) -> None:
    global _engine
    _engine = engine


def engine_from_config(cfg: dict[str, Any], base_dir: Optional[Path] = None) -> OcrEngine:
    """``ocr`` config section -> engine. ``engine``: auto, paddle or tesseract."""
    ocr = cfg.get("ocr") or {}
    kind = (ocr.get("engine") or "auto").lower()
    model_dir = ocr.get("model_dir")
    if model_dir and base_dir and not Path(model_dir).is_absolute():
        model_dir = base_dir / model_dir
    if kind in ("auto", "paddle"):
        try:
            return PaddleEngine.load(Path(model_dir) if model_dir else None,
                                     runtime=(ocr.get("runtime") or "auto").lower(),
                                     threads=int(ocr.get("threads") or 0))
        except Exception as exc:
            if kind == "paddle":
                raise
            logger.info("PaddleOCR not available (%s); using Tesseract", exc)
    if kind not in ("auto", "paddle", "tesseract"):
        raise ValueError(f"Unknown ocr.engine '{kind}' (use auto, paddle or tesseract)")
    return TesseractEngine()
