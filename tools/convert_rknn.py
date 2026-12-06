"""Convert the PaddleOCR ONNX models to RKNN for the RK3588 NPU (NanoPi R6C etc.).

Needs rknn-toolkit2 (x86_64 or aarch64 Linux); the Dockerfile runs this in a
build stage. The models are built in float16 (no quantisation) with fixed
input sizes, and the input normalisation is built in, so the runtime feeds
plain uint8 RGB images.

Usage:  python tools/convert_rknn.py [--dir models] [--target rk3588]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aimtrainer_overlay.ocr import (  # noqa: E402
    DET_MEAN, DET_SHAPE, DET_STD, REC_MEAN, REC_SHAPE, REC_STD,
)


def convert(onnx: Path, out: Path, shape: tuple[int, int], mean, std, target: str) -> None:
    from rknn.api import RKNN

    rknn = RKNN(verbose=False)
    rknn.config(mean_values=[[m * 255 for m in mean]], std_values=[[s * 255 for s in std]],
                target_platform=target)
    if rknn.load_onnx(model=str(onnx), inputs=["x"], input_size_list=[[1, 3, *shape]]) != 0:
        raise SystemExit(f"load_onnx failed: {onnx}")
    if rknn.build(do_quantization=False) != 0:
        raise SystemExit(f"build failed: {onnx}")
    if rknn.export_rknn(str(out)) != 0:
        raise SystemExit(f"export failed: {out}")
    rknn.release()
    print(f"{onnx.name} -> {out.name}  input 1x3x{shape[0]}x{shape[1]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", default=str(Path(__file__).resolve().parent.parent / "models"))
    parser.add_argument("--target", default="rk3588")
    args = parser.parse_args()
    d = Path(args.dir)
    convert(d / "det.onnx", d / "det.rknn", DET_SHAPE, DET_MEAN, DET_STD, args.target)
    convert(d / "rec.onnx", d / "rec.rknn", REC_SHAPE, REC_MEAN, REC_STD, args.target)


if __name__ == "__main__":
    main()
