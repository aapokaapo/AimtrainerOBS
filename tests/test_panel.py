"""Control panel API (settings, regions, auth) without a screen."""

import asyncio
import base64
import json

from aiohttp.test_utils import TestClient, TestServer

from aimtrainer_overlay.app import Overlay, build_app
from aimtrainer_overlay.config import load_config
from aimtrainer_overlay.panel import MASK, Panel


def _client(tmp_path, user=None):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(user or {}))
    overlay = Overlay(load_config(path))
    panel = Panel(overlay, path, watch=False)
    return TestClient(TestServer(build_app(overlay, panel))), path, overlay


def run(coro):
    return asyncio.run(coro)


def test_settings_roundtrip_keeps_masked_password(tmp_path):
    async def go():
        client, path, overlay = _client(tmp_path, {"capture": {"obs": {"password": "secret"}}})
        async with client:
            body = await (await client.get("/api/config")).json()
            assert body["config"]["capture"]["obs"]["password"] == MASK
            r = await client.put("/api/config", json={
                "gamertag": "AapoKaapo", "target_kills": 50,
                "capture": {"obs": {"host": "192.168.1.20", "password": MASK}},
                "detection": {"end_offset_seconds": "5.0"}})
            assert r.status == 200
        saved = json.loads(path.read_text())
        assert saved["gamertag"] == "AapoKaapo"
        assert saved["capture"]["obs"] == {"password": "secret", "host": "192.168.1.20"}
        assert saved["detection"]["end_offset_seconds"] == 5.0
        assert "killfeed" not in saved          # defaults are not written to the file
        assert overlay.run.target_kills == 50
        assert overlay.machine.end_offset == 5.0
    run(go())


def test_bad_settings_are_rejected(tmp_path):
    async def go():
        client, path, _ = _client(tmp_path)
        async with client:
            r = await client.put("/api/config", json={"target_kills": "lots"})
            assert r.status == 400
            r = await client.put("/api/regions", json={"killfeed": [0.5, 0.5, 0.9, 0.1]})
            assert r.status == 400          # goes past the right edge
    run(go())


def test_regions_are_saved(tmp_path):
    async def go():
        client, path, overlay = _client(tmp_path)
        async with client:
            r = await client.put("/api/regions", json={
                "killfeed": [0.01, 0.4, 0.3, 0.2], "loading_text": [0.1, 0.8, 0.7, 0.1]})
            assert r.status == 200
            regions = (await r.json())["regions"]
        assert regions["killfeed"] == [0.01, 0.4, 0.3, 0.2]
        assert regions["loading_text"] == [0.1, 0.8, 0.7, 0.1]
        loading = overlay.cfg["detection"]["loading"]
        assert loading["probes"][0]["type"] == "color"      # rest of the probe kept
    run(go())


def test_control_password(tmp_path):
    async def go():
        client, _, _ = _client(tmp_path, {"server": {"control_password": "pw"}})
        async with client:
            assert (await client.get("/")).status == 200            # overlay stays open for OBS
            assert (await client.get("/state")).status == 200
            assert (await client.get("/control")).status == 401
            assert (await client.get("/api/config")).status == 401
            auth = {"Authorization": "Basic " + base64.b64encode(b"x:pw").decode()}
            assert (await client.get("/control", headers=auth)).status == 200
            body = await (await client.get("/api/config", headers=auth)).json()
            assert body["config"]["server"]["control_password"] == MASK
    run(go())


def test_frame_and_inspect_without_frames(tmp_path):
    async def go():
        client, _, _ = _client(tmp_path)
        async with client:
            assert (await client.get("/api/frame.jpg")).status == 204
            assert "error" in await (await client.get("/api/inspect")).json()
    run(go())


def test_compare_against_another_player(tmp_path):
    """The WR chip can race any player instead of the leaderboard #1."""
    from aiohttp import web

    from aimtrainer_overlay.app import fetch_references

    seen = []

    async def best(request):
        seen.append(request.path)
        tag = request.match_info.get("tag", "TopGuy")
        return web.json_response({"gamertag": tag, "best": {"duration_seconds": 240.0, "kills": 100}})

    async def board(_):
        return web.json_response([{"rank": 1, "gamertag": "TopGuy", "duration_seconds": 200.0},
                                  {"rank": 7, "gamertag": "Friend", "duration_seconds": 240.0}])

    site = web.Application()
    site.router.add_get("/api/records/best", best)
    site.router.add_get("/api/players/{tag}/best", best)
    site.router.add_get("/api/leaderboard", board)

    async def go():
        async with TestServer(site) as srv:
            base = str(srv.make_url("")).rstrip("/")
            client, path, overlay = _client(tmp_path, {"api_base_url": base})
            async with client:
                await fetch_references(overlay)
                assert seen[-1] == "/api/records/best"
                assert overlay.snapshot()["record_label"] == "WR"

                players = (await (await client.get("/api/leaderboard")).json())["players"]
                assert [p["gamertag"] for p in players] == ["TopGuy", "Friend"]

                r = await client.put("/api/config", json={"compare_gamertag": " Friend "})
                assert r.status == 200
                await fetch_references(overlay)
                assert seen[-1] == "/api/players/Friend/best"
                snap = overlay.snapshot()
                assert snap["record_label"] == "Friend"
                assert snap["record"]["gamertag"] == "Friend"
            assert json.loads(path.read_text())["compare_gamertag"] == "Friend"
    run(go())
