"""Tests for first-start local model discovery, saved keyless providers, and Ollama context errors."""

from __future__ import annotations

import json
import sys
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest
import tomlkit

from gptme.cli.setup import (
    _choose_first_run_auth,
    _setup_local_provider,
    ask_for_api_key,
    set_up_first_provider,
)
from gptme.config import ChatConfig, Config, UserConfig
from gptme.config.models import ProviderConfig
from gptme.config.user import _add_provider_to_doc
from gptme.llm import (
    _waiting_status_message,
    guess_provider_from_config,
    is_context_length_error,
    list_available_providers,
    mark_llm_reply_origin,
)
from gptme.llm.local_discovery import (
    DiscoveryResult,
    LocalProviderCandidate,
    discover_local_providers,
    save_discovered_provider,
)
from gptme.llm.models import ModelMeta, get_model
from gptme.message import Message


def _ollama_result(models: tuple[str, ...] = ("qwen3.5:4b",)) -> DiscoveryResult:
    return DiscoveryResult(
        candidate=LocalProviderCandidate(
            name="ollama",
            display_name="Ollama",
            base_url="http://127.0.0.1:11434/v1",
            hint="ollama serve",
        ),
        status="up",
        reason="ok",
        models=models,
    )


def test_choose_first_run_auth_offers_local_first():
    printed: list[str] = []
    with (
        patch(
            "gptme.cli.setup.console.print",
            side_effect=lambda msg, *a, **kw: printed.append(str(msg)),
        ),
        patch("gptme.cli.setup.Prompt.ask", return_value="1") as mock_ask,
    ):
        choice = _choose_first_run_auth([_ollama_result(("qwen3.5:9b", "llama3.1:8b"))])

    assert choice == "1"
    mock_ask.assert_called_once_with(
        "Connection", choices=["1", "2", "3", "4", "5", "6", "7"], default="1"
    )
    menu = "\n".join(printed)
    assert "1. Ollama (local) — qwen3.5:9b, llama3.1:8b" in menu
    assert "2. ChatGPT Plus/Pro subscription" in menu
    assert "7. Custom OpenAI-compatible provider" in menu


def test_choose_first_run_auth_without_local_unchanged():
    with (
        patch("gptme.cli.setup.console.print"),
        patch("gptme.cli.setup.Prompt.ask", return_value="1") as mock_ask,
    ):
        choice = _choose_first_run_auth([])

    assert choice == "1"
    mock_ask.assert_called_once_with(
        "Connection", choices=["1", "2", "3", "4", "5", "6"], default="1"
    )


def test_setup_local_provider_single_model_persists_without_extra_prompt():
    saved_providers: list[ProviderConfig] = []
    saved_values: list[tuple[str, str]] = []
    cfg = Config(user=UserConfig())

    with (
        patch("gptme.config.get_config", return_value=cfg),
        patch(
            "gptme.config.save_provider_config",
            side_effect=lambda p, local=False: saved_providers.append(p),
        ),
        patch(
            "gptme.cli.setup.set_config_value",
            side_effect=lambda k, v, **kw: saved_values.append((k, v)),
        ),
        patch("gptme.cli.setup.console.print"),
    ):
        selected, key = _setup_local_provider(_ollama_result(("qwen3.5:4b",)))

    assert selected == "ollama"
    assert key == ""
    assert len(saved_providers) == 1
    assert saved_providers[0].name == "ollama"
    assert saved_providers[0].base_url == "http://127.0.0.1:11434/v1"
    assert saved_providers[0].default_model == "qwen3.5:4b"
    assert ("models.default", "ollama/qwen3.5:4b") in saved_values


def test_setup_local_provider_multiple_models_prompts():
    saved_values: list[tuple[str, str]] = []
    cfg = Config(user=UserConfig())

    with (
        patch("gptme.config.get_config", return_value=cfg),
        patch("gptme.config.save_provider_config"),
        patch(
            "gptme.cli.setup.set_config_value",
            side_effect=lambda k, v, **kw: saved_values.append((k, v)),
        ),
        patch("gptme.cli.setup.Prompt.ask", return_value="2"),
        patch("gptme.cli.setup.console.print"),
    ):
        selected, key = _setup_local_provider(
            _ollama_result(("qwen3.5:4b", "llama3.1:8b"))
        )

    assert selected == "ollama"
    assert key == ""
    assert ("models.default", "ollama/llama3.1:8b") in saved_values


def test_ask_for_api_key_dispatches_to_local_provider():
    cfg = Config(user=UserConfig())
    with (
        patch("gptme.cli.setup.get_config", return_value=cfg),
        patch("gptme.cli.setup.running_local_servers", return_value=[_ollama_result()]),
        patch("gptme.cli.setup._choose_first_run_auth", return_value="1"),
        patch(
            "gptme.cli.setup._setup_local_provider",
            return_value=("ollama", ""),
        ) as mock_local,
        patch("gptme.cli.setup.console.print"),
    ):
        result = ask_for_api_key()

    assert result == ("ollama", "")
    mock_local.assert_called_once()


def test_list_and_guess_include_saved_keyless_custom_provider(tmp_path):
    cfg = Config(
        user=UserConfig(
            providers=[
                ProviderConfig(
                    name="ollama",
                    base_url="http://127.0.0.1:11434/v1",
                    default_model="qwen3.5:4b",
                )
            ]
        )
    )
    with (
        patch("gptme.llm.get_config", return_value=cfg),
        patch.object(cfg, "get_env", return_value=None),
        patch("gptme.credentials.list_stored_credentials", return_value=[]),
        patch("gptme.credentials.get_credentials_dir", return_value=tmp_path),
        patch("gptme.llm.Path.home", return_value=tmp_path),
        patch("gptme.llm.get_plugin_api_keys", return_value={}),
        patch("gptme.llm.is_output_json", return_value=True),
    ):
        available = list_available_providers(cfg)
        guessed = guess_provider_from_config()

    assert ("ollama", "config") in available
    assert guessed == "ollama"


@pytest.mark.parametrize(
    ("extra", "env", "listed"),
    [
        ({"api_key_env": "MYGATEWAY_API_KEY"}, {}, False),
        ({"api_key_env": "MYGATEWAY_API_KEY"}, {"MYGATEWAY_API_KEY": "k"}, True),
        ({"api_key": "k", "api_key_env": "MYGATEWAY_API_KEY"}, {}, True),
        ({"default_model": None}, {}, False),
    ],
)
def test_custom_provider_that_cannot_start_is_not_listed(tmp_path, extra, env, listed):
    entry = {
        "name": "mygateway",
        "base_url": "https://gateway.example/v1",
        "default_model": "m",
        **extra,
    }
    cfg = Config(user=UserConfig(providers=[ProviderConfig(**entry)]))
    with (
        patch.object(cfg, "get_env", side_effect=env.get),
        patch("gptme.credentials.list_stored_credentials", return_value=[]),
        patch("gptme.credentials.get_credentials_dir", return_value=tmp_path),
        patch("gptme.llm.Path.home", return_value=tmp_path),
        patch("gptme.llm.get_plugin_api_keys", return_value={}),
    ):
        available = list_available_providers(cfg)

    assert available == ([("mygateway", "config")] if listed else [])


def test_is_context_length_error_recognizes_ollama_400():
    import httpx2
    import openai

    resp = httpx2.Response(
        400,
        request=httpx2.Request("POST", "http://127.0.0.1:11434/v1/chat/completions"),
    )
    err = openai.BadRequestError(
        "Error code: 400 - the prompt is longer than the context length currently available to the model",
        response=resp,
        body={
            "error": {
                "message": "the prompt is longer than the context length currently available to the model"
            }
        },
    )
    mark_llm_reply_origin(err)
    assert is_context_length_error(err) is True


def test_waiting_status_message_for_local_first_turn():
    user_only = [Message("system", "sys"), Message("user", "hi")]
    with_reply = [*user_only, Message("assistant", "hello"), Message("user", "next")]

    assert (
        _waiting_status_message("local/qwen3.5:4b", user_only)
        == "The model is reading gptme's instructions, this happens once..."
    )
    assert _waiting_status_message("local/qwen3.5:4b", with_reply) == "Thinking..."
    assert _waiting_status_message("openai/gpt-4o", user_only) == "Thinking..."


def test_first_start_does_not_ask_which_conversation_to_load(tmp_path, monkeypatch):
    from gptme.cli.main import pick_log

    monkeypatch.setattr("gptme.cli.main.get_logs_dir", lambda: tmp_path)
    monkeypatch.setattr("gptme.logmanager.get_user_conversations", lambda: iter(()))
    # pick is optional, so take the way without it; that one asks with input()
    monkeypatch.setitem(sys.modules, "pick", None)
    with patch("builtins.input", side_effect=AssertionError("asked")):
        assert pick_log().parent == tmp_path


@pytest.mark.parametrize(
    ("base_url", "saved_as", "saved_url", "key"),
    [
        (
            "https://gpu.example/v1",
            "ollama-local-local",
            "http://127.0.0.1:11434/v1",
            None,
        ),
        (
            "http://localhost:11434/v1",
            "ollama",
            "http://localhost:11434/v1",
            "secret",
        ),
    ],
)
def test_saving_a_local_server_keeps_a_key_only_for_the_same_address(
    base_url, saved_as, saved_url, key, monkeypatch
):
    monkeypatch.delenv("GPTME_NO_LOCAL_DISCOVERY", raising=False)
    others = [
        ProviderConfig(name="ollama", base_url=base_url, api_key="secret"),
        ProviderConfig(name="ollama-local", base_url="https://b.example/v1"),
    ]
    cfg = Config(user=UserConfig(providers=others))
    (result,) = discover_local_providers(
        candidates=[_ollama_result().candidate],
        configured=cfg.user.providers,
        fetch=lambda url, timeout: (200, b'{"data": [{"id": "m"}]}'),
    )
    with (
        patch("gptme.config.get_config", return_value=cfg),
        patch("gptme.config.save_provider_config") as save,
    ):
        assert save_discovered_provider(result, "m") == f"{saved_as}/m"

    saved = save.call_args.args[0]
    assert (saved.name, saved.api_key) == (saved_as, key)
    assert saved.base_url == saved_url


@pytest.fixture
def ollama_server():
    """A server that answers /api/show like Ollama; yields (port, answers by model)."""
    answers: dict[str, tuple[int, bytes]] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            model = json.loads(self.rfile.read(size))["model"]
            status, body = answers[model]
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port, answers
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, b'{"capabilities": ["completion", "tools"]}', "tool"),
        (200, b'{"capabilities": ["completion"]}', None),
        (200, b"{}", None),
        (200, b"not json", None),
        (404, b'{"error": "model not found"}', None),
    ],
)
def test_saving_an_ollama_model_records_native_tool_calls(
    ollama_server, status, body, expected
):
    port, answers = ollama_server
    answers["m"] = (status, body)
    result = _ollama_result(("m",))
    result = replace(
        result,
        candidate=replace(result.candidate, base_url=f"http://127.0.0.1:{port}/v1"),
    )
    with (
        patch("gptme.config.get_config", return_value=Config(user=UserConfig())),
        patch("gptme.config.save_provider_config") as save,
    ):
        save_discovered_provider(result, "m")
    assert save.call_args.args[0].tool_format == expected


def test_native_tool_calls_are_for_the_checked_model_only():
    entry = ProviderConfig(
        name="ollama",
        base_url="http://127.0.0.1:11434/v1",
        default_model="qwen3.5:4b",
        tool_format="tool",
    )
    with patch(
        "gptme.llm.models.resolution._get_custom_provider_config",
        side_effect=lambda name: entry if name == "ollama" else None,
    ):
        assert get_model("ollama").default_tool_format == "tool"
        assert get_model("ollama/qwen3.5:4b").default_tool_format == "tool"
        assert get_model("ollama/gemma2:2b").default_tool_format is None


def test_provider_tool_format_is_checked_and_saved():
    with pytest.raises(TypeError, match="tool_format"):
        ProviderConfig(name="a", base_url="http://b", tool_format="native")  # type: ignore[arg-type]
    doc = tomlkit.document()
    _add_provider_to_doc(
        doc, ProviderConfig(name="a", base_url="http://b", tool_format="tool")
    )
    assert tomlkit.dumps(doc).count('tool_format = "tool"') == 1


@pytest.mark.parametrize(
    ("explicit", "expected"), [(None, "tool"), ("markdown", "markdown")]
)
def test_first_start_picks_the_format_of_the_chosen_model(tmp_path, explicit, expected):
    chat = ChatConfig(_logdir=tmp_path, tool_format="markdown")
    chat.save()
    config = Config(user=UserConfig(), chat=chat)
    chosen = ModelMeta(
        "unknown", "ollama/m", context=128_000, default_tool_format="tool"
    )
    with (
        patch("gptme.cli.setup.list_available_providers", return_value=[]),
        patch("gptme.cli.setup.ask_for_api_key", return_value=("ollama", "")) as ask,
        patch("gptme.cli.setup.get_config", return_value=config),
        patch("gptme.cli.setup.get_model", return_value=chosen),
    ):
        set_up_first_provider(config, explicit)
        set_up_first_provider(config, explicit)  # has a model now: asks no more

    ask.assert_called_once_with(require_default_model=True)
    saved = ChatConfig.from_logdir(tmp_path)
    for c in (chat, saved):
        assert (c.model, c.tool_format) == ("ollama/m", expected)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (RuntimeError("ChatGPT sign-in did not finish"), "sign-in did not finish"),
        (EOFError(), "Aborted!"),  # Ctrl+D
        (KeyboardInterrupt(), "Aborted!"),
    ],
)
@pytest.mark.parametrize("picked_old_one", [False, True])
def test_failed_first_setup_leaves_no_empty_conversation(
    tmp_path, monkeypatch, capsys, error, message, picked_old_one
):
    """Runs the real command: a started conversation stays, a new one goes."""
    from gptme.cli import main as cli_main

    monkeypatch.chdir(tmp_path)
    logdir = tmp_path / "conversation"
    logdir.mkdir()
    if picked_old_one:
        (logdir / "conversation.jsonl").write_text("{}\n")
    monkeypatch.setattr(cli_main, "pick_log", lambda: logdir)
    monkeypatch.delenv("PYTEST_CURRENT_TEST")  # it turns the interactive mode off
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    with (
        patch("gptme.cli.setup.set_up_first_provider", side_effect=error) as set_up,
        pytest.raises(SystemExit) as exited,
    ):
        cli_main.main(args=[], prog_name="gptme")
    set_up.assert_called_once()
    assert exited.value.code == 1
    shown = "".join(capsys.readouterr())
    assert message in shown
    assert "Traceback" not in shown
    assert ("Fatal error" in shown) is isinstance(error, RuntimeError)
    assert logdir.exists() is picked_old_one


def test_window_advice_names_the_setting_of_ollama():
    from gptme.tools.autocompact.recovery import _still_too_long, overflow_advice

    error = RuntimeError("longer than the context length currently available")
    with patch("gptme.tools.autocompact.recovery._is_own_server", return_value=True):
        advice = overflow_advice(_still_too_long(error, "local/qwen3.5:4b"))
    assert advice and "OLLAMA_CONTEXT_LENGTH=32768" in advice


class _Ollama(BaseHTTPRequestHandler):
    """Answers the calls that setup makes like Ollama 0.40 does."""

    window, vram, create_status = 4096, 0, 200
    calls: list[tuple[str, dict]] = []

    def _answer(self, status, body):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        running = {
            "name": "qwen3.5:4b",
            "size": 100,
            "size_vram": self.vram,
            "context_length": self.window,
        }
        self._answer(200, {"models": [running]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, body))
        if self.path == "/api/show":
            self._answer(200, {"capabilities": ["completion", "tools"]})
        elif self.path == "/api/create":
            self._answer(self.create_status, {"status": "success"})
        else:
            self._answer(200, {"done": True})

    def log_message(self, format, *args):
        pass


@pytest.mark.parametrize(
    ("window", "vram", "create_status", "model", "context", "instructions"),
    [
        # Ollama's default without a graphics card: a copy with a larger window
        (4096, 0, 200, "qwen3.5:4b-gptme", 16384, "short"),
        # an old or locked-down Ollama can't make one
        (4096, 0, 500, "qwen3.5:4b", 4096, "short"),
        # large enough, but reading the full instructions takes minutes on a CPU
        (32768, 0, 200, "qwen3.5:4b", 32768, "short"),
        (32768, 60, 200, "qwen3.5:4b", 32768, "short"),
        (16384, 100, 200, "qwen3.5:4b", 16384, "short"),
        (32768, 100, 200, "qwen3.5:4b", 32768, None),
    ],
)
def test_ollama_model_gets_a_window_and_instructions_that_fit(
    window, vram, create_status, model, context, instructions
):
    calls: list[tuple[str, dict]] = []
    answers = {"window": window, "vram": vram, "create_status": create_status}
    handler = type("Handler", (_Ollama,), {**answers, "calls": calls})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    result = _ollama_result()
    base_url = f"http://127.0.0.1:{server.server_port}/v1"
    result = replace(result, candidate=replace(result.candidate, base_url=base_url))
    try:
        with (
            patch("gptme.config.get_config", return_value=Config(user=UserConfig())),
            patch("gptme.config.save_provider_config") as save,
        ):
            assert save_discovered_provider(result, "qwen3.5:4b") == f"ollama/{model}"
    finally:
        server.shutdown()
        server.server_close()
    saved = save.call_args.args[0]
    assert (saved.default_model, saved.context) == (model, context)
    assert (saved.instructions, saved.tool_format) == (instructions, "tool")
    created = [body for path, body in calls if path == "/api/create"]
    assert len(created) == (window < 16384)
    if created:
        assert created[0]["from"] == "qwen3.5:4b"
        assert created[0]["parameters"] == {"num_ctx": 16384}


@pytest.fixture
def small_model(monkeypatch):
    entry = ProviderConfig(
        name="ollama",
        base_url="http://127.0.0.1:1/v1",
        default_model="m",
        tool_format="tool",
        context=16384,
        instructions="short",
    )
    monkeypatch.setattr(
        "gptme.llm.models.resolution._get_custom_provider_config",
        lambda name: entry if name == "ollama" else None,
    )


def test_short_instructions_are_for_the_saved_model_only(small_model):
    from gptme.config import ProjectConfig
    from gptme.prompts import default_prompt

    meta = get_model("ollama/m")
    assert (meta.context, meta.short_instructions) == (16384, True)
    other = get_model("ollama/other")
    assert (other.context, other.short_instructions) == (128_000, False)
    assert default_prompt(None, "ollama/m") == "short"
    assert default_prompt(None, "ollama") == "short"
    assert default_prompt(None, "ollama/other") == "full"
    assert default_prompt(None, None) == "full"
    assert default_prompt(ProjectConfig(system="full"), "ollama/m") == "full"


@pytest.mark.parametrize(
    ("model", "allowlist", "tools"),
    [
        ("ollama/m", None, ["shell", "save", "patch", "read"]),
        ("ollama/m", "shell,read", ["shell", "read"]),
        ("ollama/other", None, None),
    ],
)
def test_new_conversation_with_short_instructions_gets_four_tools(
    small_model, tmp_path, monkeypatch, model, allowlist, tools
):
    from gptme.config.cli_setup import setup_config_from_cli

    monkeypatch.delenv("TOOL_ALLOWLIST", raising=False)
    config = setup_config_from_cli(
        workspace=tmp_path,
        logdir=tmp_path / "log",
        model=model,
        tool_allowlist=allowlist,
    )
    assert config.chat
    assert config.chat.tools == tools


@pytest.mark.parametrize(
    "bad", [{"context": 0}, {"context": True}, {"instructions": "x"}]
)
def test_provider_entry_refuses_bad_window_or_instructions(bad):
    with pytest.raises(TypeError):
        ProviderConfig(name="x", base_url="http://127.0.0.1:1/v1", **bad)


def test_provider_entry_keeps_window_and_instructions():
    doc = tomlkit.document()
    entry = ProviderConfig(
        name="x", base_url="http://h/v1", context=16384, instructions="short"
    )
    _add_provider_to_doc(doc, entry)
    assert ProviderConfig(**doc.unwrap()["providers"][0]) == entry


def test_short_prompt_names_the_working_directory(tmp_path):
    from gptme.prompts import get_prompt

    text = "\n".join(
        m.content for m in get_prompt([], prompt="short", workspace=tmp_path)
    )
    assert f"**Working Directory:** {tmp_path}" in text
