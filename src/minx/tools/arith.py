"""Arithmetic-only expression evaluation, a leaf module so the calc child imports nothing else of minx."""

from __future__ import annotations

import ast
import operator
import sys
from collections.abc import Callable
from typing import Any

_BIN_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_node(node: ast.AST):
    # bool is an int subclass, excluded so True and False are not numbers here
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        return _BIN_OPS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    raise ValueError(f"unsupported syntax: {type(node).__name__}")


def evaluate_expression(expression: str) -> str:
    """Pure arithmetic evaluation, run by the calc subprocess; ** has no bound but the user's Ctrl+C."""
    return repr(_eval_node(ast.parse(expression.strip(), mode="eval").body))


if __name__ == "__main__":
    # the digit cap is the interpreter's default, not calc's: arithmetic has no bound of its own
    if hasattr(sys, "set_int_max_str_digits"):
        sys.set_int_max_str_digits(0)
    print(evaluate_expression(sys.argv[1]), end="")
