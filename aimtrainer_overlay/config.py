"""Configuration loading.

Regions are given as fractions of the captured monitor: ``[x, y, w, h]`` with
every value between 0 and 1, so one config works at any resolution.
"""

import copy
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_CONFIG: dict[str, Any] = {
    # Your gamertag exactly as it appears in the killfeed.
    "gamertag": "",
    # Leaderboard website; the personal best is fetched from its API.
    "api_base_url": "https://aimtrainer.aapokaapostats.site",
    # Refresh the personal best this often (the website syncs every ~5 min).
    "pb_refresh_seconds": 300,
    # Compare against this player instead of the leaderboard #1 (the "WR"
    # chip and marker). Empty = the current #1.
    "compare_gamertag": "",
    "target_kills": 100,
    # Local web server that OBS loads the overlay from.
    "server": {"host": "127.0.0.1", "port": 8765},
    "capture": {
        # Where frames come from: "screen" (X11 / Windows), "obs" (read the
        # game source from OBS; needed on Wayland) or "auto" (obs on
        # Wayland, otherwise screen).
        "backend": "auto",
        # Monitor for the "screen" backend: 1 = primary monitor.
        "monitor": 1,
        # "obs" backend: OBS -> Tools -> WebSocket Server Settings.
        "obs": {
            "host": "127.0.0.1",
            "port": 4455,
            "password": "",
            # Name of the OBS source that shows the game (e.g. your PipeWire
            # "Screen Capture" or "Window Capture" source). null = the
            # current scene, which also contains the overlay itself.
            "source": None,
            # "jpg" is much lighter for OBS to encode and to send over the
            # network (e.g. to a NanoPi); "png" is lossless.
            "image_format": "jpg",
            "jpeg_quality": 92,
        },
        "fps": 6,
        # Path to tesseract.exe if it is not on PATH (Windows).
        "tesseract_cmd": None,
    },
    # Text recognition. "auto": PaddleOCR if its models are installed
    # (python tools/fetch_models.py), otherwise Tesseract. "paddle" runs on
    # the Rockchip NPU when .rknn models and the NPU are available, or on an
    # NVIDIA GPU with onnxruntime-gpu ("runtime": "auto" / "npu" / "gpu" / "cpu").
    "ocr": {"engine": "auto", "runtime": "auto", "model_dir": None, "threads": 0},
    "killfeed": {
        # Halo Infinite killfeed: left side, newest line at ~61 % of the
        # screen height, growing upwards.
        "region": [0.02, 0.40, 0.31, 0.235],
        # Where new entries appear: "bottom" (older ones pushed up) or "top".
        "newest_at": "bottom",
        # Killfeed lines start at the region's left edge. Lines starting
        # further right than this fraction of the region width are ignored
        # (e.g. the "Killed <name>" notice next to the crosshair).
        "max_line_left": 0.25,
        # Pixel brightness (0-255) above which a pixel is treated as text.
        "text_threshold": 170,
        # Minimum similarity (0-1) between OCR text and your gamertag.
        "name_similarity": 0.75,
        # Seconds an entry may be unreadable before it is treated as gone.
        "grace_seconds": 1.2,
    },
    # Your score in the HUD (bottom centre, left of the match clock). In the
    # Aim Trainer every kill is one point, so this corrects the kill count
    # when killfeed reading misses a kill. null = disabled.
    "score": {"region": [0.42, 0.862, 0.049, 0.033], "text_threshold": 170},
    "detection": {
        # Optional probe that is visible whenever you are in a match (e.g. a
        # HUD element). Without it and the loading probe, the run starts on
        # your first kill.
        "in_game": None,
        # The space loading screen shown before and after every match: a
        # dark blue picture with a tip (title + sentence) in the lower left.
        # The run starts when it disappears and ends when it appears again.
        "loading": {
            "type": "all",
            "probes": [
                {
                    "type": "color",
                    "region": [0, 0, 1, 1],
                    "min_blue_minus_red": 25,
                    "min_blue_fraction": 0.6,
                    "brightness": [30, 60],
                    "max_white_fraction": 0.01,
                },
                {
                    "type": "text_amount",
                    "region": [0.12, 0.82, 0.76, 0.12],
                    "min_words": 5,
                    # Title + sentence, both starting at the region's left edge.
                    "min_lines": 2,
                    "max_line_left": 0.1,
                },
            ],
        },
        # The space screen after a match appears this many seconds after the
        # game's own match timer stops; the run ends this much earlier.
        "end_offset_seconds": 5.4,
        # During a run the space screen must stay this long before it ends
        # the run (the real one lasts ~5 s; this rules out short flashes).
        "end_confirm_seconds": 2.0,
        # Seconds to add to the start (if the match starts a bit after the
        # loading screen disappears).
        "start_delay_seconds": 0.0,
        # Optional probe that fires on a match start banner.
        "start": None,
        # Fallback end: the season's "OPERATION <name>" / "CHALLENGES" screen
        # that follows the space screen after the match.
        "end": {
            "type": "text",
            "region": [0.30, 0.17, 0.40, 0.30],
            "keywords": ["challenges", "operation"],
            # Both words must be read.
            "match": "all",
            "threshold": 0.8,
        },
        # Seconds between the game's match timer stopping and the post-game
        # screen appearing.
        "end_screen_offset_seconds": 11.5,
        # If the run is at most this many kills short when the match ends,
        # assume they were just not read and count the run as complete;
        # otherwise the run was ended early and is shown as aborted.
        "end_missing_kills_tolerance": 3,
        # If no end screen is recognised this long after the target kill,
        # end the run on the target kill.
        "end_fallback_seconds": 30,
        # How long a probe must stay visible before it counts.
        "confirm_seconds": 0.5,
        # Abort a run when the in-game probe is gone this long (menus etc.).
        "lost_timeout_seconds": 20,
        # Abort a run with no kills for this long (used when there is no
        # in-game probe).
        "idle_timeout_seconds": 90,
        # Keep the final result on screen this long after a run ends.
        "result_hold_seconds": 30,
    },
    # Window (seconds) for the "recent" kills/min figure.
    "recent_kpm_window_seconds": 30,
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_user_config(path: str | Path) -> dict[str, Any]:
    """Only the settings written in the file (no defaults)."""
    path = Path(path)
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def load_config(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        logger.warning("Config %s not found, using defaults.", path)
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["_path"] = str(path.resolve())
        return cfg
    user = load_user_config(path)
    cfg = _deep_merge(DEFAULT_CONFIG, user)
    _upgrade(cfg, user)
    cfg["_path"] = str(path.resolve())
    return cfg


def update_config(path: str | Path, patch: dict[str, Any]) -> dict[str, Any]:
    """Merge *patch* into the config file and return the full config.

    Only the user's own settings are stored, so new defaults of later
    versions still apply to everything else.
    """
    path = Path(path)
    user = _deep_merge(load_user_config(path), patch)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_config(user, path)
    return load_config(path)


def _has_color(probe: Any) -> bool:
    if not isinstance(probe, dict):
        return False
    return probe.get("type") == "color" or any(_has_color(p) for p in probe.get("probes", []))


def _upgrade(cfg: dict[str, Any], user: dict[str, Any]) -> None:
    """Fix settings written for older versions."""
    loading = (user.get("detection") or {}).get("loading")
    if isinstance(loading, dict) and not _has_color(loading):
        # Older configs read only the tip text, which also matches death /
        # respawn screens. Add the space screen colour check in front of it.
        own = {k: v for k, v in loading.items() if k != "probes"}
        color = DEFAULT_CONFIG["detection"]["loading"]["probes"][0]
        cfg["detection"]["loading"] = {"type": "all", "probes": [copy.deepcopy(color), own]}
        logger.warning("config: detection.loading has no colour check (old config); added it. "
                       "Remove detection.loading from your config to use the defaults.")
    for old in ("loading_abort_seconds",):
        cfg["detection"].pop(old, None)


def save_config(cfg: dict[str, Any], path: str | Path) -> None:
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    with Path(path).open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
