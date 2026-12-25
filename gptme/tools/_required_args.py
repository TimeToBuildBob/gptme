"""Check a native tool call for required arguments the model left out.

Kept out of ``base.py`` (near the file-size cap); ``ToolUse.execute`` calls
:func:`missing_required_arguments` and :func:`missing_arguments_message`.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .base import Parameter


def _is_none(node: ast.expr) -> bool:
    return (isinstance(node, ast.Constant) and node.value is None) or (
        isinstance(node, ast.Name) and node.id == "None"
    )


def _annotation_accepts_null(node: ast.expr) -> bool:
    """Whether a parsed annotation admits None at its top level.

    Nested ``None`` (``list[str | None]``) does not make the value itself nullable.
    """
    if _is_none(node):
        return True
    if isinstance(node, ast.Name):
        return node.id in {"Any", "any"}
    if isinstance(node, ast.Attribute):  # typing.Any
        return node.attr == "Any"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _annotation_accepts_null(node.left) or _annotation_accepts_null(
            node.right
        )
    if isinstance(node, ast.Subscript):
        base = node.value
        name = (
            base.id
            if isinstance(base, ast.Name)
            else base.attr
            if isinstance(base, ast.Attribute)
            else None
        )
        if name == "Optional":
            return True
        if name == "Union":
            args = node.slice
            items = args.elts if isinstance(args, ast.Tuple) else [args]
            return any(_annotation_accepts_null(item) for item in items)
    return False


def _string_type_accepts_null(text: str) -> bool:
    """Type text from ``derive_type`` or a string annotation.

    Under ``from __future__ import annotations`` an annotation reaches us as
    source text: ``"str | None"``, ``"Optional[str]"``, ``"Union[str, None]"``.
    """
    text = text.strip()
    if text.lower() in {"any", "none"}:
        return True
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        return False
    return _annotation_accepts_null(tree.body)


def accepts_null(param: Parameter) -> bool:
    """Whether the parameter's type allows an explicit null.

    MCP schemas can say ``"type": ["string", "null"]`` or omit ``type`` (anyOf);
    for those a null is a value. Function-derived types (``derive_type``) count
    too, including string annotations.
    """
    ptype: Any = param.type
    if ptype is None or ptype == "null":
        return True
    if isinstance(ptype, list | tuple):
        return "null" in ptype
    return isinstance(ptype, str) and _string_type_accepts_null(ptype)


def missing_required_arguments(
    parameters: Sequence[Parameter], kwargs: Mapping[str, Any]
) -> list[Parameter]:
    """Required parameters absent from *kwargs* (or null where null is no value)."""
    return [
        p
        for p in parameters
        if p.required
        and (p.name not in kwargs or (kwargs[p.name] is None and not accepts_null(p)))
    ]


def missing_arguments_message(
    tool: str, missing: Sequence[Parameter], kwargs: Mapping[str, Any]
) -> str:
    """Error text naming the missing arguments, what the call got, and what each is."""
    got = ", ".join(sorted(k for k, v in kwargs.items() if v is not None)) or "nothing"
    text = (
        f"Error: the `{tool}` call is missing required argument(s) "
        f"{', '.join(p.name for p in missing)} (it got {got}), so it was not run."
    )
    # A parameter's description says what it takes (e.g. that `code` is one call
    # expression), which the bare name does not.
    hints = [f"`{p.name}`: {p.description}" for p in missing if p.description]
    if hints:
        text += "\n" + "\n".join(hints)
    return text
