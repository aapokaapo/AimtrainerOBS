"""PaddleOCR engine (skipped when the models are not downloaded)."""

import cv2
import numpy as np
import pytest

from aimtrainer_overlay import ocr

pytest.importorskip("onnxruntime")
if not (ocr.DEFAULT_MODEL_DIR / "rec.onnx").exists():
    pytest.skip("PaddleOCR models not downloaded (python tools/fetch_models.py)",
                allow_module_level=True)


@pytest.fixture(scope="module")
def engine():
    return ocr.PaddleEngine.load(runtime="cpu")


def _text_image(lines, w=600, h=60, scale=0.9):
    img = np.full((h * len(lines), w, 3), (60, 40, 30), np.uint8)
    for i, t in enumerate(lines):
        cv2.putText(img, t, (10, h * i + 40), cv2.FONT_HERSHEY_SIMPLEX, scale, (245, 245, 245), 2,
                    cv2.LINE_AA)
    return img


def test_reads_lines_top_to_bottom(engine):
    lines = engine.lines(_text_image(["AapoKaapo 343 Marine", "Killed 343 Spartan"]))
    assert len(lines) == 2
    assert "AapoKaapo" in lines[0].text.replace(" ", "")
    assert lines[0].y < lines[1].y


def test_reads_numbers(engine):
    img = np.full((40, 90, 3), 30, np.uint8)
    cv2.putText(img, "47", (15, 32), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (245, 245, 245), 2, cv2.LINE_AA)
    assert engine.number(img) == 47


def test_config_selects_engine():
    assert isinstance(ocr.engine_from_config({"ocr": {"engine": "tesseract"}}), ocr.TesseractEngine)
    assert isinstance(ocr.engine_from_config({"ocr": {"engine": "paddle", "runtime": "cpu"}}),
                      ocr.PaddleEngine)


def test_gpu_runtime_without_gpu_support_fails_clearly(monkeypatch):
    monkeypatch.setattr(ocr, "gpu_providers", lambda: [])
    with pytest.raises(RuntimeError, match="onnxruntime-gpu"):
        ocr.PaddleEngine.load(runtime="gpu")
    assert ocr.PaddleEngine.load(runtime="auto").runtime == "cpu"
