"""Command line entry point: ``python -m aimtrainer_overlay [command]``."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .config import load_config


def main() -> None:
    parser = argparse.ArgumentParser(prog="aimtrainer_overlay", description=__doc__)
    parser.add_argument("--config", default="config.json", help="config file (default: config.json)")
    parser.add_argument("--debug", action="store_true", help="log every OCR result")
    sub = parser.add_subparsers(dest="command")

    run_p = sub.add_parser("run", help="start the overlay (default)")
    run_p.add_argument("--no-watch", action="store_true",
                       help="do not read the screen (control the run by hand)")

    cal = sub.add_parser("calibrate", help="select screen regions")
    cal.add_argument("--image", help="use a screenshot file instead of grabbing the screen")
    cal.add_argument("--delay", type=float, default=5, help="seconds before the screenshot")
    cal.add_argument("--only", nargs="+", choices=["killfeed", "score", "in_game", "end"])

    test = sub.add_parser("test", help="run detection on a screenshot and print the results")
    test.add_argument("image")

    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if cfg["capture"].get("tesseract_cmd"):
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = cfg["capture"]["tesseract_cmd"]

    if not (args.command == "run" and args.no_watch):
        from .vision import tesseract_problem

        problem = tesseract_problem()
        if problem:
            if args.command in ("calibrate", "test"):
                raise SystemExit(problem)
            print("\n" + problem + "\n\nStarting without screen reading; the overlay and "
                  "control panel still work.\n")

    if args.command == "calibrate":
        from .calibrate import calibrate

        calibrate(cfg, Path(args.config), args.image, int(cfg["capture"]["monitor"]),
                  args.delay, args.only)
    elif args.command == "test":
        _test_image(cfg, Path(args.config), args.image)
    else:
        if not cfg.get("gamertag"):
            print("Warning: 'gamertag' is not set in config.json; killfeed kills cannot be recognised.")
        from .app import serve

        serve(cfg, debug=args.debug, watch=not getattr(args, "no_watch", False))


def _test_image(cfg: dict, config_path: Path, image: str) -> None:
    import cv2

    from . import vision
    from .killfeed import KillClassifier

    frame = cv2.imread(image)
    if frame is None:
        raise SystemExit(f"Could not read {image}")
    kf = cfg["killfeed"]
    clf = KillClassifier(cfg.get("gamertag", ""), kf["name_similarity"])
    print("Killfeed:")
    for line in vision.killfeed_lines(frame, kf):
        print(f"  {'KILL' if clf.is_player_kill(line.text) else '    '} y={line.y:6.1f}  {line.text}")
    base = config_path.resolve().parent
    for name in ("loading", "in_game", "start", "end"):
        probe = vision.Probe.from_config(cfg["detection"].get(name), base)
        if probe is not None:
            print(f"{name}: {probe.check(frame)}")
    if cfg.get("score"):
        print("score:", vision.ocr_number(vision.crop(frame, cfg["score"]["region"])))


if __name__ == "__main__":
    main()
