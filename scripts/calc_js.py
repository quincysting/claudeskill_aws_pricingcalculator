"""
JavaScript value semantics the calculator's code relies on, shared by calc_price.py and
calc_ec2.py: Number()/String()/parseFloat, truthiness, decimal.js-light arithmetic
(20 significant digits, half-up), Number.toFixed, Math.min/max with NaN.
"""

import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation

CTX = Context(prec=20, rounding=ROUND_HALF_UP)  # decimal.js-light defaults, as bundled
EXACT = Context(prec=200, rounding=ROUND_HALF_UP)  # toFixed/toDecimalPlaces: round to places, not digits


class Unsupported(Exception):
    """The service uses a component this port doesn't evaluate."""


class CalcError(Exception):
    """The calculator itself would fail on this input (its "Required input"/"Read-only" cases)."""


# ---------------------------------------------------------------------------
# JavaScript value semantics
# ---------------------------------------------------------------------------
_NUM_RE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
_LIGHT_DECIMAL = re.compile(r"(\d+(\.\d*)?|\.\d+)(e[+-]?\d+)?", re.I)  # decimal.js-light isDecimal


def js_number(x) -> float:
    """Number(x). An array converts through its string form: Number([]) is 0, Number([5]) is 5."""
    if isinstance(x, list):
        return js_number(js_str(x))
    if x is None or isinstance(x, dict):
        return math.nan
    if isinstance(x, bool):
        return 1.0 if x else 0.0
    if isinstance(x, (int, float, Decimal)):
        return float(x)
    s = str(x).strip()
    if not s:
        return 0.0
    if _NUM_RE.fullmatch(s):
        return float(s)
    m = re.fullmatch(r"0([xob])([0-9a-f]+)", s, re.I)  # Number("0x10") is 16 (no sign allowed)
    if m:
        try:
            return float(int(m.group(2), {"x": 16, "o": 8, "b": 2}[m.group(1).lower()]))
        except ValueError:
            return math.nan
    if s.lstrip("+-") == "Infinity":
        return -math.inf if s[0] == "-" else math.inf
    return math.nan


def _js_float_str(x: float) -> str:
    """Number.prototype.toString: shortest digits, exponent only below 1e-6 or from 1e21."""
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    t = Decimal(repr(abs(x))).as_tuple()  # exact; no context (normalize() would use the global one)
    digits, exp = "".join(map(str, t.digits)).lstrip("0"), int(t.exponent)
    stripped = digits.rstrip("0")
    exp += len(digits) - len(stripped)
    digits = stripped
    k, n = len(digits), len(digits) + exp  # value = 0.d1..dk x 10^n
    if k <= n <= 21:
        return sign + digits + "0" * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * (-n) + digits
    e = n - 1
    return sign + digits[0] + ("." + digits[1:] if k > 1 else "") + ("e+" if e >= 0 else "e-") + str(abs(e))


def js_str(x) -> str:
    """String(x) for the values that reach string contexts."""
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, float):
        return _js_float_str(x)
    if isinstance(x, list):  # Array.prototype.toString: elements joined by ",", null/undefined empty
        return ",".join("" if v is None else js_str(v) for v in x)
    if isinstance(x, dict):
        return "[object Object]"
    if isinstance(x, Decimal):
        return str(x)
    return "undefined" if x is None else str(x)


def js_parse_float(x) -> float:
    m = re.match(r"\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", js_str(x) if not isinstance(x, str) else x)
    return float(m.group(0)) if m else math.nan


def truthy(x) -> bool:
    if isinstance(x, float) and math.isnan(x):
        return False
    return x not in (None, False, 0, "") or isinstance(x, (dict, list))


def dec(x) -> Decimal:
    """The bundle's safe Decimal: falsy, NaN, booleans and non-finite values become 0."""
    if isinstance(x, Decimal):
        return x
    if not truthy(x) or isinstance(x, bool) or not math.isfinite(js_number(x)):
        return Decimal(0)
    if isinstance(x, float):
        return Decimal(repr(x))
    s = str(x)
    if not _LIGHT_DECIMAL.fullmatch(s[1:] if s.startswith("-") else s):  # " 5", "+5", "0x10": light throws
        raise CalcError(f"[DecimalError] Invalid argument: {x}")
    return Decimal(s)


def d_div(a: Decimal, b: Decimal) -> Decimal:
    """decimal.js-light div: 0 / anything is 0, anything else / 0 throws."""
    if a == 0:
        return Decimal(0)
    if b == 0:
        raise CalcError("[DecimalError] Division by zero")
    return CTX.divide(a, b)


def d_pow(a: Decimal, b: Decimal) -> Decimal:
    """decimal.js-light pow: x^0 is 1, 0^negative throws."""
    if b == 0:
        return Decimal(1)
    if a == 0:
        if b < 0:
            raise CalcError("[DecimalError] Infinity")
        return Decimal(0)
    try:
        return CTX.power(a, b)
    except InvalidOperation:
        raise CalcError(f"[DecimalError] {a} ** {b}") from None


def round_dp(d: Decimal, dp: int, rounding: str | None) -> Decimal:
    """Round to `dp` places. Explicit context: the process-wide decimal context never leaks in."""
    return d.quantize(Decimal((0, (1,), -dp)), rounding=rounding, context=EXACT)


def to_fixed(x, dp: int) -> str:
    """Number(x).toFixed(dp): exact binary value, ties away from zero."""
    f = js_number(x)
    if math.isnan(f):
        return "NaN"
    if math.isinf(f):
        return "Infinity" if f > 0 else "-Infinity"
    if f == 0:
        f = 0.0  # (-0).toFixed(2) is "0.00"
    return format(round_dp(Decimal(f), dp, ROUND_HALF_UP), "f")


def dec_fixed(d: Decimal, dp: int | None = None) -> str:
    """decimal.js-light toFixed(dp)."""
    return format(d if dp is None else round_dp(d, dp, ROUND_HALF_UP), "f")


def is_nil(x) -> bool:
    return x is None


def is_empty(x) -> bool:
    return x == "" or (isinstance(x, (dict, list)) and not x)


def defined(x) -> bool:
    """displayIf's "has a value": not undefined/null, not blank, not {}."""
    return x is not None and not (isinstance(x, str) and not x.strip()) and not (isinstance(x, dict) and not x)


def js_equals(a, b) -> bool:
    """Ramda equals (type-strict) for the primitives displayIf compares."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b



def js_min(*xs: float) -> float:
    """Math.min: NaN if any argument is NaN (Python's min ignores it)."""
    return math.nan if any(math.isnan(x) for x in xs) else min(xs)


def js_max(*xs: float) -> float:
    return math.nan if any(math.isnan(x) for x in xs) else max(xs)
