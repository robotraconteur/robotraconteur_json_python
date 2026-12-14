"""Random JSON values of any Robot Raconteur type, written in the canonical form the encoder produces."""

import math
import random
import struct

import numpy as np

from robotraconteur_json.types import NUMERIC, TypeDef, TypeRegistry
from robotraconteur_json.value_codec import INT_RANGES, escape_key, scalar_to_json

SPECIAL_DOUBLES = [0.0, -0.0, math.nan, math.inf, -math.inf, 5e-324, 2.2250738585072014e-308, 1.7976931348623157e308,
                   0.1, 1 / 3, -1e-300, 2.0**53 + 2]
SPECIAL_SINGLES = [0.0, -0.0, math.nan, math.inf, -math.inf, 1e-45, 3.4028234663852886e38, 0.1, 1 / 3]
STRINGS = ["", "a", "héllo wörld", "日本語", "emoji 🤖", "quote \" backslash \\ newline \n tab \t", "\u0000nul",
           "$value", "%24", "$", "%"]
KEYS = ["a", "b", "key with spaces", "$value", "$type", "$units", "%24already", "%", "x.y", "", "ключ", "%%"]


class Gen:
    def __init__(self, reg: TypeRegistry, seed=0, max_depth=4):
        self.reg = reg
        self.r = random.Random(seed)
        self.max_depth = max_depth
        self.named = sorted(reg.types)

    # ---- scalars ----

    def number(self, prim):
        r = self.r
        if prim == "double":
            if r.random() < 0.3:
                x = r.choice(SPECIAL_DOUBLES)
            elif r.random() < 0.5:
                x = struct.unpack("<d", r.randbytes(8))[0]
            else:
                x = r.uniform(-1e3, 1e3)
            return x
        if prim == "single":
            if r.random() < 0.3:
                x = r.choice(SPECIAL_SINGLES)
            else:
                x = float(np.frombuffer(r.randbytes(4), dtype="<f4")[0])
            return float(np.float32(x))
        if prim in ("cdouble", "csingle"):
            p = "double" if prim == "cdouble" else "single"
            return complex(self.number(p), self.number(p))
        if prim == "bool":
            return r.random() < 0.5
        lo, hi = INT_RANGES[prim]
        return r.choice([lo, hi, 0, r.randint(lo, hi)])

    def scalar(self, prim):
        return scalar_to_json(self.number(prim), prim)

    def length(self, t: TypeDef):
        if t.array == "array":
            n = t.length[0] if t.length else 0
            if not t.varlen:
                return n
            return self.r.randint(0, n if n else 6)
        return 1

    def dims(self, t: TypeDef):
        if not t.varlen:
            return list(t.length)
        return [self.r.randint(0, 3) for _ in range(self.r.randint(1, 3))]

    # ---- values ----

    def value(self, t: TypeDef, depth=0, in_pod=False):
        r = self.r
        if t.container:
            if r.random() < 0.1:
                return None
            n = r.randint(0, 3) if depth < self.max_depth else 0
            item = t.item()
            if t.container == "list":
                return [self.value(item, depth + 1) for _ in range(n)]
            if t.container == "map_int32":
                keys = {r.choice([0, 1, -1, 2**31 - 1, -2**31, r.randint(-2**31, 2**31 - 1)]) for _ in range(n)}
                return {str(k): self.value(item, depth + 1) for k in keys}
            keys = {r.choice(KEYS) for _ in range(n)}
            return {escape_key(k): self.value(item, depth + 1) for k in keys}
        if t.base == "varvalue":
            return self.varvalue(depth)
        if t.base == "string":
            return r.choice(STRINGS)
        if t.base in NUMERIC:
            if t.array == "multidim":
                dims = self.dims(t)
                return {"dims": dims, "array": [self.scalar(t.base) for _ in range(int(np.prod(dims)))]}
            if t.array:
                return [self.scalar(t.base) for _ in range(self.length(t))]
            return self.scalar(t.base)
        nt = self.reg.get(t.base)
        if nt.kind == "enum":
            # Enums are written as their number. A number without a name is allowed too
            return r.choice(list(nt.values.values()) + [12345])
        if nt.kind == "struct":
            if r.random() < 0.1 or depth >= self.max_depth:
                return None
            return {f: self.value(ft, depth + 1) for f, ft in nt.fields}
        # pods and namedarrays
        if t.array == "multidim":
            dims = self.dims(t)
            return {"dims": dims, "array": [self.fields(nt, depth) for _ in range(int(np.prod(dims)))]}
        if t.array:
            return [self.fields(nt, depth) for _ in range(self.length(t))]
        return self.fields(nt, depth)

    def fields(self, nt, depth):
        return {f: self.value(ft, depth + 1, True) for f, ft in nt.fields}

    def varvalue(self, depth):
        r = self.r
        if r.random() < 0.1:
            return None
        choices = ["num", "string", "md"]
        if depth < self.max_depth:
            choices += ["list", "map_string", "map_int32", "named", "named"]
        c = r.choice(choices)
        if c == "num":
            t = TypeDef(r.choice(list(NUMERIC)), "array", (0,), True)
        elif c == "md":
            t = TypeDef(r.choice(list(NUMERIC)), "multidim", (), True)
        elif c == "string":
            t = TypeDef("string")
        elif c in ("list", "map_string", "map_int32"):
            t = TypeDef("varvalue", container=c)
        else:
            nt = self.reg.get(r.choice(self.named))
            if nt.kind == "enum":
                # Enums are sent as int32, so they read back as int32[]
                t = TypeDef("int32", "array", (0,), True)
            elif nt.kind == "struct":
                t = TypeDef(nt.name)
            else:
                t = TypeDef(nt.name, *r.choice([("array", (0,), True), ("multidim", (), True)]))
        v = self.value(t, depth + 1)
        if t.base == "varvalue" and v is None:
            v = []  if t.container == "list" else {}
        if self.reg.types.get(t.base) is not None and self.reg.get(t.base).kind == "struct" and v is None:
            v = self.fields(self.reg.get(t.base), depth + 1)
        return {"$type": str(t), "$value": v}
