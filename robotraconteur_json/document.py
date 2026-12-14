"""Whole JSON documents: a value of any type, or a $message, $messageentry or $messageelement, at the root.

Values are the ones the Robot Raconteur Python bindings use (numpy arrays, structures from NewStructure, and so on).
The core packs and unpacks them, so named types must be registered with the node.
"""

import json
from decimal import Decimal
import re

import RobotRaconteur.RobotRaconteurPython as RRP
from RobotRaconteur import RobotRaconteurNode
from RobotRaconteur import RobotRaconteurPythonUtil as U
from RobotRaconteur.RobotRaconteurPythonUtil import VarValue

from .element import from_swig, to_swig
from .message_codec import (element_from_json, element_to_json, entry_from_json, entry_to_json, message_from_json,
                            message_to_json)
from .schema_gen import BASE, SCHEMA_PREFIX, VERSION
from .types import TypeRegistry, parse_type
from .value_codec import ROOT_KEYS, Codec, CodecError, check_json, is_envelope

ROBDEF_KEY = "$robotraconteur-robdef"
MESSAGE_TYPES = ("$message", "$messageentry", "$messageelement")


def _node(node):
    return RobotRaconteurNode.s if node is None else node


def _type_names(j, out):
    """Collect every $type in a JSON value"""
    if isinstance(j, dict):
        if isinstance(j.get("$type"), str):
            out.add(parse_type(j["$type"]).base if not j["$type"].startswith("$") else j["$type"])
        for v in j.values():
            _type_names(v, out)
    elif isinstance(j, list):
        for v in j:
            _type_names(v, out)
    return out


def encode(value, type=None, *, node=None, reg=None, b64=False, compact=False, robdefs=False,
           b64_array_length_threshold=None) -> dict:
    """A JSON document, as Python objects, holding value.

    value is a value of type (a type string such as "double[]" or "experimental.example.MyStruct"), or a
    VarValue with type "varvalue", whose own type becomes the document's $type, or a
    RobotRaconteur Message, MessageEntry or MessageElement, for which type is left out. With b64, numeric and
    namedarray arrays, and all numeric message element Data, are written as $b64value; other scalars are always
    written in plain form. Otherwise, with b64_array_length_threshold, numeric and namedarray arrays, and numeric
    message element Data, with more elements than it are written as $b64value, and shorter ones in plain form; the
    length of a namedarray array counts namedarray elements, and that of a multidimensional array all its elements.
    None or a negative value turns it off. With compact, message fields are written only where their flags are set. With robdefs, the
    service definitions needed to read the document are included in $robotraconteur-robdef. $schema is always
    written first, with the URI of the base schema, which gives the version of the encoding.
    """
    node = _node(node)
    reg = reg or TypeRegistry.from_node(node)
    if isinstance(value, RRP.Message):
        doc = {"$type": "$message", "$value": message_to_json(value, b64, compact, b64_array_length_threshold)}
    elif isinstance(value, RRP.MessageEntry):
        doc = {"$type": "$messageentry", "$value": entry_to_json(value, b64, compact, b64_array_length_threshold)}
    elif isinstance(value, RRP.MessageElement):
        doc = {"$type": "$messageelement",
               "$value": element_to_json(from_swig(value), b64, compact, b64_array_length_threshold)}
    else:
        if type is None:
            raise TypeError("type is required for a value")
        t = parse_type(type)
        if t.base == "varvalue" and not t.array and not t.container:
            if value is None:
                raise CodecError("", "the document root cannot be a null varvalue")
            if not isinstance(value, VarValue):
                raise TypeError("a varvalue must be a RobotRaconteur VarValue")
        e = from_swig(U.PackMessageElement(value, str(t), None, node))
        j = Codec(reg).to_json(e, t, b64, b64_array_length_threshold=b64_array_length_threshold)
        if is_envelope(j):
            # A varvalue, or a $b64value: the envelope becomes the root
            doc = {"$type": str(t), **j}
        else:
            doc = {"$type": str(t), "$value": j}
    head = {"$schema": BASE}
    if robdefs:
        names = reg.required_robdefs(_type_names(doc, set()))
        if names:
            head[ROBDEF_KEY] = [reg.robdefs[n] for n in names]
    return {**head, **doc}


def schema_version(doc):
    """The (major, minor) version given by the document's $schema, or None if it does not give one.

    $schema is compared as a string. Only a URI that starts with exactly https://robotraconteur.com/schemas/json/
    gives a version: the text after it must be <major>.<minor>/, each one or more decimal digits. Any minor version is
    accepted, since minor versions do not change the encoding. Any other string is the URI of another schema, and a
    document with no $schema or another schema is a version 1 document.

    Raises CodecError if $schema is not a string, or is a Robot Raconteur schema URI without a version or with a major
    version this package does not support.
    """
    if not isinstance(doc, dict) or "$schema" not in doc:
        return None
    uri = doc["$schema"]
    if not isinstance(uri, str):
        raise CodecError("$schema", "expected a URI string")
    if not uri.startswith(SCHEMA_PREFIX):
        return None
    m = re.match(r"([0-9]+)\.([0-9]+)/", uri[len(SCHEMA_PREFIX):])
    if not m:
        raise CodecError("$schema", f"no version in Robot Raconteur schema URI {uri!r}")
    if m.group(1) != VERSION.split(".")[0]:
        raise CodecError("$schema", f"unsupported version {m.group(1)}.{m.group(2)}; this reader supports {VERSION}")
    return int(m.group(1)), int(m.group(2))



def decode(doc, type=None, *, node=None, reg=None):
    """The value held by a JSON document, given as Python objects.

    A $schema under https://robotraconteur.com/schemas/json/ must have a supported major version; other $schema
    values are ignored. Service definitions in $robotraconteur-robdef that are not already registered with the node
    are registered. If type is given, the document's $type must match it. A $message, $messageentry or
    $messageelement document gives a RobotRaconteur Message, MessageEntry or MessageElement. With type "varvalue",
    any value type is accepted and the value is returned as a VarValue.
    """
    node = _node(node)
    if not isinstance(doc, dict) or not isinstance(doc.get("$type"), str):
        raise CodecError("", "the document root must be an envelope with $type")
    check_json(doc)
    for k in doc:
        if not k.startswith("$"):
            raise CodecError("", f"the root envelope has a property without $, {k!r}")
    schema_version(doc)
    if ROBDEF_KEY in doc:
        texts = doc[ROBDEF_KEY]
        if not isinstance(texts, list) or not all(isinstance(x, str) for x in texts):
            raise CodecError(ROBDEF_KEY, "expected a list of service definition strings")
        new = []
        names = set()
        for text in texts:
            d = RRP.ServiceDefinition()
            d.FromString(text)
            # Two embedded service definitions must not have the same name
            if d.Name in names:
                raise CodecError(ROBDEF_KEY, f"duplicate service definition {d.Name!r}")
            names.add(d.Name)
            if not node.IsServiceTypeRegistered(d.Name):
                new.append(text)
        if new:
            node.RegisterServiceTypes(new)
            reg = None
    reg = reg or TypeRegistry.from_node(node)
    codec = Codec(reg)

    tname = doc["$type"]
    want_varvalue = type == "varvalue"
    if want_varvalue and tname in MESSAGE_TYPES:
        raise CodecError("", f"{tname} is not a varvalue")
    if type is not None and not want_varvalue and (tname != type if tname.startswith("$") or type.startswith("$")
                             else codec.parse_type(tname) != parse_type(type)):
        raise CodecError("", f"$type {tname!r} does not match the expected type {type!r}")
    if tname in MESSAGE_TYPES:
        if "$value" not in doc or "$b64value" in doc:
            raise CodecError("", f"{tname} needs $value, and cannot be written in base64")
        if tname == "$message":
            return message_from_json(doc["$value"])
        if tname == "$messageentry":
            return entry_from_json(doc["$value"])
        return to_swig(element_from_json(doc["$value"]))
    if tname.startswith("$"):
        raise CodecError("", f"unknown $type {tname!r}")
    t = codec.parse_type(tname)
    if t.base == "varvalue" and not t.array and not t.container:
        raise CodecError("", "the document root $type must be the type of the value, not varvalue")
    # $schema and $robotraconteur-robdef belong to the root; every other envelope is checked to have neither
    root = {k: v for k, v in doc.items() if k not in ROOT_KEYS}
    e = codec.from_json(root, t)
    value = U.UnpackMessageElement(to_swig(e), str(t), None, node)
    return VarValue(value, str(t)) if want_varvalue else value


def dumps(value, type=None, *, node=None, reg=None, b64=False, compact=False, robdefs=False,
          b64_array_length_threshold=None, indent=None, **json_kwargs) -> str:
    """A JSON document holding value, as text. See encode; other keyword arguments go to json.dumps.

    indent None or negative writes the document on one line, with no spaces. 0 writes one element per line with no
    indentation, and a positive value indents each level by that many spaces; both write a space after each colon, and
    end the text with a newline, as text files in version control expect. The text is the same as the C++ codec
    writes, so that files do not change when written by the other codec.
    """
    doc = encode(value, type, node=node, reg=reg, b64=b64, compact=compact, robdefs=robdefs,
                 b64_array_length_threshold=b64_array_length_threshold)
    if indent is not None and indent < 0:
        indent = None
    json_kwargs.setdefault("separators", (",", ":") if indent is None else (",", ": "))
    text = json.dumps(doc, allow_nan=False, ensure_ascii=False, indent=indent, **json_kwargs)
    return text if indent is None else text + "\n"


def _no_duplicates(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise CodecError("", f"duplicate property name {k!r}")
        d[k] = v
    return d


def _parse_int(s):
    """JSON integers. -0 and very long integers are kept as Decimal: readers reject -0 as an integer, but read it as
    negative zero for a floating point number, and int() refuses very long strings"""
    if s == "-0" or len(s) > 40:
        return Decimal(s)
    return int(s)


def _no_constants(name):
    raise CodecError("", f"{name} is not JSON: write NaN and the infinities as strings")


def loads(text, type=None, *, node=None, reg=None):
    """The value held by a JSON document given as text. See decode. Duplicate property names are rejected."""
    try:
        # Decimals are kept exact, so that single values are rounded once, straight to single, and so that numbers
        # written with a fraction or exponent are not taken for integers
        doc = json.loads(text, object_pairs_hook=_no_duplicates, parse_float=Decimal, parse_int=_parse_int,
                         parse_constant=_no_constants)
    except RecursionError:
        raise CodecError("", "JSON nested too deeply") from None
    return decode(doc, type, node=node, reg=reg)

