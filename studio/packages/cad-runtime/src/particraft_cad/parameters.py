import ast
import operator
import re

from .errors import CadError
from .plate import finite_number

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}\Z")
_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def parameter_name(value: object) -> str:
    if not isinstance(value, str) or _NAME.fullmatch(value) is None:
        raise CadError("invalid_parameter", "A parameter name must be an ASCII identifier.")
    return value


def _expression_node(node, lookup) -> float:
    if isinstance(node, ast.Constant):
        return finite_number(node.value, "Expression value")
    if isinstance(node, ast.Name):
        return lookup(node.id)
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left = _expression_node(node.left, lookup)
        right = _expression_node(node.right, lookup)
        return _BINARY[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_expression_node(node.operand, lookup))
    raise CadError("invalid_expression", "Use numbers, parameter names, parentheses, and + - * /.")


def _expression(value: object, lookup) -> float:
    if not isinstance(value, str) or not 1 <= len(value) <= 512:
        raise CadError("invalid_expression", "An expression must contain 1 to 512 characters.")
    try:
        result = _expression_node(ast.parse(value.strip(), mode="eval").body, lookup)
    except (SyntaxError, ArithmeticError, RecursionError):
        raise CadError("invalid_expression", "The expression could not be evaluated.") from None
    return finite_number(result, "Expression result")


def resolve_parameters(variables: object) -> dict[str, float]:
    if not isinstance(variables, dict) or len(variables) > 128:
        raise CadError("invalid_parameter", "variables must contain at most 128 named entries.")
    resolved = {}
    visiting = set()

    def lookup(name):
        if name in resolved:
            return resolved[name]
        if name in visiting:
            raise CadError("parameter_cycle", f"Parameter '{name}' is part of a dependency cycle.")
        if name not in variables:
            raise CadError("parameter_not_found", f"Parameter '{name}' does not exist.")
        visiting.add(name)
        value = variables[name]
        if isinstance(value, dict) and set(value) == {"expression"}:
            resolved[name] = _expression(value["expression"], lookup)
        else:
            resolved[name] = finite_number(value, name)
        visiting.remove(name)
        return resolved[name]

    for name in variables:
        lookup(parameter_name(name))
    return resolved


def bind_parameters(value: object, resolved: dict[str, float]):
    if isinstance(value, list):
        return [bind_parameters(item, resolved) for item in value]
    if isinstance(value, dict):
        if set(value) == {"parameter"}:
            name = parameter_name(value["parameter"])
            if name not in resolved:
                raise CadError("parameter_not_found", f"Parameter '{name}' does not exist.")
            return resolved[name]
        return {key: bind_parameters(item, resolved) for key, item in value.items()}
    return value
