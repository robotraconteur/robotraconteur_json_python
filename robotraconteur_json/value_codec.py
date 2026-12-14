"""Convert between JSON values and message elements, following the types in service definitions.

This implements the plain form and the envelope of the Robot Raconteur JSON value encoding.
"""

import base64
import binascii
import math
import re
from decimal import Decimal
from fractions import Fraction

import numpy as np

from .element import DTYPES, Element
from .types import NUMERIC, PRIMITIVES, TypeDef, TypeRegistry, is_reserved_name, parse_type

FLOAT_NAMES = {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}
INT_RANGES = {
    "int8": (-2**7, 2**7 - 1), "uint8": (0, 2**8 - 1), "int16": (-2**15, 2**15 - 1), "uint16": (0, 2**16 - 1),
    "int32": (-2**31, 2**31 - 1), "uint32": (0, 2**32 - 1), "int64": (-2**63, 2**63 - 1), "uint64": (0, 2**64 - 1),
}
STD_KEYS = {"$type", "$value", "$b64value"}
# Properties of the root envelope that no other envelope may have
ROOT_KEYS = ("$schema", "$robotraconteur-robdef")
# A decimal integer, as int64 and uint64 strings and int32 map keys are written: no sign but a leading "-", no leading
# zeros, ASCII digits only. "-0" is rejected separately.
DECIMAL_INT = re.compile(r"0|-?[1-9][0-9]*")


class CodecError(ValueError):
    def __init__(self, path, message):
        super().__init__(f"{path or '<root>'}: {message}")


def escape_key(k: str) -> str:
    """Percent-encode a leading "$" or "%" of a string map key"""
    if k[:1] in ("$", "%"):
        return "%{:02x}".format(ord(k[0])) + k[1:]
    return k


def unescape_key(k: str, path="") -> str:
    if k[:1] == "%":
        code = k[1:3].lower()
        if code not in ("24", "25"):
            raise CodecError(path, f"map key {k!r}: only %24 and %25 may start a key")
        return chr(int(code, 16)) + k[3:]
    if k[:1] == "$":
        raise CodecError(path, f"map key {k!r} must be written {escape_key(k)!r}")
    return k


def is_envelope(v) -> bool:
    return isinstance(v, dict) and any(k.startswith("$") for k in v)


# ---- numbers ----

def _float_to_json(x, single):
    x = float(x)
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if single:
        # The shortest decimal that reads back to the same single value
        return float(np.format_float_positional(np.float32(x), unique=True, trim="-"))
    return x


def scalar_to_json(x, prim):
    if prim in ("double", "single"):
        return _float_to_json(x, prim == "single")
    if prim in ("cdouble", "csingle"):
        s = prim == "csingle"
        return {"real": _float_to_json(x.real, s), "imag": _float_to_json(x.imag, s)}
    if prim == "bool":
        return bool(x)
    if prim in ("int64", "uint64"):
        return str(int(x))
    return int(x)


SINGLE_MAX = float(np.finfo(np.float32).max)
# Decimals at or above this round to infinity: the largest single plus half its ulp, with ties to even
SINGLE_OVERFLOW = Fraction(SINGLE_MAX) + Fraction(2) ** 103


def decimal_to_single(d) -> float:
    """The single nearest to the exact value of d, rounding ties to even, without rounding to double first.

    d is a Decimal, int or float. Raises OverflowError if d is too large for a single, which readers must reject rather
    than read as infinity. Numbers too small for a single are read as the nearest subnormal or zero.
    """
    negative = d.is_signed() if isinstance(d, Decimal) else math.copysign(1, d) < 0
    if isinstance(d, Decimal):
        # Check the exponent before making a Fraction, which would be huge for a decimal such as 1e-999999999
        if d.is_zero() or d.adjusted() < -60:
            return -0.0 if negative else 0.0
        if d.adjusted() > 39:
            raise OverflowError(f"{d} is too large for a single")
    elif isinstance(d, int) and abs(d).bit_length() > 130:
        raise OverflowError(f"{d} is too large for a single")
    x = Fraction(d)
    if abs(x) >= SINGLE_OVERFLOW:
        raise OverflowError(f"{d} is too large for a single")
    # Rounding through double is off by at most one single ulp, so the answer is f or a neighbour
    with np.errstate(over="ignore"):
        f = np.float32(float(d))
        if not np.isfinite(f):
            f = np.float32(math.copysign(SINGLE_MAX, x))
        cands = (np.nextafter(f, np.float32(-np.inf)), f, np.nextafter(f, np.float32(np.inf)))
    best = None
    for c in cands:
        if not np.isfinite(c):
            continue
        key = (abs(Fraction(float(c)) - x), int(c.view(np.uint32)) & 1)
        if best is None or key < best[0]:
            best = (key, c)
    r = float(best[1])
    return -0.0 if r == 0 and negative else r


def _decimal_to_double(d):
    """The double nearest to d, a Decimal, int or float, or None if d is too large for a double"""
    try:
        # float() of a Decimal or int rounds once, to nearest
        r = float(d)
    except OverflowError:
        return None
    return None if math.isinf(r) else r


def _float_from_json(v, path, single=False):
    if isinstance(v, str):
        if v in FLOAT_NAMES:
            return FLOAT_NAMES[v]
        raise CodecError(path, f"{v!r} is not a number")
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        raise CodecError(path, f"expected a number, got {v!r}")
    if isinstance(v, Decimal) and not v.is_finite() or isinstance(v, float) and not math.isfinite(v):
        raise CodecError(path, f"{v} is not a JSON number: write NaN and the infinities as strings")
    prim = "single" if single else "double"
    if single:
        # Exact decimals, from loads, go straight to single. A float was already rounded to double by its parser.
        try:
            return decimal_to_single(v)
        except OverflowError:
            raise CodecError(path, f"{v} is too large for a {prim}") from None
    r = _decimal_to_double(v)
    if r is None:
        raise CodecError(path, f"{v} is too large for a {prim}")
    return r


MAX_DEPTH = 512
FIELD_NAME = re.compile(r"[a-zA-Z](?:[a-zA-Z0-9_]*[a-zA-Z0-9])?")
SAFE_INT = 2**53 - 1


def is_field_name(k) -> bool:
    """Whether k is a NAME of the service definition grammar: an identifier that is not a keyword or reserved"""
    return FIELD_NAME.fullmatch(k) is not None and not is_reserved_name(k)


def check_json(v, path=""):
    """Check the rules that apply to all JSON: objects and arrays nested at most MAX_DEPTH deep, counting the
    outermost as 1, and strings and property names that are valid Unicode, without unpaired surrogates. Iterative,
    so that deep input cannot exhaust the stack."""
    stack = [(v, 1)]
    while stack:
        x, depth = stack.pop()
        if isinstance(x, str):
            _check_str(x, path)
        elif isinstance(x, (dict, list)):
            if depth > MAX_DEPTH:
                raise CodecError(path, f"JSON nested more than {MAX_DEPTH} deep")
            if isinstance(x, dict):
                for k, y in x.items():
                    _check_str(k, path)
                    stack.append((y, depth + 1))
            else:
                stack.extend((y, depth + 1) for y in x)


def _check_str(s, path):
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        raise CodecError(path, f"string {s[:40]!r} is not valid Unicode: it has an unpaired surrogate") from None


def _not_integer(v, prim, path):
    """The error for a number that is not written as an integer: loads gives a Decimal for a number with a fraction
    or exponent, for -0, and for very long integers"""
    if isinstance(v, Decimal) and v.is_zero() and v.is_signed():
        return CodecError(path, f"-0 is not an integer: write zero as 0")
    if isinstance(v, (Decimal, float)) and not isinstance(v, bool):
        return CodecError(path, f"{v} is not a {prim}: integers are written in range, without a fraction or exponent")
    return CodecError(path, f"expected an integer, got {v!r}")


def scalar_from_json(v, prim, path):
    if prim in ("double", "single"):
        return _float_from_json(v, path, prim == "single")
    if prim in ("cdouble", "csingle"):
        if not isinstance(v, dict) or set(v) != {"real", "imag"}:
            raise CodecError(path, 'expected {"real": ..., "imag": ...}')
        s = prim == "csingle"
        return complex(_float_from_json(v["real"], path + ".real", s), _float_from_json(v["imag"], path + ".imag", s))
    if prim == "bool":
        if not isinstance(v, bool):
            raise CodecError(path, f"expected true or false, got {v!r}")
        return v
    lo, hi = INT_RANGES[prim]
    if prim in ("int64", "uint64") and isinstance(v, int) and not isinstance(v, bool):
        # Readers accept plain JSON integers in the range every JSON parser keeps exactly
        if not -SAFE_INT <= v <= SAFE_INT:
            raise CodecError(path, f"{v} is outside the JSON integer range for {prim}; write it as a decimal string")
        n = v
    elif prim in ("int64", "uint64") and isinstance(v, str):
        if not DECIMAL_INT.fullmatch(v):
            raise CodecError(path, f"expected a {prim} as a decimal string, got {v!r}")
        # Bound the length before int(), which is slow, or refused, for very long strings
        if len(v) > 21:
            raise CodecError(path, f"{v[:30]} is out of range for {prim}")
        n = int(v)
    elif prim in ("int64", "uint64"):
        raise _not_integer(v, prim, path) if isinstance(v, (Decimal, float)) else CodecError(
            path, f"expected a {prim} as a decimal string, got {v!r}")
    else:
        if isinstance(v, bool) or not isinstance(v, int):
            raise _not_integer(v, prim, path)
        n = v
    if not lo <= n <= hi:
        raise CodecError(path, f"{n} is out of range for {prim}")
    return n


def b64_decode(s, path) -> bytes:
    """Strict base64: the standard alphabet, padded to a multiple of 4 characters, with no whitespace and the unused
    bits of the last character zero. Anything else is rejected."""
    if not isinstance(s, str):
        raise CodecError(path, "base64 must be a string")
    try:
        raw = base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        raise CodecError(path, "invalid base64") from None
    # Encoding again gives back s only for canonical base64, which checks the padding and the unused bits
    if base64.b64encode(raw).decode("ascii") != s:
        raise CodecError(path, "invalid base64: it must be padded, with the unused bits of the last character zero")
    return raw


def b64_to_array(s, prim, path):
    raw = b64_decode(s, path)
    dt = DTYPES[PRIMITIVES[prim]]
    if len(raw) % dt.itemsize:
        raise CodecError(path, f"{len(raw)} bytes is not a whole number of {prim}")
    if prim == "bool":
        # Any byte other than 0 is true
        return np.frombuffer(raw, dtype=np.uint8) != 0
    return np.frombuffer(raw, dtype=dt).copy()


def array_to_b64(a, prim):
    return base64.b64encode(np.ascontiguousarray(a, dtype=DTYPES[PRIMITIVES[prim]]).tobytes()).decode()


def b64_policy(b64=False, b64_array_length_threshold=None):
    """The base64 choice the encoders pass along: True to write all numeric data as $b64value, False for none, or an
    int, the array length threshold, to write only arrays longer than it. A threshold of None or below 0 is off."""
    if b64:
        return True
    if b64_array_length_threshold is None or b64_array_length_threshold < 0:
        return False
    return int(b64_array_length_threshold)


def use_b64(policy, count):
    """True if an array of count elements is written as $b64value under a policy from b64_policy"""
    if policy is True or policy is False:
        return policy
    return count > policy


class Codec:
    def __init__(self, registry: TypeRegistry):
        self.reg = registry

    # ================= types =================

    def kind(self, t: TypeDef, path=""):
        """The kind of t, as TypeRegistry.kind gives it, with an unknown type reported as a CodecError"""
        try:
            return self.reg.kind(t)
        except KeyError:
            raise CodecError(path, f"unknown type {t.base!r}") from None

    def parse_type(self, s, path="") -> TypeDef:
        """A "$type", checked against the grammar of type strings and the registry. Message types are not value
        types, and are left to the caller."""
        if not isinstance(s, str):
            raise CodecError(path, f"$type must be a string, got {s!r}")
        try:
            t = parse_type(s)
        except ValueError as ex:
            raise CodecError(path, str(ex)) from None
        if t.base != "varvalue" and self.kind(t, path) in ("struct", "enum") and t.array:
            raise CodecError(path, f"invalid type {s!r}: structures and enums cannot be arrays")
        return t

    # ================= JSON to element =================

    def from_json(self, v, t: TypeDef, path="", in_pod=False) -> Element:
        """Convert JSON to an element of type t. The element is named "value", as the bindings name it"""
        check_json(v, path)
        e = self._decode(v, t, path, in_pod)
        e.name = "value"
        return e

    @staticmethod
    def _type_allowed(stated: TypeDef, t: TypeDef, exact):
        """Whether an envelope may state stated where t is declared. Where t is an array, any length may be stated"""
        if stated == t:
            return True
        return (not exact and t.array == "array" and stated.array == "array" and stated.base == t.base
                and not t.container and not stated.container)

    def _unwrap(self, v, t, path, allow_b64, exact=False):
        """Remove an envelope. Returns (value, b64, stated) where one of value and b64 is None, and stated is the
        TypeDef of "$type", or None. With exact, "$type" must be t, even for an array."""
        if not is_envelope(v):
            return v, None, None
        for k in v:
            if not k.startswith("$"):
                raise CodecError(path, f"envelope has a property without $, {k!r}")
            if k in ROOT_KEYS:
                raise CodecError(path, f"{k} is only allowed at the document root")
        if ("$value" in v) == ("$b64value" in v):
            raise CodecError(path, "an envelope needs exactly one of $value and $b64value")
        stated = None
        if "$type" in v:
            stated = self.parse_type(v["$type"], path)
            if not self._type_allowed(stated, t, exact):
                raise CodecError(path, f"$type {v['$type']!r} does not match the declared type {str(t)!r}")
        if "$b64value" in v:
            if not allow_b64:
                raise CodecError(path, f"$b64value is not allowed for {t}")
            return None, v["$b64value"], stated
        if is_envelope(v["$value"]):
            raise CodecError(path, "an envelope cannot directly hold another envelope")
        return v["$value"], None, stated

    @staticmethod
    def _plain_element(x, path):
        """The elements of an array are always in plain form"""
        if is_envelope(x):
            raise CodecError(path, "the elements of an array cannot be envelopes")

    @staticmethod
    def _is_flat(v):
        """Whether a fixed multidim field is written as the flattened array, alone or in an envelope"""
        if is_envelope(v):
            return "$b64value" in v or isinstance(v.get("$value"), list)
        return isinstance(v, list)

    def _decode_flat_field(self, v, t, path):
        """A fixed multidim field of a pod given as its elements in column-major order. Fields of pods are
        stored without dims, so this gives the same element as the multidim form. An envelope may state the type of
        the field."""
        if is_envelope(v) and "$type" in v:
            if self.parse_type(v["$type"], path) != t:
                raise CodecError(path, f"$type {v['$type']!r} does not match the declared type {str(t)!r}")
            v = {k: x for k, x in v.items() if k != "$type"}
        flat = TypeDef(t.base, "array", (t.count,), False)
        return self._decode(v, flat, path, True)

    def _b64_allowed(self, t, path):
        if t.container:
            return False
        k = self.kind(t, path)
        # A multidimensional array is written with $value, which holds dims; its inner array may use $b64value
        return t.array != "multidim" and k in ("primitive", "namedarray")

    def _decode(self, v, t: TypeDef, path, in_pod) -> Element:
        if t.base == "varvalue" and not t.container and not t.array:
            return self._decode_varvalue(v, path)
        if in_pod and t.array == "multidim" and not t.varlen and not t.container and self._is_flat(v):
            return self._decode_flat_field(v, t, path)
        v, b64, stated = self._unwrap(v, t, path, self._b64_allowed(t, path))
        # Where an array states another length in its $type, the value must meet that length too
        lengths = (t,) if stated is None or stated == t else (t, stated)

        if t.container:
            if v is None:
                return Element(0)
            item = t.item()
            if t.container == "list":
                if not isinstance(v, list):
                    raise CodecError(path, "expected a list")
                # A loop, not a comprehension: before Python 3.12 a comprehension adds a stack frame to each level
                items = []
                for i, x in enumerate(v):
                    items.append(self._numbered(self._decode(x, item, f"{path}[{i}]", False), i))
                return Element(108, items)
            if not isinstance(v, dict):
                raise CodecError(path, "expected an object for a map")
            items = []
            for k, x in v.items():
                if t.container == "map_int32":
                    if not DECIMAL_INT.fullmatch(k) or len(k) > 11:
                        raise CodecError(path, f"map key {k!r} is not an int32")
                    n = int(k)
                    if not -2**31 <= n < 2**31:
                        raise CodecError(path, f"map key {k} is out of range")
                    items.append(self._numbered(self._decode(x, item, f"{path}.{k}", False), n))
                else:
                    key = unescape_key(k, path)
                    e = self._decode(x, item, f"{path}.{k}", False)
                    e.name = key
                    items.append(e)
            return Element(102 if t.container == "map_int32" else 103, items)

        kind = self.kind(t, path)
        if kind == "string":
            if not isinstance(v, str):
                raise CodecError(path, "expected a string")
            return Element(11, v)
        if kind == "primitive":
            return self._decode_numeric(v, b64, t, path, in_pod, lengths)
        if kind == "enum":
            return Element(7, np.array([self._decode_enum(v, path)], dtype="<i4"))
        if kind == "struct":
            if v is None:
                return Element(0)
            return Element(101, self._decode_fields(v, t.base, path, False), type_name=t.base)
        if kind == "pod":
            return self._decode_pod(v, t, path, in_pod, lengths)
        if kind == "namedarray":
            return self._decode_namedarray(v, b64, t, path, in_pod, lengths)
        raise CodecError(path, f"cannot decode {t}")

    @staticmethod
    def _numbered(e, n):
        e.name, e.number = None, n
        return e

    def _decode_varvalue(self, v, path):
        if v is None:
            return Element(0)
        if not is_envelope(v) or "$type" not in v:
            raise CodecError(path, 'a varvalue must be an envelope with "$type"')
        tname = v["$type"]
        if isinstance(tname, str) and (tname.startswith("$") or tname == "varvalue"):
            raise CodecError(path, f"{tname!r} is not allowed in a varvalue")
        t = self.parse_type(tname, path)
        # The envelope is checked against its own type
        return self._decode(v, t, path, False)

    @staticmethod
    def _check_length(n, t, path):
        if t.array == "array":
            limit = t.length[0] if t.length else 0
            if t.varlen and limit and n > limit:
                raise CodecError(path, f"{n} elements is more than the {limit} allowed by {t}")
            if not t.varlen and n != limit:
                raise CodecError(path, f"expected {limit} elements for {t}, got {n}")
        elif t.array is None and n != 1:
            raise CodecError(path, f"expected one value, got {n}")

    def _check_lengths(self, n, lengths, path):
        for t in lengths:
            self._check_length(n, t, path)

    def _decode_dims(self, v, t, path):
        if not isinstance(v, dict) or set(v) != {"dims", "array"}:
            raise CodecError(path, 'expected {"dims": [...], "array": ...}')
        dims = v["dims"]
        if not isinstance(dims, list) or not dims:
            raise CodecError(path + ".dims", "dims must be a non-empty list of uint32")
        dims = [scalar_from_json(d, "uint32", f"{path}.dims[{i}]") for i, d in enumerate(dims)]
        n = 1
        for d in dims:
            n *= d
        if n >= 2**32:
            raise CodecError(path + ".dims", "the product of dims is too large")
        if not t.varlen and tuple(dims) != tuple(t.length):
            raise CodecError(path + ".dims", f"expected dims {list(t.length)}")
        return dims, n

    @staticmethod
    def _inner_array(t):
        """The type of the "array" of a multidimensional array: the element type as a variable length array"""
        return TypeDef(t.base, "array", (0,), True)

    def _decode_numeric(self, v, b64, t, path, in_pod, lengths):
        prim = t.base
        code = PRIMITIVES[prim]
        if t.array == "multidim":
            dims, n = self._decode_dims(v, t, path)
            inner, inner_b64, _ = self._unwrap(v["array"], self._inner_array(t), path + ".array", True, exact=True)
            a = self._numeric_array(inner, inner_b64, prim, path + ".array")
            if len(a) != n:
                raise CodecError(path, f"array has {len(a)} elements but dims need {n}")
            if in_pod:
                # Fixed multidim fields of pods are stored as plain arrays
                return Element(code, a)
            return Element(117, [Element(8, np.array(dims, dtype="<u4"), name="dims"),
                                 Element(code, a, name="array")])
        if t.array is None and b64 is None:
            if isinstance(v, list):
                raise CodecError(path, f"expected a single {prim}")
            return Element(code, np.array([scalar_from_json(v, prim, path)], dtype=DTYPES[code]))
        a = self._numeric_array(v, b64, prim, path)
        self._check_lengths(len(a), lengths, path)
        return Element(code, a)

    def _numeric_array(self, v, b64, prim, path):
        if b64 is not None:
            return b64_to_array(b64, prim, path)
        if not isinstance(v, list):
            raise CodecError(path, f"expected an array of {prim}")
        vals = [scalar_from_json(x, prim, f"{path}[{i}]") for i, x in enumerate(v)]
        return np.array(vals, dtype=DTYPES[PRIMITIVES[prim]])

    @staticmethod
    def _decode_enum(v, path):
        """An enum is its number, an int32. Names are not accepted, and a number without a name is not an error"""
        if isinstance(v, (str, dict)):
            raise CodecError(path, f"an enum is written as its number, not {v!r}")
        return scalar_from_json(v, "int32", path)

    @staticmethod
    def _check_unknown(v, nt, path):
        """Properties that are not fields are ignored, whatever their value, so that documents written with a newer
        service definition can be read, but must have valid names: identifiers that are not keywords"""
        names = {f for f, _ in nt.fields}
        for k in v:
            if k not in names and not is_field_name(k):
                raise CodecError(path, f"{k!r} is not a valid field name")

    def _decode_fields(self, v, name, path, in_pod):
        nt = self.reg.get(name)
        if not isinstance(v, dict):
            raise CodecError(path, f"expected an object for {name}")
        self._plain_element(v, path)
        self._check_unknown(v, nt, path)
        out = []
        for f, ft in nt.fields:
            if f not in v:
                raise CodecError(path, f"missing field {f!r}")
            e = self._decode(v[f], ft, f"{path}.{f}" if path else f, in_pod)
            e.name = f
            out.append(e)
        return out

    def _pod_items(self, items, name, path):
        return [Element(109, self._decode_fields(x, name, f"{path}[{i}]", True), number=i)
                for i, x in enumerate(items)]

    def _decode_pod(self, v, t, path, in_pod, lengths):
        if t.array == "multidim":
            dims, n = self._decode_dims(v, t, path)
            # The array may be an envelope, but pods have no base64 form
            items, _, _ = self._unwrap(v["array"], self._inner_array(t), path + ".array", False, exact=True)
            if not isinstance(items, list) or len(items) != n:
                raise CodecError(path + ".array", f"expected {n} pods")
            arr = Element(110, self._pod_items(items, t.base, path + ".array"), type_name=t.base)
            if in_pod:
                return arr
            arr.name = "array"
            return Element(111, [Element(8, np.array(dims, dtype="<u4"), name="dims"), arr], type_name=t.base)
        if t.array is None:
            if v is None:
                raise CodecError(path, "a pod cannot be null")
            items = [v]
        else:
            if not isinstance(v, list):
                raise CodecError(path, f"expected an array of {t.base}")
            self._check_lengths(len(v), lengths, path)
            items = v
        return Element(110, self._pod_items(items, t.base, path), type_name=t.base)

    def _namedarray_flat(self, v, name, path):
        """The numeric elements of one namedarray, in field order. v is a plain namedarray: the value of an envelope,
        which cannot be an envelope itself, or an element of an array"""
        nt = self.reg.get(name)
        if not isinstance(v, dict):
            raise CodecError(path, f"expected an object for {name}")
        self._plain_element(v, path)
        self._check_unknown(v, nt, path)
        out = []
        for f, ft in nt.fields:
            if f not in v:
                raise CodecError(path, f"missing field {f!r}")
            fp = f"{path}.{f}"
            if ft.array == "multidim":
                raise CodecError(fp, "the fields of a namedarray cannot be multidimensional")
            # $b64value is not allowed for the fields of a namedarray, which is written in base64 only as a whole
            fv, _, stated = self._unwrap(v[f], ft, fp, False)
            if ft.array:
                if not isinstance(fv, list):
                    raise CodecError(fp, f"expected {ft.count} values")
                self._check_lengths(len(fv), (ft,) if stated is None else (ft, stated), fp)
                if ft.base in NUMERIC:
                    out.extend(scalar_from_json(x, ft.base, f"{fp}[{i}]") for i, x in enumerate(fv))
                else:
                    for i, x in enumerate(fv):
                        out.extend(self._namedarray_flat(x, ft.base, f"{fp}[{i}]"))
            elif ft.base in NUMERIC:
                out.append(scalar_from_json(fv, ft.base, fp))
            else:
                out.extend(self._namedarray_flat(fv, ft.base, fp))
        return out

    def _namedarray_array(self, v, b64, name, path):
        prim, k = self.reg.namedarray_layout(name)
        if b64 is not None:
            a = b64_to_array(b64, prim, path)
            if len(a) % k:
                raise CodecError(path, f"{len(a)} elements is not a whole number of {name}")
            return a, len(a) // k
        if not isinstance(v, list):
            raise CodecError(path, f"expected an array of {name}")
        flat = []
        for i, x in enumerate(v):
            flat.extend(self._namedarray_flat(x, name, f"{path}[{i}]"))
        return np.array(flat, dtype=DTYPES[PRIMITIVES[prim]]), len(v)

    def _decode_namedarray(self, v, b64, t, path, in_pod, lengths):
        prim, k = self.reg.namedarray_layout(t.base)
        code = PRIMITIVES[prim]
        if t.array == "multidim":
            dims, n = self._decode_dims(v, t, path)
            inner, inner_b64, _ = self._unwrap(v["array"], self._inner_array(t), path + ".array", True, exact=True)
            a, count = self._namedarray_array(inner, inner_b64, t.base, path + ".array")
            if count != n:
                raise CodecError(path, f"array has {count} elements but dims need {n}")
            arr = Element(115, [Element(code, a, name="array")], type_name=t.base)
            if in_pod:
                return arr
            arr.name = "array"
            return Element(116, [Element(8, np.array(dims, dtype="<u4"), name="dims"), arr], type_name=t.base)
        if t.array is None and b64 is None:
            if v is None:
                raise CodecError(path, "a namedarray cannot be null")
            a = np.array(self._namedarray_flat(v, t.base, path), dtype=DTYPES[code])
            count = 1
        else:
            a, count = self._namedarray_array(v, b64, t.base, path)
        self._check_lengths(count, lengths, path)
        return Element(115, [Element(code, a, name="array")], type_name=t.base)

    # ================= element to JSON =================

    def to_json(self, e: Element, t: TypeDef, b64=False, in_pod=False, b64_array_length_threshold=None):
        """Convert an element of type t to JSON. With b64, numeric and namedarray arrays are written as $b64value;
        scalars are always written in plain form. Otherwise, with
        b64_array_length_threshold, numeric and namedarray arrays with more elements than it are written as
        $b64value; None or a negative value turns it off"""
        return self._encode(e, t, b64_policy(b64, b64_array_length_threshold), in_pod, "")

    def _encode(self, e, t, b64, in_pod, path):
        if t.base == "varvalue" and not t.container and not t.array:
            if e.type == 0:
                return None
            vt = self.varvalue_type(e)
            inner = self._encode(e, vt, b64, False, path)
            if is_envelope(inner):
                return {"$type": str(vt), **inner}
            return {"$type": str(vt), "$value": inner}

        if t.container:
            if e.type == 0:
                return None
            item = t.item()
            # Loops, not comprehensions: before Python 3.12 a comprehension adds a stack frame to each level
            if t.container == "list":
                out = []
                for i, c in enumerate(e.data):
                    out.append(self._encode(c, item, b64, False, f"{path}[{i}]"))
                return out
            out = {}
            for c in e.data:
                key = str(self._index(c)) if t.container == "map_int32" else escape_key(c.name)
                out[key] = self._encode(c, item, b64, False, path)
            return out

        kind = self.kind(t, path)
        if kind == "string":
            return e.data
        if kind == "primitive":
            return self._encode_numeric(e, t, b64, in_pod)
        if kind == "enum":
            # Enums are written as their number
            return int(e.data[0])
        if kind == "struct":
            if e.type == 0:
                return None
            return self._encode_fields(e.data, t.base, b64, False)
        if kind == "pod":
            return self._encode_pod(e, t, b64, in_pod)
        if kind == "namedarray":
            return self._encode_namedarray(e, t, b64, in_pod)
        raise CodecError(path, f"cannot encode {t}")

    @staticmethod
    def _index(c):
        return c.number if c.number is not None else int(c.name)

    def _encode_fields(self, children, name, b64, in_pod):
        by_name = {c.name: c for c in children}
        out = {}
        for f, ft in self.reg.get(name).fields:
            out[f] = self._encode(by_name[f], ft, b64, in_pod, f)
        return out

    def _encode_numeric(self, e, t, b64, in_pod):
        prim = t.base
        if t.array == "multidim":
            if in_pod:
                dims, a = list(t.length), e.data
            else:
                dims, a = [int(x) for x in e.child("dims").data], e.child("array").data
            arr = {"$b64value": array_to_b64(a, prim)} if use_b64(b64, len(a)) else [scalar_to_json(x, prim) for x in a]
            return {"dims": dims, "array": arr}
        # Scalars are always written in plain form, as the C++ codec writes them
        if t.array is not None and use_b64(b64, len(e.data)):
            return {"$b64value": array_to_b64(e.data, prim)}
        if t.array is None:
            return scalar_to_json(e.data[0], prim)
        return [scalar_to_json(x, prim) for x in e.data]

    def _encode_pod(self, e, t, b64, in_pod):
        if t.array == "multidim":
            if in_pod:
                dims, arr = list(t.length), e
            else:
                dims, arr = [int(x) for x in e.child("dims").data], e.child("array")
            return {"dims": dims, "array": [self._encode_fields(c.data, t.base, b64, True) for c in arr.data]}
        items = [self._encode_fields(c.data, t.base, b64, True) for c in sorted(e.data, key=self._index)]
        return items[0] if t.array is None else items

    def _namedarray_objects(self, flat, name):
        """Split flat numeric elements into namedarray objects"""
        _, k = self.reg.namedarray_layout(name)
        return [self._namedarray_object(flat[i * k:(i + 1) * k], name) for i in range(len(flat) // k)]

    def _namedarray_object(self, flat, name):
        out, pos = {}, 0
        for f, ft in self.reg.get(name).fields:
            if ft.base in NUMERIC:
                if ft.array:
                    out[f] = [scalar_to_json(x, ft.base) for x in flat[pos:pos + ft.count]]
                    pos += ft.count
                else:
                    out[f] = scalar_to_json(flat[pos], ft.base)
                    pos += 1
            else:
                _, k = self.reg.namedarray_layout(ft.base)
                if ft.array:
                    out[f] = [self._namedarray_object(flat[pos + i * k:pos + (i + 1) * k], ft.base)
                              for i in range(ft.count)]
                    pos += k * ft.count
                else:
                    out[f] = self._namedarray_object(flat[pos:pos + k], ft.base)
                    pos += k
        return out

    def _encode_namedarray(self, e, t, b64, in_pod):
        prim, k = self.reg.namedarray_layout(t.base)
        if t.array == "multidim":
            if in_pod:
                dims, arr = list(t.length), e
            else:
                dims, arr = [int(x) for x in e.child("dims").data], e.child("array")
            flat = arr.child("array").data
            if use_b64(b64, len(flat) // k):
                inner = {"$b64value": array_to_b64(flat, prim)}
            else:
                inner = self._namedarray_objects(flat, t.base)
            return {"dims": dims, "array": inner}
        flat = e.child("array").data
        # Scalars are always written in plain form. The threshold counts namedarray elements, not numbers
        if t.array is not None and use_b64(b64, len(flat) // k):
            return {"$b64value": array_to_b64(flat, prim)}
        objs = self._namedarray_objects(flat, t.base)
        return objs[0] if t.array is None else objs

    def varvalue_type(self, e: Element) -> TypeDef:
        """The type a varvalue element is written with. Numbers are always arrays, as the bindings report them"""
        t = e.type
        if t == 11:
            return TypeDef("string")
        if t in DTYPES:
            return TypeDef(CODE_TO_NAME_NUMERIC[t], "array", (0,), True)
        if t == 101:
            return TypeDef(e.type_name)
        if t in (102, 103, 108):
            return TypeDef("varvalue", container={102: "map_int32", 103: "map_string", 108: "list"}[t])
        if t in (110, 115):
            return TypeDef(e.type_name, "array", (0,), True)
        if t in (111, 116):
            return TypeDef(e.type_name, "multidim", (), True)
        if t == 117:
            return TypeDef(CODE_TO_NAME_NUMERIC[e.child("array").type], "multidim", (), True)
        raise CodecError("", f"cannot store element type {t} in a varvalue")


CODE_TO_NAME_NUMERIC = {v: k for k, v in NUMERIC.items()}
