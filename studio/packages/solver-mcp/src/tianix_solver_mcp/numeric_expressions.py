"""Bounded, in-memory arithmetic; independent of project Python/native runners.

AST nodes are interpreted directly, never compiled/eval'ed. This calculator
does not infer geometry, units, tolerances, authorizations or feasibility.
"""
from __future__ import annotations

import ast
import math
import re

TOOL_NAME = 'evaluate_numeric_expressions'
ANNOTATIONS = dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
MAX_EXPRESSIONS, MAX_BINDINGS = 32, 64
MAX_LENGTH, MAX_TOTAL_LENGTH = 512, 8192
MAX_NODES, MAX_TOTAL_NODES, MAX_DEPTH = 256, 4096, 32
MAX_POWER = 1024
NAME_PATTERN = r'^[A-Za-z][A-Za-z0-9_]{0,47}$'
CONSTANTS = dict(pi=math.pi, e=math.e, tau=math.tau)
FUNCTIONS = {
    'sqrt': (math.sqrt, 1, 1), 'abs': (abs, 1, 1),
    'sin': (math.sin, 1, 1), 'cos': (math.cos, 1, 1), 'tan': (math.tan, 1, 1),
    'asin': (math.asin, 1, 1), 'acos': (math.acos, 1, 1), 'atan': (math.atan, 1, 1),
    'atan2': (math.atan2, 2, 2), 'hypot': (math.hypot, 2, 8),
    'log': (math.log, 1, 2), 'log10': (math.log10, 1, 1), 'exp': (math.exp, 1, 1),
    'min': (min, 2, 8), 'max': (max, 2, 8),
    'floor': (math.floor, 1, 1), 'ceil': (math.ceil, 1, 1),
}
DESCRIPTION = '纯内存核算数值表达式与不等式（无文件/进程副作用；支持基础算术、比较、pi/e/tau 及常用数学函数）。'
INPUT_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['expressions'],
    'properties': {
        'bindings': {'type': 'object', 'maxProperties': MAX_BINDINGS,
            'propertyNames': {'pattern': NAME_PATTERN}, 'additionalProperties': {'type': 'number'}},
        'expressions': {'type': 'array', 'minItems': 1, 'maxItems': MAX_EXPRESSIONS,
            'items': {'type': 'object', 'additionalProperties': False, 'required': ['name', 'expression'],
                'properties': {'name': {'type': 'string', 'pattern': NAME_PATTERN},
                    'expression': {'type': 'string', 'minLength': 1, 'maxLength': MAX_LENGTH}}}},
    },
}


class NumericError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NumericError('invalid_number', 'A finite numeric value is required.')
    try:
        value = float(value)
    except (OverflowError, ValueError):
        raise NumericError('non_finite', 'Numeric value is outside the finite range.') from None
    if not math.isfinite(value):
        raise NumericError('non_finite', 'Non-finite values are not supported.')
    return value


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(NAME_PATTERN, value) or '__' in value:
        raise ValueError('Names must be ordinary ASCII identifiers (1–48 characters).')
    if value in CONSTANTS or value in FUNCTIONS or value in ('True', 'False', 'None'):
        raise ValueError('Names cannot replace calculator constants or functions.')
    return value


def _validate(tree):
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Compare, ast.BoolOp,
        ast.Constant, ast.Name, ast.Load, ast.Call,
        ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
        ast.UAdd, ast.USub, ast.Not, ast.And, ast.Or,
        ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq)
    stack = [(tree, 0)]
    count = 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > MAX_NODES or depth > MAX_DEPTH:
            raise NumericError('budget_exceeded', 'Expression node/depth budget exceeded.')
        if not isinstance(node, allowed):
            raise NumericError('invalid_expression', 'Only numeric expressions and explicit comparisons are supported.')
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float, bool)):
            raise NumericError('invalid_expression', 'Only numeric/boolean literals are supported.')
        if isinstance(node, ast.Name) and (not re.fullmatch(NAME_PATTERN, node.id) or '__' in node.id):
            raise NumericError('invalid_expression', 'Invalid identifier.')
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS or node.keywords:
                raise NumericError('invalid_expression', 'Only documented calculator functions accept positional numeric arguments.')
            _, low, high = FUNCTIONS[node.func.id]
            if not low <= len(node.args) <= high:
                raise NumericError('invalid_expression', 'Calculator function argument count is invalid.')
        stack.extend((child, depth + 1) for child in ast.iter_child_nodes(node))
    return count


def _boolean(value):
    if not isinstance(value, bool):
        raise NumericError('invalid_boolean', 'Boolean operations require explicit comparisons/boolean results.')
    return value


def _value(node, env):
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, bool) else _number(node.value)
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise NumericError('unknown_name', 'Unknown or unsuccessful earlier binding: ' + node.id)
        return env[node.id]
    if isinstance(node, ast.Call):
        function = FUNCTIONS[node.func.id][0]
        return _number(function(*[_number(_value(arg, env)) for arg in node.args]))
    if isinstance(node, ast.UnaryOp):
        value = _value(node.operand, env)
        if isinstance(node.op, ast.Not):
            return not _boolean(value)
        value = _number(value)
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp):
        left, right = _number(_value(node.left, env)), _number(_value(node.right, env))
        op = node.op
        if isinstance(op, ast.Pow):
            if abs(right) > MAX_POWER:
                raise NumericError('budget_exceeded', 'Power exponent budget exceeded.')
            result = math.pow(left, right)
        elif isinstance(op, ast.Add): result = left + right
        elif isinstance(op, ast.Sub): result = left - right
        elif isinstance(op, ast.Mult): result = left * right
        elif isinstance(op, ast.Div): result = left / right
        elif isinstance(op, ast.FloorDiv): result = left // right
        else: result = left % right
        return _number(result)
    if isinstance(node, ast.BoolOp):
        for item in node.values:
            result = _boolean(_value(item, env))
            if isinstance(node.op, ast.And) and not result: return False
            if isinstance(node.op, ast.Or) and result: return True
        return result
    if isinstance(node, ast.Compare):
        left = _value(node.left, env)
        for op, right_node in zip(node.ops, node.comparators):
            right = _value(right_node, env)
            if isinstance(left, bool) or isinstance(right, bool):
                if not isinstance(left, bool) or not isinstance(right, bool) or not isinstance(op, (ast.Eq, ast.NotEq)):
                    raise NumericError('invalid_number', 'Ordered comparisons require numbers.')
            else:
                left, right = _number(left), _number(right)
            if isinstance(op, ast.Lt): good = left < right
            elif isinstance(op, ast.LtE): good = left <= right
            elif isinstance(op, ast.Gt): good = left > right
            elif isinstance(op, ast.GtE): good = left >= right
            elif isinstance(op, ast.Eq): good = left == right
            else: good = left != right
            if not good: return False
            left = right
        return True
    raise NumericError('invalid_expression', 'Unsupported expression.')


def evaluate(args):
    if not isinstance(args, dict) or set(args) - {'bindings', 'expressions'}:
        raise ValueError('Expected only bindings and expressions.')
    bindings, expressions = args.get('bindings', {}), args.get('expressions')
    if not isinstance(bindings, dict) or len(bindings) > MAX_BINDINGS:
        raise ValueError('Numeric binding count exceeds the calculator budget.')
    if not isinstance(expressions, list) or not 1 <= len(expressions) <= MAX_EXPRESSIONS:
        raise ValueError('Provide 1–32 named expressions.')
    normalized = {_name(name): _number(value) for name, value in bindings.items()}
    names, length = set(normalized), 0
    for item in expressions:
        if not isinstance(item, dict) or set(item) != {'name', 'expression'}:
            raise ValueError('Every expression requires exactly name and expression.')
        name, expression = _name(item['name']), item['expression']
        if name in names:
            raise ValueError('Binding and expression names must be unique.')
        names.add(name)
        if not isinstance(expression, str) or not 1 <= len(expression) <= MAX_LENGTH:
            raise ValueError('Expression length must be 1–512 characters.')
        length += len(expression)
    if length > MAX_TOTAL_LENGTH:
        raise ValueError('Total expression length budget exceeded.')
    env, results, nodes = {**CONSTANTS, **normalized}, [], 0
    for item in expressions:
        row = dict(item)
        try:
            tree = ast.parse(item['expression'].strip(), mode='eval')
            nodes += _validate(tree)
            if nodes > MAX_TOTAL_NODES:
                raise NumericError('budget_exceeded', 'Total expression node budget exceeded.')
            result = _value(tree.body, env)
            env[item['name']] = result
            row['value'] = result
        except NumericError as error:
            row['error'] = dict(code=error.code, message=str(error))
        except ZeroDivisionError:
            row['error'] = dict(code='division_by_zero', message='Division by zero.')
        except (SyntaxError, RecursionError):
            row['error'] = dict(code='invalid_expression', message='Invalid or excessively nested expression syntax.')
        except (ValueError, OverflowError):
            row['error'] = dict(code='numeric_domain', message='Operation is outside its finite real numeric domain.')
        results.append(row)
    ok = all('error' not in row for row in results)
    return dict(ok=ok, status='completed' if ok else 'partial_error',
        summary='数值表达式已核算。' if ok else '表达式核算出现错误，请查看实际结果。', bindings=normalized,
        results=results, numeric_semantics='IEEE754 binary64; explicit comparisons; no implicit units/tolerance')
