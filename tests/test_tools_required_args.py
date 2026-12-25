"""Required-argument check for native tool calls (gptme/tools/_required_args.py)."""

import pytest

from gptme.message import Message
from gptme.tools._required_args import (
    accepts_null,
    missing_arguments_message,
    missing_required_arguments,
)
from gptme.tools.base import Parameter, ToolSpec, ToolUse


@pytest.mark.parametrize(
    "annotation",
    [
        # String annotations (from __future__ import annotations) and derive_type output.
        "str | None",
        "None | str",
        "int | str | None",
        "Optional[str]",
        "typing.Optional[str]",
        "Union[str, None]",
        "Union[None, str]",
        "typing.Union[str, int, None]",
        "Optional[list[str]]",
        "None",
        "any",
        "Any",
    ],
)
def test_string_annotation_accepts_null(annotation):
    assert accepts_null(Parameter("x", annotation, required=True))


@pytest.mark.parametrize(
    "annotation",
    [
        "str",
        "string",
        "int | str",
        "Union[str, int]",
        # None nested inside does not make the value itself nullable.
        "list[str | None]",
        "dict[str, Optional[int]]",
        "Literal['None']",
        "NoneType_like",
        "not valid python (",
    ],
)
def test_string_annotation_rejects_null(annotation):
    assert not accepts_null(Parameter("x", annotation, required=True))


def test_schema_types_accept_null():
    assert accepts_null(Parameter("x", None, required=True))
    assert accepts_null(Parameter("x", "null", required=True))
    assert accepts_null(Parameter("x", ["string", "null"], required=True))  # type: ignore[arg-type]
    assert not accepts_null(Parameter("x", ["string"], required=True))  # type: ignore[arg-type]


def test_missing_required_arguments():
    params = [
        Parameter("a", "string", required=True),
        Parameter("b", "str | None", required=True),
        Parameter("c", "string", required=False),
    ]
    assert missing_required_arguments(params, {"a": "1", "b": None}) == []
    assert [p.name for p in missing_required_arguments(params, {"a": None})] == [
        "a",
        "b",
    ]
    assert [p.name for p in missing_required_arguments(params, {})] == ["a", "b"]


def test_message_includes_parameter_description():
    call_hint = "Exactly one call, e.g. subagent(agent_id='a', prompt='p')"
    param = Parameter("code", "string", description=call_hint, required=True)
    text = missing_arguments_message("subagent", [param], {"agent_id": "a"})
    assert "missing required argument(s) code (it got agent_id)" in text
    assert f"`code`: {call_hint}" in text
    # A parameter without a description adds nothing.
    plain = missing_arguments_message("t", [Parameter("c", "string")], {})
    assert plain.endswith("(it got nothing), so it was not run.")


def test_execute_takes_null_for_string_annotated_nullable(monkeypatch):
    ran = []

    def execute(code, args, kwargs) -> Message:
        ran.append(kwargs)
        return Message("system", "ran")

    spec = ToolSpec(
        name="test_tool",
        desc="test",
        execute=execute,
        parameters=[Parameter("x", "Optional[str]", required=True)],
    )
    monkeypatch.setattr("gptme.tools.get_tool", lambda name: spec)
    monkeypatch.setattr("gptme.hooks.trigger_hook", lambda hook_type, data: [])
    list(ToolUse("test_tool", None, None, kwargs={"x": None}, call_id="a").execute())  # type: ignore[dict-item]
    assert ran == [{"x": None}]


def test_native_direct_call_without_code_describes_code():
    """A native `subagent` call without `code` says `code` is a call expression."""
    from gptme.tools._direct_call import make_direct_call_tool
    from gptme.tools.subagent import tool as subagent_tool

    direct = make_direct_call_tool(subagent_tool)
    [code_param] = direct.parameters
    text = missing_arguments_message("subagent", [code_param], {"agent_id": "a"})
    assert "`code`: Exactly one call" in text
    assert "subagent(" in text
