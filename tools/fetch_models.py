"""Download the PaddleOCR (PP-OCRv3) models as ONNX into ./models.

The models come from the ``rapidocr_onnxruntime`` package on PyPI
(Apache-2.0), which ships PaddleOCR's models converted to ONNX:

    models/det.onnx        text detector
    models/rec.onnx        text recogniser
    models/rec_chars.txt   recogniser alphabet

Usage:  python tools/fetch_models.py [--dir models]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

PACKAGE, VERSION = "rapidocr_onnxruntime", "1.2.3"
FILES = {
    "det.onnx": "rapidocr_onnxruntime/models/ch_PP-OCRv3_det_infer.onnx",
    "rec.onnx": "rapidocr_onnxruntime/models/ch_PP-OCRv3_rec_infer.onnx",
}


def wheel_url() -> tuple[str, str]:
    with urllib.request.urlopen(f"https://pypi.org/pypi/{PACKAGE}/{VERSION}/json", timeout=60) as r:
        info = json.load(r)
    for f in info["urls"]:
        if f["filename"].endswith(".whl"):
            return f["url"], f["digests"]["sha256"]
    raise SystemExit("No wheel found on PyPI")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", default=str(Path(__file__).resolve().parent.parent / "models"))
    out = Path(parser.parse_args().dir)
    out.mkdir(parents=True, exist_ok=True)
    if all((out / n).exists() for n in (*FILES, "rec_chars.txt")):
        print(f"Models already in {out}")
        return
    url, sha = wheel_url()
    print(f"Downloading {url}")
    with urllib.request.urlopen(url, timeout=300) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != sha:
        raise SystemExit("Checksum mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name, member in FILES.items():
            (out / name).write_bytes(z.read(member))
    import onnxruntime as ort

    sess = ort.InferenceSession(str(out / "rec.onnx"), providers=["CPUExecutionProvider"])
    chars = sess.get_modelmeta().custom_metadata_map["character"]
    (out / "rec_chars.txt").write_text(chars, encoding="utf-8")
    print(f"Saved models to {out}")


if __name__ == "__main__":
    sys.exit(main())
