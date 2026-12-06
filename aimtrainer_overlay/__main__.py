"""Command line entry point: ``python -m aimtrainer_overlay [command]``."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from .config import load_config


def main() -> None:
    parser = argparse.ArgumentParser(prog="aimtrainer_overlay", description=__doc__)
    parser.add_argument("--config", default=os.environ.get("AIMTRAINER_CONFIG", "config.json"),
                        help="config file (default: config.json, or $AIMTRAINER_CONFIG)")
    parser.add_argument("--debug", action="store_true", help="log every OCR result")
    sub = parser.add_subparsers(dest="command")

    run_p = sub.add_parser("run", help="start the overlay (default)")
    run_p.add_argument("--no-watch", action="store_true",
                       help="do not read the screen (control the run by hand)")

    cal = sub.add_parser("calibrate", help="select screen regions")
    cal.add_argument("--image", help="use a screenshot file instead of grabbing the screen")
    cal.add_argument("--delay", type=float, default=5, help="seconds before the screenshot")
    cal.add_argument("--only", nargs="+", choices=["killfeed", "score", "in_game", "end"])

    sub.add_parser("obs-sources", help="list OBS sources and check which one shows the game")

    rep = sub.add_parser("replay", help="run the detection on a recorded video")
    rep.add_argument("video")
    rep.add_argument("--fps", type=float, default=6, help="frames per second to read (default 6)")
    rep.add_argument("--start", type=float, default=0, help="start at this many seconds")
    rep.add_argument("--verbose", action="store_true", help="print every killfeed reading")

    test = sub.add_parser("test", help="run detection on a screenshot and print the results")
    test.add_argument("image")

    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    # The Docker image listens on all interfaces: AIMTRAINER_HOST=0.0.0.0.
    if os.environ.get("AIMTRAINER_HOST"):
        cfg["server"]["host"] = os.environ["AIMTRAINER_HOST"]
    if os.environ.get("AIMTRAINER_PORT"):
        cfg["server"]["port"] = int(os.environ["AIMTRAINER_PORT"])
    if cfg["capture"].get("tesseract_cmd"):
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = cfg["capture"]["tesseract_cmd"]

    if args.command == "obs-sources":
        _obs_sources(cfg)
        return

    if args.command in ("calibrate", "test"):
        from .app import setup_ocr

        problem = setup_ocr(cfg)
        if problem:
            raise SystemExit(problem)

    if args.command == "calibrate":
        from .calibrate import calibrate

        calibrate(cfg, Path(args.config), args.image, args.delay, args.only)
    elif args.command == "replay":
        from .app import replay

        replay(cfg, args.video, fps=args.fps, start=args.start, verbose=args.verbose)
    elif args.command == "test":
        _test_image(cfg, Path(args.config), args.image)
    else:
        if not cfg.get("gamertag"):
            print("Warning: 'gamertag' is not set in config.json; killfeed kills cannot be recognised.")
        from .app import serve

        serve(cfg, debug=args.debug, watch=not getattr(args, "no_watch", False))


def _obs_sources(cfg: dict) -> None:
    from .capture import ObsError, ObsGrabber, list_obs_sources

    obs = cfg["capture"].get("obs") or {}
    grabber = ObsGrabber(host=obs.get("host", "127.0.0.1"), port=int(obs.get("port", 4455)),
                         password=obs.get("password", ""), source="-")
    try:
        sources = list_obs_sources(grabber)
    except ObsError as exc:
        raise SystemExit(str(exc))
    finally:
        grabber.close()

    current = obs.get("source")
    print("OBS sources (capture sources are checked with a test screenshot):\n")
    for src in sources:
        mark = "->" if src["name"] == current else "  "
        line = f"{mark} {src['name']!r:40} {src['kind']}"
        if src["capture"]:
            if src["error"]:
                line += f"   ERROR: {src['error']}"
            elif src["brightness"] is not None and src["brightness"] < 3:
                line += "   black image (not capturing / hidden?)"
            else:
                line += "   OK, shows a picture"
        print(line)
    names = [s["name"] for s in sources]
    print()
    if current and current not in names:
        print(f"capture.obs.source = {current!r} does not exist in OBS.")
    elif not current:
        print("capture.obs.source is not set.")
    good = [s["name"] for s in sources if s["capture"] and not s["error"]
            and (s["brightness"] or 0) >= 3]
    if good and good[0] != current:
        print('Put the game capture source in config.json, e.g.:\n'
              f'  "capture": {{"backend": "obs", "obs": {{"source": "{good[0]}"}}}}')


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
