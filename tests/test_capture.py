"""ObsGrabber against a fake obs-websocket v5 server."""

import base64
import json
import threading

import cv2
import numpy as np
import pytest
from websockets.sync.server import serve

from aimtrainer_overlay.capture import (
    ObsError, ObsGrabber, list_obs_sources, make_grabber, obs_auth,
)

PASSWORD = "hunter2"
SALT = "c2FsdA=="
CHALLENGE = "Y2hhbGxlbmdl"


def _image():
    img = np.zeros((90, 160, 3), dtype=np.uint8)
    img[:, :80] = (0, 0, 255)  # left half red (BGR)
    return img


class FakeObs:
    def __init__(self, password=PASSWORD):
        self.password = password
        self.requests = []
        self.connections = 0
        self.server = serve(self.handler, "127.0.0.1", 0)
        self.port = self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def handler(self, ws):
        self.connections += 1
        hello = {"obsWebSocketVersion": "5.5.0", "rpcVersion": 1}
        if self.password:
            hello["authentication"] = {"challenge": CHALLENGE, "salt": SALT}
        ws.send(json.dumps({"op": 0, "d": hello}))
        ident = json.loads(ws.recv())
        assert ident["op"] == 1
        if self.password and ident["d"].get("authentication") != obs_auth(self.password, SALT, CHALLENGE):
            ws.close(4009, "Authentication failed.")
            return
        ws.send(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
        for raw in ws:
            msg = json.loads(raw)["d"]
            self.requests.append(msg)
            rtype, rid = msg["requestType"], msg["requestId"]
            ok = {"result": True, "code": 100}
            if rtype == "GetCurrentProgramScene":
                resp = {"requestType": rtype, "requestId": rid, "requestStatus": ok,
                        "responseData": {"currentProgramSceneName": "Scene"}}
            elif rtype == "GetInputList":
                resp = {"requestType": rtype, "requestId": rid, "requestStatus": ok, "responseData": {
                    "inputs": [
                        {"inputName": "Game", "inputKind": "pipewire-screen-capture-source"},
                        {"inputName": "Mic/Aux", "inputKind": "pulse_input_capture"},
                        {"inputName": "Overlay", "inputKind": "browser_source"},
                    ]}}
            elif rtype == "GetSourceActive":
                resp = {"requestType": rtype, "requestId": rid, "requestStatus": ok,
                        "responseData": {"videoActive": True, "videoShowing": True}}
            elif rtype == "GetSourceScreenshot":
                if msg["requestData"]["sourceName"] not in ("Game", "Scene"):
                    resp = {"requestType": rtype, "requestId": rid, "requestStatus": {
                        "result": False, "code": 600,
                        "comment": "No source was found by the name of `x`."}}
                else:
                    png = cv2.imencode(".png", _image())[1].tobytes()
                    data = "data:image/png;base64," + base64.b64encode(png).decode()
                    resp = {"requestType": rtype, "requestId": rid, "requestStatus": ok,
                            "responseData": {"imageData": data}}
            else:
                resp = {"requestType": rtype, "requestId": rid,
                        "requestStatus": {"result": False, "code": 204}}
            # An unrelated event first, like OBS may send.
            ws.send(json.dumps({"op": 5, "d": {"eventType": "Noise"}}))
            ws.send(json.dumps({"op": 7, "d": resp}))

    def stop(self):
        self.server.shutdown()


@pytest.fixture()
def obs():
    server = FakeObs()
    yield server
    server.stop()


def test_grabs_source_screenshot(obs):
    g = ObsGrabber(port=obs.port, password=PASSWORD, source="Game", image_format="png")
    frame = g.grab()
    assert frame.shape == (90, 160, 3)
    assert tuple(frame[10, 10]) == (0, 0, 255)
    g.grab()
    assert obs.connections == 1  # connection is reused
    assert obs.requests[-1]["requestData"] == {"sourceName": "Game", "imageFormat": "png"}
    g.close()


def test_defaults_to_current_scene(obs):
    g = ObsGrabber(port=obs.port, password=PASSWORD)
    g.grab()
    assert g.source == "Scene"


def test_wrong_password(obs):
    with pytest.raises(ObsError, match="password"):
        ObsGrabber(port=obs.port, password="wrong", source="Game").grab()


def test_missing_password(obs):
    with pytest.raises(ObsError, match="requires a password"):
        ObsGrabber(port=obs.port, source="Game").grab()


def test_unknown_source(obs):
    with pytest.raises(ObsError, match="no source named 'Nope'"):
        ObsGrabber(port=obs.port, password=PASSWORD, source="Nope").grab()


def test_obs_not_running():
    with pytest.raises(ObsError, match="Is OBS running"):
        ObsGrabber(port=1, source="Game", timeout=1).grab()


def test_reconnects_after_obs_restart():
    first = FakeObs(password="")
    g = ObsGrabber(port=first.port, source="Game")
    g.grab()
    first.stop()
    with pytest.raises(ObsError):
        g.grab()
    assert g._ws is None  # will reconnect on the next grab


def test_auto_backend(monkeypatch):
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    assert isinstance(make_grabber({"backend": "auto", "obs": {"source": "Game"}}), ObsGrabber)
    with pytest.raises(ValueError):
        make_grabber({"backend": "nope"})


def test_list_obs_sources(obs):
    g = ObsGrabber(port=obs.port, password=PASSWORD, source="-")
    sources = {s["name"]: s for s in list_obs_sources(g)}
    assert sources["Game"]["capture"] and sources["Game"]["brightness"] > 3
    assert sources["Game"]["error"] is None
    assert not sources["Overlay"]["capture"]
    assert not sources["Mic/Aux"]["capture"]  # audio, although its kind says "capture"
