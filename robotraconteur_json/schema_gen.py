"""Generate a JSON Schema for the documents of one Robot Raconteur type, built from the $defs of the base schema.

This follows the rules of "Generated Schemas" in json_encoding.md, as schema/robdef_schema.py of
robotraconteur_standards implements them, with the types taken from a TypeRegistry.
"""

from .types import NUMERIC, TypeDef, TypeRegistry

# The version of the encoding, and the $id of the base schema, which documents give in $schema
VERSION = "1.0"
SCHEMA_PREFIX = "https://robotraconteur.com/schemas/json/"
BASE = f"{SCHEMA_PREFIX}{VERSION}/robotraconteur.schema.json"

# The "$type" of an array and of a multidimensional array, after the name of the element type
ARRAY_SUFFIX = r"\[[0-9]*-?\]"
MULTIDIM_SUFFIX = r"\[(?:\*|[0-9]+,[0-9,]*)\]"


def ref(name):
    return {"$ref": f"{BASE}#/$defs/{name}"}


def _pattern(name):
    """A regular expression that matches a type or service definition name"""
    return name.replace(".", r"\.")


# Every schema object that uses a keyword for one JSON type, such as "properties", "items" or "pattern", also states that
# type, so that validators with a strict mode, such as Ajv, accept the schema. Lists and maps may be null, so their items
# are checked in an "anyOf" with null.

def _string_pattern(regex):
    return {"type": "string", "pattern": regex}


def _list_of(item):
    return {"anyOf": [{"type": "null"}, {"type": "array", "items": item}]}


def _map_of(item):
    return {"anyOf": [{"type": "null"}, {"type": "object", "additionalProperties": item}]}


class SchemaGenerator:
    """unknown_types says what a varvalue whose type is a name that the service definitions checked do not define
    does: "accept" it without checking its value, the default, or "reject" it."""

    def __init__(self, registry: TypeRegistry, unknown_types="accept"):
        if unknown_types not in ("accept", "reject"):
            raise ValueError('unknown_types must be "accept" or "reject"')
        self.reg = registry
        self.unknown_types = unknown_types
        self.defs = {}
        # The service definitions whose named types a varvalue is checked for. All of them, until document() gives
        # the type of the document.
        self.services = sorted(registry.robdefs)

    def document(self, t: TypeDef):
        """A schema for a document whose root holds a value of type t"""
        if t.base == "varvalue" and not t.container and not t.array:
            raise ValueError('"varvalue" is not a concrete type')
        self.defs = {}
        if "." in t.base:
            self.services = self._scope(t.base.rsplit(".", 1)[0])
        else:
            self.services = sorted(self.reg.robdefs)
        s = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": str(t),
            "description": f"Robot Raconteur JSON documents of type {t}.",
            "$ref": BASE,
            "type": "object",
        }
        if not self._b64(t):
            s["required"] = ["$value"]
        s["properties"] = {"$type": {"const": str(t)}, "$value": self.plain(t)}
        if self.defs:
            s["$defs"] = {k: self.defs[k] for k in sorted(self.defs)}
        return s

    def _scope(self, service):
        """A service definition and those it imports, directly or not"""
        found, todo = [], [service]
        while todo:
            name = todo.pop()
            if name in self.reg.robdefs and name not in found:
                found.append(name)
                todo.extend(self.reg.imports.get(name, ()))
        return found

    def _kind(self, t: TypeDef):
        return "number" if t.base in NUMERIC else self.reg.kind(t)

    # ---- a value where it may be an envelope ----

    def value(self, t: TypeDef, field_of=None):
        """The plain form of t, or an envelope holding it. field_of is "pod" or "namedarray" for their fields"""
        if t.base == "varvalue" and not t.container and not t.array:
            return self._varvalue()
        plain = self.plain(t, field_of)
        b64 = self._b64(t)
        if field_of == "pod" and self._flat_multidim(t) and self._kind(t) != "pod":
            b64 = True    # the flattened array of a fixed size multidimensional field
        if field_of == "namedarray":
            b64 = False   # a namedarray is written in base64 as a whole, not field by field
        type_test = {"const": str(t)}
        if t.array == "array" and not t.container:
            # The "$type" of an array may state any length: the value is checked against the declared type
            type_test = _string_pattern("^" + _pattern(t.base) + ARRAY_SUFFIX + "$")
        return self._either(plain, type_test, b64)

    @staticmethod
    def _either(plain, type_test, b64):
        if isinstance(type_test, str):
            type_test = {"const": type_test}
        env = {**ref("envelope" if b64 else "valueEnvelope"), "type": "object",
               "properties": {"$type": type_test, "$value": plain}}
        return {"anyOf": [plain, env]}

    @staticmethod
    def _flat_multidim(t):
        return t.array == "multidim" and not t.varlen and not t.container

    def _b64(self, t):
        if t.container or t.array == "multidim" or t.base in ("string", "varvalue"):
            return False
        return self._kind(t) in ("number", "namedarray")

    # ---- the plain form of a type ----

    def plain(self, t: TypeDef, field_of=None):
        if t.container:
            item = self.value(t.item())
            if t.container == "list":
                return {**ref("list"), **_list_of(item)}
            return {**ref("mapInt32" if t.container == "map_int32" else "mapString"), **_map_of(item)}
        element = self._element(t)
        if t.array is None:
            return element
        if t.array == "array":
            s = {**ref("array"), "type": "array", "items": element}
            n = t.length[0] if t.length else 0
            if n:
                if not t.varlen:
                    s["minItems"] = n
                s["maxItems"] = n
            return s
        inner = {"type": "array", "items": element}
        # The array may be in an envelope, whose $type is the element type as a variable length array, with base64
        # for numbers and namedarrays
        s = {**ref("multidimarray"), "type": "object",
             "properties": {"array": self._either(inner, t.base + "[]", self._kind(t) != "pod")}}
        if t.varlen:
            return s
        inner.update(minItems=t.count, maxItems=t.count)
        s["properties"]["dims"] = {"const": list(t.length)}
        if field_of == "pod":
            # A fixed size multidimensional field of a pod may be the flattened array alone. Fields of a namedarray
            # cannot be multidimensional.
            return {"anyOf": [s, inner]}
        return s

    def _element(self, t: TypeDef):
        if t.base in NUMERIC or t.base == "string":
            return ref(t.base)
        if t.base == "varvalue":
            return self._varvalue()
        self._define(t.base)
        return {"$ref": f"#/$defs/{t.base}"}

    def _define(self, name):
        if name in self.defs:
            return
        nt = self.reg.get(name)
        if nt.kind == "enum":
            self.defs[name] = ref("enumValue")
            return
        s = self.defs[name] = {**ref("structure" if nt.kind == "struct" else nt.kind),
                               "type": ["object", "null"] if nt.kind == "struct" else "object"}
        field_of = None if nt.kind == "struct" else nt.kind
        s["properties"] = {f: self.value(ft, field_of) for f, ft in nt.fields}
        s["required"] = [f for f, _ in nt.fields]

    # ---- varvalue ----

    def _names(self, service):
        return sorted(n for n in self.reg.types if n.rsplit(".", 1)[0] == service)

    def _varvalue(self):
        """A varvalue, with its value checked where its type is a named type of the service definitions in scope"""
        r = {"$ref": "#/$defs/varvalue"}
        if "varvalue" in self.defs:
            return r
        s = self.defs["varvalue"] = {**ref("varvalue"), "type": ["object", "null"]}
        rules = s["allOf"] = []

        def rule(type_test, then):
            rules.append({"if": {"required": ["$type"], "properties": {"$type": type_test}}, "then": then})

        rule({"const": "varvalue{list}"}, {"properties": {"$value": _list_of(r)}})
        rule({"const": "varvalue{int32}"}, {"properties": {"$value": _map_of(r)}})
        rule({"const": "varvalue{string}"}, {"properties": {"$value": _map_of(r)}})
        for service in self.services:
            names = self._names(service)
            if self.unknown_types == "reject":
                # A type of this service definition must be one that it defines
                known = "|".join(_pattern(n) for n in names)
                rule(_string_pattern("^" + _pattern(service) + r"\.[a-zA-Z0-9_]+(?:\[|\{|$)"),
                     {"properties": {"$type": _string_pattern("^(?:" + known + r")(?:\[|\{|$)") if names else False}})
            # Otherwise a type that the service definition does not define, such as one that a newer version of it
            # adds, has no rule here, and is accepted without being checked
            for name in names:
                self._varvalue_rules(name, rule)
        return r

    def _varvalue_rules(self, name, rule):
        """The rules for a varvalue whose type is a named type, or an array or container of it"""
        kind = self.reg.get(name).kind
        self._define(name)
        element = {"$ref": f"#/$defs/{name}"}
        # The forms of the type: the end of its "$type", its plain form, and whether it has a base64 form
        forms = [("", element, kind == "namedarray")]
        if kind in ("pod", "namedarray"):
            array = {"type": "array", "items": element}
            multidim = {**ref("multidimarray"), "type": "object",
                        "properties": {"array": self._either(array, name + "[]", kind != "pod")}}
            forms.append((ARRAY_SUFFIX, array, kind == "namedarray"))
            forms.append((MULTIDIM_SUFFIX, multidim, False))
        else:
            # Structures and enums cannot be arrays
            rule(_string_pattern("^" + _pattern(name) + r"\["), {"properties": {"$type": False}})
        for suffix, plain, b64 in forms:
            type_pattern = "^" + _pattern(name) + suffix
            then = {"properties": {"$value": plain}}
            if not b64:
                then["required"] = ["$value"]
            rule(_string_pattern(type_pattern + "$"), then)
            # The items of a list or map may be envelopes
            env = {**ref("envelope" if b64 else "valueEnvelope"), "type": "object",
                   "properties": {"$type": _string_pattern(type_pattern + "$"), "$value": plain}}
            item = {"anyOf": [plain, env]}
            rule(_string_pattern(type_pattern + r"\{list\}$"), {"properties": {"$value": _list_of(item)}})
            rule(_string_pattern(type_pattern + r"\{(?:int32|string)\}$"),
                 {"properties": {"$value": _map_of(item)}})
