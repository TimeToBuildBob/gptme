"""The web UI's setup offers the model servers that run next to gptme-server."""

from unittest.mock import patch

import pytest

pytest.importorskip(
    "flask", reason="flask not installed, install server extras (-E server)"
)

from gptme.config import get_config, reload_config
from gptme.llm.local_discovery import DiscoveryResult, LocalProviderCandidate

URL = "/api/v2/user/local-models"


def _result(name: str, *models: str, status="up") -> DiscoveryResult:
    return DiscoveryResult(
        candidate=LocalProviderCandidate(
            name=name,
            display_name=name.title(),
            base_url="http://127.0.0.1:11434/v1",
            hint="",
        ),
        status=status,
        reason="",
        models=models,
    )


@pytest.fixture
def running():
    found = [
        _result("ollama", "nomic-embed-text:latest", "qwen3.5:4b"),
        _result("empty", "text-embedding-bge-m3"),
        _result("lmstudio", "x", status="down"),
    ]
    with patch(
        "gptme.llm.local_discovery.discover_local_providers", return_value=found
    ):
        yield


def test_lists_only_running_servers_with_models(client, running):
    assert client.get(URL).get_json() == {
        "servers": [
            {"name": "ollama", "display_name": "Ollama", "models": ["qwen3.5:4b"]}
        ]
    }


def test_saves_provider_and_default_model(client, running):
    response = client.post(URL, json={"provider": "ollama", "model": "qwen3.5:4b"})

    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {
        "status": "ok",
        "model": "ollama/qwen3.5:4b",
        "restart_required": False,
    }
    assert client.get("/api/v2").get_json()["provider_configured"] is True
    reload_config()
    user = get_config().user
    assert user.models.default == "ollama/qwen3.5:4b"
    saved = next(p for p in user.providers if p.name == "ollama")
    assert (saved.base_url, saved.default_model) == (
        "http://127.0.0.1:11434/v1",
        "qwen3.5:4b",
    )


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ([], 400),
        ({"provider": "ollama"}, 400),
        ({"provider": "ollama", "model": "gone"}, 404),
        ({"provider": "lmstudio", "model": "x"}, 404),
    ],
)
def test_refuses_what_is_not_running(client, running, body, status):
    with patch("gptme.server.local_models_api.save_discovered_provider") as save:
        assert client.post(URL, json=body).status_code == status
    save.assert_not_called()


@pytest.mark.parametrize(("instructions", "few"), [("short", True), (None, False)])
def test_new_conversation_fits_a_small_local_model(
    client, monkeypatch, tmp_path, instructions, few
):
    from gptme.config import save_provider_config
    from gptme.config.models import ProviderConfig

    monkeypatch.delenv("TOOL_ALLOWLIST", raising=False)
    entry = ProviderConfig(
        name="small",
        base_url="http://127.0.0.1:1/v1",
        default_model="m",
        instructions=instructions,
    )
    save_provider_config(entry)
    url = f"/api/v2/conversations/small-{tmp_path.name}"
    config = {"chat": {"model": "small/m", "workspace": str(tmp_path)}}
    response = client.put(url, json={"config": config, "messages": []})
    assert response.status_code == 200, response.get_json()

    tools = client.get(f"{url}/config").get_json()["chat"]["tools"]
    assert (set(tools) == {"shell", "save", "patch", "read"}) == few
    system = "\n".join(m["content"] for m in client.get(url).get_json()["log"])
    assert ("## Code Editing Strategy" not in system) == few
