"""Plain ``--delegate`` must not turn on the ACP allowlist guard.

The guard refuses ``use_acp=True`` next to an operator tool restriction. The
allowlist ``--delegate`` installs is the default toolset plus ``subagent``, which
restricts nothing the user did not have, so ACP workers must keep working.
"""

import importlib
from dataclasses import replace

import pytest

from gptme.config import setup_config_from_cli
from gptme.tools import clear_tools, init_tools, set_session_allowlist
from gptme.tools.subagent import subagent, subagent_continue
from gptme.tools.subagent.api import _subagents, _subagents_lock
from gptme.util import delegate as d

subagent_execution = importlib.import_module("gptme.tools.subagent.execution")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv(d.DELEGATE_ENV, raising=False)
    monkeypatch.delenv("GPTME_SUBAGENT_AGENT_ID", raising=False)
    monkeypatch.setattr(d, "_project_max_concurrent", lambda: None)
    with _subagents_lock:
        _subagents.clear()
    yield
    set_session_allowlist(None)
    with _subagents_lock:
        _subagents.clear()


def _stub_acp(monkeypatch, tmp_path):
    cli_main = importlib.import_module("gptme.cli.main")
    llm_models = importlib.import_module("gptme.llm.models")
    profiles = importlib.import_module("gptme.profiles")
    import gptme.acp.client as acp_client

    monkeypatch.setattr(cli_main, "get_logdir", lambda name: tmp_path / name)
    monkeypatch.setattr(llm_models, "get_default_model", lambda: None)
    monkeypatch.setattr(profiles, "get_profile", lambda _: None)
    monkeypatch.setattr(subagent_execution, "_cleanup_isolation", lambda sa: None)

    class Client:
        def __init__(self, *args, **kwargs):
            self.last_session_id = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def run(self, prompt, cwd=None):
            raise RuntimeError("stub")

    monkeypatch.setattr(acp_client, "GptmeAcpClient", Client)


def _install_delegate_allowlist(monkeypatch) -> list[str]:
    """The allowlist `main` ends up with for plain ``--delegate`` (no ``-t``)."""
    monkeypatch.setenv(d.DELEGATE_ENV, "3")
    assert d.delegate_tool_allowlist(None) is None  # nothing chose the tools
    tools = d.default_tools_with_subagent()
    assert tools is not None and "subagent" in tools
    set_session_allowlist(tools)
    return tools


def test_acp_worker_starts_under_plain_delegate(monkeypatch, tmp_path):
    _stub_acp(monkeypatch, tmp_path)
    _install_delegate_allowlist(monkeypatch)
    subagent("acp-delegate", "task", use_acp=True)  # raised ValueError before the fix
    with _subagents_lock:
        sa = next(s for s in _subagents if s.agent_id == "acp-delegate")
    assert sa.thread is not None
    sa.thread.join(timeout=2)
    assert not sa.thread.is_alive()


def test_acp_still_refused_under_a_real_restriction(monkeypatch, tmp_path):
    _stub_acp(monkeypatch, tmp_path)
    monkeypatch.setenv(d.DELEGATE_ENV, "3")
    set_session_allowlist(["read", "subagent"])
    with pytest.raises(ValueError, match="ACP cannot enforce"):
        subagent("acp-restricted", "task", use_acp=True)


def test_default_allowlist_matcher(monkeypatch):
    assert not d.is_delegation_default_allowlist(None)
    assert not d.is_delegation_default_allowlist(["shell"])
    assert d.default_tools_with_subagent() is None  # delegation off
    tools = _install_delegate_allowlist(monkeypatch)
    assert d.is_delegation_default_allowlist(tools)
    assert not d.is_delegation_default_allowlist(["shell", "subagent"])
    # The saved list outlives the setting: a flagless resume loads it again.
    monkeypatch.delenv(d.DELEGATE_ENV)
    assert d.is_delegation_default_allowlist(tools)
    assert not d.is_delegation_default_allowlist(["shell", "subagent"])
    # Inside a subagent the list is still treated as a restriction.
    monkeypatch.setattr(d, "_in_subagent", lambda: True)
    assert not d.is_delegation_default_allowlist(tools)


def test_acp_worker_starts_under_plain_delegate_non_interactive(monkeypatch, tmp_path):
    """A non-interactive run appends ``complete`` to the delegate allowlist."""
    _stub_acp(monkeypatch, tmp_path)
    tools = _install_delegate_allowlist(monkeypatch)
    set_session_allowlist([*tools, "complete"])
    subagent("acp-delegate-ni", "task", use_acp=True)
    with _subagents_lock:
        sa = next(s for s in _subagents if s.agent_id == "acp-delegate-ni")
    assert sa.thread is not None
    sa.thread.join(timeout=2)
    assert not sa.thread.is_alive()


@pytest.mark.parametrize("interactive", [True, False])
def test_acp_worker_survives_resume_without_delegate(
    monkeypatch, tmp_path, interactive
):
    """``--delegate`` persists its tool list; a flagless resume loads it back.

    gptme/gptme#6442: the guard then saw an explicit allowlist and refused ACP.
    """
    from gptme.config.core import _config_var

    _stub_acp(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("TOOL_ALLOWLIST", "GPTME_TOOL_ALLOWLIST"):
        monkeypatch.delenv(key, raising=False)
    user_config = str(tmp_path / "config.toml")
    monkeypatch.setattr("gptme.config.user.config_path", user_config)
    monkeypatch.setattr("gptme.config.config_path", user_config)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    logdir = tmp_path / "logs" / "conv"

    def setup():
        return setup_config_from_cli(
            workspace=workspace,
            logdir=logdir,
            model="openai/gpt-4o",
            tool_allowlist=d.delegate_tool_allowlist(None),
            interactive=interactive,
        )

    token = _config_var.set(None)
    try:
        # gptme --delegate --name conv
        monkeypatch.setenv(d.DELEGATE_ENV, "3")
        first = setup()
        assert first.chat is not None and first.chat.tools is not None
        assert "subagent" in first.chat.tools

        # gptme --resume --name conv
        monkeypatch.delenv(d.DELEGATE_ENV)
        resumed = setup()
        assert resumed.chat is not None and resumed.chat.tools == first.chat.tools
        clear_tools()
        init_tools(resumed.chat.tools)

        subagent("acp-resumed", "task", use_acp=True)
        with _subagents_lock:
            sa = next(s for s in _subagents if s.agent_id == "acp-resumed")
        assert sa.thread is not None
        sa.thread.join(timeout=2)
        assert not sa.thread.is_alive()

        with _subagents_lock:
            index = _subagents.index(sa)
            _subagents[index] = replace(sa, acp_session_id="session-1")
        subagent_continue("acp-resumed", "more")
        with _subagents_lock:
            continued = next(s for s in _subagents if s.agent_id == "acp-resumed")
        assert continued.thread is not None
        continued.thread.join(timeout=2)
        assert not continued.thread.is_alive()
    finally:
        clear_tools()
        _config_var.reset(token)
