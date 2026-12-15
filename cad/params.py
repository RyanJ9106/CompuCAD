"""User parameters and safe expression evaluation.

Any numeric field in a project may be a number or an expression string such as
"width/2 + 3", "thickness*2", "sqrt(2)*10", "30 deg" (angles are degrees by default).
Units: lengths are millimetres. A trailing "mm" is accepted and ignored; "in" and "cm"
are converted to mm.

Strength check units (Stage 7.0), converted to N / MPa / N*mm: force N, kN; weight (a mass hanging on the part,
force = m x G0 = 9.81 m/s2) g, kg, lb; pressure MPa, kPa, Pa, bar, psi; torque N*m, Nm, N*mm, Nmm. A unit is only
recognised directly after a number or a closing bracket ("5 kg", "2.5bar", "(w/2) N"), never on its own: a parameter
named g, N or lb keeps working ("2*g", "g + 1"), and no expression that was valid before changes its value (a number
followed by a name was a syntax error). `quantity()` also tells which kind of unit an expression used.
"""
from __future__ import annotations

import ast
import math
import operator
import re

_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}

_FUNCS = {
    "sqrt": math.sqrt, "sin": lambda d: math.sin(math.radians(d)),
    "cos": lambda d: math.cos(math.radians(d)), "tan": lambda d: math.tan(math.radians(d)),
    "asin": lambda v: math.degrees(math.asin(v)), "acos": lambda v: math.degrees(math.acos(v)),
    "atan": lambda v: math.degrees(math.atan(v)), "atan2": lambda y, x: math.degrees(math.atan2(y, x)),
    "abs": abs, "min": min, "max": max, "round": round, "floor": math.floor, "ceil": math.ceil,
    "hypot": math.hypot, "log": math.log, "exp": math.exp,
}
_CONSTS = {"pi": math.pi, "PI": math.pi, "e": math.e}

G0 = 9.81   # m/s2: a load of 1 kg = 9.81 N
_UNIT_RE = re.compile(r"(\d|\))\s*(N\*mm|N\*m|Nmm|Nm|kN|N|MPa|kPa|Pa|bar|psi|kg|g|lb|mm|cm|in|deg|°)(?!\w)")
_UNIT_SCALE = {"mm": "", "deg": "", "°": "", "cm": "*10", "in": "*25.4",
               "N": "*1", "kN": "*1000", "kg": f"*{G0!r}", "g": f"*{G0 / 1000.0!r}", "lb": f"*{0.45359237 * G0!r}",
               "MPa": "*1", "kPa": "*0.001", "Pa": "*1e-6", "bar": "*0.1", "psi": "*0.006894757293168361",
               "N*m": "*1000", "Nm": "*1000", "N*mm": "*1", "Nmm": "*1"}
UNIT_KIND = {"N": "force", "kN": "force", "kg": "mass", "g": "mass", "lb": "mass",
             "MPa": "pressure", "kPa": "pressure", "Pa": "pressure", "bar": "pressure", "psi": "pressure",
             "N*m": "torque", "Nm": "torque", "N*mm": "torque", "Nmm": "torque",
             "mm": "length", "cm": "length", "in": "length", "deg": "angle", "°": "angle"}


class ExpressionError(ValueError):
    pass


def _preprocess(expr: str) -> str:
    expr = expr.replace("°", "deg")
    return _UNIT_RE.sub(lambda m: m.group(1) + _UNIT_SCALE[m.group(2)], expr)


def quantity(value, names: dict | None = None):
    """(value in N / MPa / N*mm / mm, kind): kind = "force" | "mass" | "pressure" | "torque" | "length" | "angle" |
    None (a plain number). A mass comes back as its weight in N (x G0). Mixing kinds is an error."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), None
    kinds = {UNIT_KIND[m.group(2)] for m in _UNIT_RE.finditer(str(value or ""))}
    if len(kinds) > 1:
        raise ExpressionError(f"'{value}' mixes units of different kinds ({', '.join(sorted(kinds))})")
    return evaluate(value, names), (kinds.pop() if kinds else None)


def _eval_node(node, names):
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, names)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        return _BINOPS[type(node.op)](_eval_node(node.left, names), _eval_node(node.right, names))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNOPS:
        return _UNOPS[type(node.op)](_eval_node(node.operand, names))
    if isinstance(node, ast.Name):
        if node.id in names:
            return names[node.id]
        if node.id in _CONSTS:
            return _CONSTS[node.id]
        raise ExpressionError(f"Unknown parameter '{node.id}'")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_eval_node(a, names) for a in node.args])
    if isinstance(node, ast.IfExp):
        return _eval_node(node.body, names) if _eval_node(node.test, names) else _eval_node(node.orelse, names)
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        a, b = _eval_node(node.left, names), _eval_node(node.comparators[0], names)
        op = node.ops[0]
        return {ast.Lt: a < b, ast.Gt: a > b, ast.LtE: a <= b, ast.GtE: a >= b,
                ast.Eq: a == b, ast.NotEq: a != b}.get(type(op), None)
    raise ExpressionError("Unsupported expression")


def evaluate(value, names: dict | None = None) -> float:
    """Evaluate a number or expression string to a float."""
    if value is None:
        raise ExpressionError("Missing value")
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        raise ExpressionError("Empty expression")
    try:
        tree = ast.parse(_preprocess(s), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"Bad expression '{s}'") from exc
    result = _eval_node(tree, names or {})
    if result is None:
        raise ExpressionError(f"Bad expression '{s}'")
    return float(result)


def resolve_parameters(params: dict) -> tuple[dict, dict]:
    """Resolve user parameters (which may reference each other).

    params: {name: {"expr": "...", "comment": "..."}} or {name: "expr"}.
    Returns (values, errors).
    """
    exprs = {}
    for name, p in (params or {}).items():
        exprs[name] = p.get("expr", p.get("value")) if isinstance(p, dict) else p
    values, errors = {}, {}
    pending = dict(exprs)
    for _ in range(len(pending) + 1):
        progressed = False
        for name in list(pending):
            try:
                values[name] = evaluate(pending[name], values)
                del pending[name]
                progressed = True
            except ExpressionError:
                continue
        if not pending or not progressed:
            break
    for name, expr in pending.items():
        try:
            evaluate(expr, values)
        except ExpressionError as exc:
            errors[name] = str(exc)
    return values, errors
