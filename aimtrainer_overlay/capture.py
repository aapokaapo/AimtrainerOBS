"""Where frames come from: the screen (mss, X11/Windows) or OBS itself.

On Wayland an ordinary program cannot read the screen. OBS already captures
the game through PipeWire, and its built-in WebSocket server (OBS 28+) can
return a screenshot of any source, so on Wayland frames are read from OBS.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import uuid
from contextlib import ExitStack
from typing import Any, Optional

import cv2
import numpy as np

logger = logging.getLogger(__name__)


class ScreenGrabber:
    """Grabs a monitor with mss and returns BGR frames."""

    def __init__(self, monitor: int = 1) -> None:
        import mss  # imported lazily so tests do not need a display

        self._sct = mss.mss()
        monitors = self._sct.monitors
        if monitor >= len(monitors):
            raise ValueError(f"Monitor {monitor} not found (have {len(monitors) - 1}).")
        self.monitor = monitors[monitor]

    def grab(self) -> np.ndarray:
        shot = np.asarray(self._sct.grab(self.monitor))
        return cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)

    def close(self) -> None:
        self._sct.close()


class ObsError(RuntimeError):
    pass


def obs_auth(password: str, salt: str, challenge: str) -> str:
    """obs-websocket v5 authentication string."""
    secret = base64.b64encode(hashlib.sha256((password + salt).encode()).digest()).decode()
    return base64.b64encode(hashlib.sha256((secret + challenge).encode()).digest()).decode()


class ObsGrabber:
    """Reads frames from an OBS source through obs-websocket v5.

    In OBS: Tools -> WebSocket Server Settings -> Enable WebSocket server.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 4455, password: str = "",
                 source: Optional[str] = None, image_format: str = "jpg",
                 timeout: float = 5.0, jpeg_quality: int = 92) -> None:
        self.url = f"ws://{host}:{port}"
        self.password = password or ""
        self.source = source
        self.image_format = image_format
        self.jpeg_quality = jpeg_quality
        self.timeout = timeout
        self._ws = None
        self._stack: Optional[ExitStack] = None

    # -- connection ------------------------------------------------------

    def _connect(self) -> None:
        from websockets.sync.client import connect

        stack = ExitStack()
        try:
            ws = stack.enter_context(connect(self.url, open_timeout=self.timeout, max_size=None,
                                             subprotocols=["obswebsocket.json"]))
        except OSError as exc:
            raise ObsError(
                f"Cannot connect to OBS at {self.url} ({exc}). Is OBS running and "
                "'Tools -> WebSocket Server Settings -> Enable WebSocket server' on?"
            ) from exc
        self._ws, self._stack = ws, stack  # closed by close() on any failure below
        try:
            self._handshake(ws)
        except BaseException:
            self.close()
            raise
        logger.info("Connected to OBS at %s", self.url)
        if not self.source:
            self.source = self.request("GetCurrentProgramScene")["currentProgramSceneName"]
            logger.warning(
                "capture.obs.source is not set: using the current scene '%s'. Set it to your "
                "game/screen capture source so the overlay itself is not read.", self.source)

    def _handshake(self, ws) -> None:
        hello = json.loads(ws.recv(timeout=self.timeout))
        if hello.get("op") != 0:
            raise ObsError(f"Unexpected first message from OBS: {hello}")
        identify: dict[str, Any] = {"rpcVersion": 1, "eventSubscriptions": 0}
        auth = hello["d"].get("authentication")
        if auth:
            if not self.password:
                raise ObsError("OBS WebSocket requires a password: set capture.obs.password "
                               "(OBS: Tools -> WebSocket Server Settings -> Show Connect Info).")
            identify["authentication"] = obs_auth(self.password, auth["salt"], auth["challenge"])
        ws.send(json.dumps({"op": 1, "d": identify}))
        try:
            reply = json.loads(ws.recv(timeout=self.timeout))
        except Exception as exc:
            raise ObsError("OBS closed the connection: wrong WebSocket password?") from exc
        if reply.get("op") != 2:
            raise ObsError(f"OBS did not accept the connection: {reply}")

    def close(self) -> None:
        stack, self._stack, self._ws = self._stack, None, None
        if stack is not None:
            try:
                stack.close()
            except Exception:
                pass

    def request(self, request_type: str, data: Optional[dict] = None) -> dict:
        if self._ws is None:
            self._connect()
        request_id = uuid.uuid4().hex
        msg: dict[str, Any] = {"requestType": request_type, "requestId": request_id}
        if data:
            msg["requestData"] = data
        try:
            self._ws.send(json.dumps({"op": 6, "d": msg}))
            while True:
                reply = json.loads(self._ws.recv(timeout=self.timeout))
                if reply.get("op") == 7 and reply["d"].get("requestId") == request_id:
                    break
        except ObsError:
            raise
        except Exception as exc:
            self.close()  # reconnect on the next call
            raise ObsError(f"Lost connection to OBS: {exc}") from exc
        status = reply["d"].get("requestStatus", {})
        if not status.get("result"):
            raise ObsError(f"OBS {request_type} failed: {status.get('comment') or status}")
        return reply["d"].get("responseData") or {}

    # -- frames ------------------------------------------------------------

    def grab(self) -> np.ndarray:
        if self._ws is None:
            self._connect()  # also resolves the default source
        try:
            req: dict[str, Any] = {"sourceName": self.source, "imageFormat": self.image_format}
            if self.image_format in ("jpg", "jpeg"):
                req["imageCompressionQuality"] = self.jpeg_quality
            data = self.request("GetSourceScreenshot", req)
        except ObsError as exc:
            if "No source was found" in str(exc) or "not found" in str(exc).lower():
                raise ObsError(f"OBS has no source named '{self.source}' (capture.obs.source).") from exc
            raise
        image = data["imageData"]
        b64 = image.split(",", 1)[1] if image.startswith("data:") else image
        buf = np.frombuffer(base64.b64decode(b64), dtype=np.uint8)
        frame = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if frame is None:
            raise ObsError("Could not decode the screenshot from OBS.")
        return frame


def list_obs_sources(grabber: ObsGrabber) -> list[dict[str, Any]]:
    """All OBS inputs, with a test screenshot of each capture source.

    Returns ``{"name", "kind", "capture", "brightness", "error"}``
    dicts; ``capture`` is True for screen/window/game capture inputs.
    """
    if grabber._ws is None:
        grabber._connect()
    inputs = grabber.request("GetInputList").get("inputs", [])
    out = []
    for item in inputs:
        name = item.get("inputName", "")
        kind = item.get("inputKind") or item.get("unversionedInputKind") or ""
        audio = "audio" in kind or kind.startswith(("pulse_", "alsa_", "jack_", "wasapi_", "coreaudio_"))
        info: dict[str, Any] = {
            "name": name, "kind": kind, "brightness": None, "error": None,
            "capture": not audio and ("capture" in kind or kind in ("xcomposite_input", "xshm_input")),
        }
        if info["capture"]:
            try:
                data = grabber.request("GetSourceScreenshot", {
                    "sourceName": name, "imageFormat": "jpg", "imageWidth": 320})
                b64 = data["imageData"].split(",", 1)[-1]
                img = cv2.imdecode(np.frombuffer(base64.b64decode(b64), np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    info["brightness"] = float(img.mean())
            except ObsError as exc:
                info["error"] = str(exc)
        out.append(info)
    return out


def is_wayland() -> bool:
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" or bool(
        os.environ.get("WAYLAND_DISPLAY"))


def make_grabber(cap: dict[str, Any]):
    """Build the frame source from the ``capture`` config section."""
    backend = (cap.get("backend") or "auto").lower()
    if backend == "auto":
        backend = "obs" if is_wayland() else "screen"
        logger.info("Capture backend: %s", backend)
    if backend == "obs":
        obs = cap.get("obs") or {}
        return ObsGrabber(
            host=obs.get("host", "127.0.0.1"),
            port=int(obs.get("port", 4455)),
            password=obs.get("password", ""),
            source=obs.get("source"),
            image_format=obs.get("image_format", "jpg"),
            jpeg_quality=int(obs.get("jpeg_quality", 92)),
        )
    if backend == "screen":
        return ScreenGrabber(int(cap.get("monitor", 1)))
    raise ValueError(f"Unknown capture.backend '{backend}' (use auto, screen or obs)")
