"""Robot Raconteur types for the JSON codec.

Service definitions are parsed with the core parser through the Python bindings, then copied into the plain
classes here, so that the codec does not depend on SWIG objects.
"""

import re
from dataclasses import dataclass, field
from typing import Optional

import RobotRaconteur.RobotRaconteurPython as RRP

# Numeric and string primitives by name, with their data type codes
PRIMITIVES = {
    "double": 1, "single": 2, "int8": 3, "uint8": 4, "int16": 5, "uint16": 6, "int32": 7, "uint32": 8,
    "int64": 9, "uint64": 10, "string": 11, "cdouble": 12, "csingle": 13, "bool": 14,
}
NUMERIC = {k: v for k, v in PRIMITIVES.items() if k != "string"}
CODE_TO_NAME = {v: k for k, v in PRIMITIVES.items()}

NAME_RE = r"[a-zA-Z](?:[a-zA-Z0-9_]*[a-zA-Z0-9])?"
# A VALUE_TYPE of the service definition grammar, with named types fully qualified. Lengths and dimensions are greater
# than zero without leading zeros, and a trailing comma is written only after a single dimension, as in double[3,].
TYPE_RE = re.compile(
    r"(?P<base>" + NAME_RE + r"(?:\." + NAME_RE + r")*)"
    r"(?:\[(?P<arr>[1-9][0-9]*[-,]?|\*|[1-9][0-9]*(?:,[1-9][0-9]*)+)?\])?"
    r"(?:\{(?P<cont>list|int32|string)\})?")

# The keywords of service definitions, which cannot be names, such as the names of fields
KEYWORDS = frozenset(
    "object end option service struct import implements field property function event objref pipe callback wire "
    "memory void int8 uint8 int16 uint16 int32 uint32 int64 uint64 single double string varvalue varobject exception "
    "using constant enum pod namedarray cdouble csingle bool stdver".split())

# Other names that service definitions reserve: these names, and names that start with these prefixes in any upper and
# lower case combination
RESERVED_NAMES = frozenset(("this", "self", "Me"))
RESERVED_PREFIXES = ("rr", "robotraconteur", "get_", "set_", "async_")


def is_reserved_name(name) -> bool:
    """Whether name is a keyword or another name that service definitions reserve"""
    return name in KEYWORDS or name in RESERVED_NAMES or name.lower().startswith(RESERVED_PREFIXES)


@dataclass(frozen=True)
class TypeDef:
    """A value type: a base type name, with optional array and container. Named bases are fully qualified"""
    base: str
    array: Optional[str] = None          # None, "array" or "multidim"
    length: tuple = ()                   # array length, or multidim dims
    varlen: bool = False                 # variable length array, or [*]
    container: Optional[str] = None      # None, "list", "map_int32" or "map_string"

    def item(self):
        """The type of the items of a container"""
        return TypeDef(self.base, self.array, self.length, self.varlen, None)

    def scalar(self):
        """The type without array or container"""
        return TypeDef(self.base)

    def __str__(self):
        s = self.base
        if self.array == "array":
            if self.varlen:
                s += f"[{self.length[0]}-]" if self.length and self.length[0] else "[]"
            else:
                s += f"[{self.length[0]}]"
        elif self.array == "multidim":
            if self.varlen:
                s += "[*]"
            elif len(self.length) == 1:
                s += f"[{self.length[0]},]"
            else:
                s += "[" + ",".join(str(x) for x in self.length) + "]"
        if self.container:
            s += {"list": "{list}", "map_int32": "{int32}", "map_string": "{string}"}[self.container]
        return s

    @property
    def count(self):
        """The fixed or maximum element count of an array, or None if it has no limit"""
        if self.array is None:
            return 1
        if self.array == "array":
            return self.length[0] if self.length and self.length[0] else None
        if self.varlen:
            return None
        n = 1
        for d in self.length:
            n *= d
        return n


def parse_type(s: str) -> TypeDef:
    """Parse a type string, as written in a "$type": a primitive or a fully qualified named type, with an optional
    array and container. Whether a named type exists, and may be an array, is left to the registry."""
    m = TYPE_RE.fullmatch(s) if isinstance(s, str) else None
    if not m:
        raise ValueError(f"invalid type {s!r}")
    base = m.group("base")
    if base not in PRIMITIVES and base != "varvalue" and "." not in base:
        raise ValueError(f"invalid type {s!r}: named types must be fully qualified")
    if base in ("string", "varvalue") and "[" in s:
        raise ValueError(f"invalid type {s!r}: {base} cannot be an array")
    arr = m.group("arr")
    array, length, varlen = None, (), False
    if "[" in s:
        if arr is None:
            array, length, varlen = "array", (0,), True
        elif arr == "*":
            array, varlen = "multidim", True
        elif "," in arr:
            array, length = "multidim", tuple(int(x) for x in arr.split(",") if x)
        elif arr.endswith("-"):
            array, length, varlen = "array", (int(arr[:-1]),), True
        else:
            array, length = "array", (int(arr),)
    cont = {None: None, "list": "list", "int32": "map_int32", "string": "map_string"}[m.group("cont")]
    return TypeDef(m.group("base"), array, length, varlen, cont)


@dataclass
class NamedType:
    """A structure, pod, namedarray or enum"""
    kind: str                     # "struct", "pod", "namedarray" or "enum"
    name: str                     # fully qualified
    fields: list = field(default_factory=list)     # [(name, TypeDef)] with resolved names
    values: dict = field(default_factory=dict)     # enum: name -> value


class TypeRegistry:
    """The service definitions available for decoding"""

    def __init__(self):
        self.types = {}
        self.robdefs = {}
        self.imports = {}

    @classmethod
    def from_node(cls, node=None):
        """A registry holding the service types registered with a node, by default RobotRaconteurNode.s.

        Types the bindings cannot return, such as the compiled-in RobotRaconteurServiceIndex, are left out.
        """
        if node is None:
            from RobotRaconteur import RobotRaconteurNode
            node = RobotRaconteurNode.s
        texts = []
        for n in node.GetRegisteredServiceTypes():
            try:
                texts.append(node.GetServiceType(n).ToString())
            except Exception:
                continue
        reg = cls()
        reg.add_robdefs(texts)
        return reg

    def add_robdefs(self, texts):
        defs = []
        for text in texts:
            d = RRP.ServiceDefinition()
            d.FromString(text)
            self.robdefs[d.Name] = text
            self.imports[d.Name] = list(d.Imports)
            defs.append(d)
        # Register all names first, so that fields can be resolved across definitions
        for d in defs:
            for kind, entries in (("struct", d.Structures), ("pod", d.Pods), ("namedarray", d.NamedArrays)):
                for i in range(len(entries)):
                    self.types[f"{d.Name}.{entries[i].Name}"] = NamedType(kind, f"{d.Name}.{entries[i].Name}")
            for i in range(len(d.Enums)):
                e = d.Enums[i]
                # Indexing this vector fails in the bindings, but iterating works
                self.types[f"{d.Name}.{e.Name}"] = NamedType(
                    "enum", f"{d.Name}.{e.Name}", values={v.Name: v.Value for v in e.Values})
        for d in defs:
            using = {}
            for i in range(len(d.Using)):
                u = d.Using[i]
                using[u.UnqualifiedName] = u.QualifiedName
            for entries in (d.Structures, d.Pods, d.NamedArrays):
                for i in range(len(entries)):
                    e = entries[i]
                    nt = self.types[f"{d.Name}.{e.Name}"]
                    members = e.Members
                    for j in range(len(members)):
                        m = members[j]
                        nt.fields.append((m.Name, self._convert(m.Type, d.Name, using)))

    def _convert(self, t, def_name, using) -> TypeDef:
        if t.Type == RRP.DataTypes_namedtype_t:
            base = self._resolve(t.TypeString, def_name, using)
        elif t.Type == RRP.DataTypes_varvalue_t:
            base = "varvalue"
        else:
            base = CODE_TO_NAME[t.Type]
        array = {RRP.DataTypes_ArrayTypes_none: None, RRP.DataTypes_ArrayTypes_array: "array",
                 RRP.DataTypes_ArrayTypes_multidimarray: "multidim"}[t.ArrayType]
        length = tuple(t.ArrayLength[i] for i in range(len(t.ArrayLength)))
        cont = {RRP.DataTypes_ContainerTypes_none: None, RRP.DataTypes_ContainerTypes_list: "list",
                RRP.DataTypes_ContainerTypes_map_int32: "map_int32",
                RRP.DataTypes_ContainerTypes_map_string: "map_string"}[t.ContainerType]
        return TypeDef(base, array, length, bool(t.ArrayVarLength), cont)

    def _resolve(self, name, def_name, using):
        if "." in name:
            return name
        if f"{def_name}.{name}" in self.types:
            return f"{def_name}.{name}"
        if name in using:
            return using[name]
        raise KeyError(f"cannot resolve type {name!r} in {def_name}")

    def required_robdefs(self, names):
        """The names of the service definitions that define the given type names, and of everything they import"""
        todo = [n.rsplit(".", 1)[0] for n in names if "." in n]
        found = []
        while todo:
            d = todo.pop()
            if d in found or d not in self.robdefs:
                continue
            found.append(d)
            todo += self.imports[d]
        return sorted(found)

    def get(self, name) -> NamedType:
        try:
            return self.types[name]
        except KeyError:
            raise KeyError(f"unknown type {name!r}") from None

    def kind(self, t: TypeDef) -> str:
        """"primitive", "string", "varvalue", or the kind of a named type"""
        if t.base in NUMERIC:
            return "primitive"
        if t.base in ("string", "varvalue"):
            return t.base
        return self.get(t.base).kind

    def namedarray_layout(self, name):
        """The element type and the number of elements of a namedarray"""
        prim, count = None, 0
        for _, ft in self.get(name).fields:
            n = ft.count
            if ft.base in NUMERIC:
                p = ft.base
            else:
                p, k = self.namedarray_layout(ft.base)
                n *= k
            if prim is not None and p != prim:
                raise ValueError(f"namedarray {name} mixes {prim} and {p}")
            prim = p
            count += n
        return prim, count
