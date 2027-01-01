from pathlib import Path

import httpx
import pytest

from voice_agent.app import create_app
from voice_agent.config import Config


@pytest.fixture
def config(tmp_path):
    return Config(mode="demo", data_dir=tmp_path, workspace=Path.cwd(), origin="http://testserver")


async def test_favicon_is_available_before_login(config, tmp_path, monkeypatch):
    icon = Path("web/public/favicon.ico").read_bytes()
    dist = tmp_path / "static"
    (dist / "assets").mkdir(parents=True)
    (dist / "favicon.ico").write_bytes(icon)
    monkeypatch.setattr("voice_agent.app.__file__", str(tmp_path / "app.py"))
    app = create_app(config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=config.origin
    ) as client:
        response = await client.get("/favicon.ico")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/vnd.microsoft.icon"
        assert response.content == icon
        assert (await client.get("/api/snapshot")).status_code == 401
        (dist / "favicon.ico").unlink()
        assert (await client.get("/favicon.ico")).status_code == 404


async def test_auth_origin_csrf_and_allowlisted_controls(config):
    app = create_app(config)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=config.origin) as client,
    ):
        assert (await client.get("/api/snapshot")).status_code == 401
        assert (await client.post("/api/session", json={})).status_code == 403
        login = await client.post("/api/session", json={}, headers={"Origin": config.origin})
        assert login.status_code == 200
        assert "HttpOnly" in login.headers["set-cookie"]
        assert "SameSite=strict" in login.headers["set-cookie"]
        csrf = login.json()["csrf"]
        snapshot = (await client.get("/api/snapshot")).json()
        gen = snapshot["generation"]
        body = {"profileId": "demo-reader", "generation": gen}
        assert (
            await client.post("/api/profile", json=body, headers={"Origin": config.origin})
        ).status_code == 403
        assert (
            await client.post(
                "/api/profile",
                json=body,
                headers={"Origin": "https://evil.example", "X-CSRF-Token": csrf},
            )
        ).status_code == 403
        assert (
            await client.get("/api/snapshot", headers={"Host": "evil.example"})
        ).status_code == 403
        client.headers.update({"Origin": config.origin, "X-CSRF-Token": csrf})
        assert (await client.post("/api/profile", json=body)).status_code == 200
        body = {"commandId": "first", "goal": "Review workspace", "generation": gen}
        accepted = await client.post("/api/commands", json=body)
        assert accepted.status_code == 202
        assert accepted.json()["status"] == "recorded"
        assert (await client.post("/api/commands", json=body)).json()[
            "executionId"
        ] == accepted.json()["executionId"]
        assert (
            await client.post(
                "/api/tasks/first/control",
                json={"actionId": "a", "action": "cli/execute", "generation": gen},
            )
        ).status_code == 422
        assert (
            await client.post("/api/rpc", json={"method": "settings/update"})
        ).status_code == 404
        assert (
            await client.post("/api/commands", json={**body, "goal": "changed"})
        ).status_code == 409
        assert (await client.post("/api/offer", json={"sdp": "not-real"})).status_code == 422
        assert (
            await client.post("/api/offer", json={"sdp": "not-real", "type": "offer"})
        ).status_code == 409

        async def oversized():
            yield b" " * 100000
            yield b" " * 100001

        assert (await client.post("/api/offer", content=oversized())).status_code == 413
        assert (await client.post("/api/voice/quiet", json={})).json()["task"] == "unchanged"
        assert len((await client.get("/api/snapshot")).json()["tasks"]) == 1


@pytest.mark.parametrize(
    "provider,key_env", [("mesh", "MESH_API_KEY"), ("openai", "OPENAI_API_KEY")]
)
async def test_real_mode_never_accepts_demo_login_or_leaks_credentials(config, provider, key_env):
    config.mode = "bridge"
    config.token = "test-only-local-token"
    config.deepgram_key = "test-only-deepgram-secret"
    config.llm_provider = provider
    config.llm_key = "test-only-model-secret"
    app = create_app(config)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=config.origin,
            headers={"Origin": config.origin},
        ) as client,
    ):
        assert (await client.post("/api/session", json={})).status_code == 401
        assert (await client.get("/api/session")).json() == {"demo": False}
        assert (await client.post("/api/session", json={"token": config.token})).status_code == 200
        response = await client.get("/api/snapshot")
        assert config.deepgram_key not in response.text
        assert config.llm_key not in response.text
        assert config.token not in response.text
        assert "AGENT_BRIDGE_COMMAND" in response.json()["error"]
        assert response.json()["voiceConfigured"] is True
        assert app.state.controller.error_message(ValueError(config.llm_key)) == "[redacted]"
        config.llm_key = ""
        assert (await client.get("/api/snapshot")).json()["voiceConfigured"] is False
        login = await client.post("/api/session", json={"token": config.token})
        offer = await client.post(
            "/api/offer",
            json={"sdp": "not-real", "type": "offer"},
            headers={"X-CSRF-Token": login.json()["csrf"]},
        )
        assert offer.status_code == 409
        assert key_env in offer.json()["detail"]
