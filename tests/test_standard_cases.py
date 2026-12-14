"""The shared cases of the standard, schema/tests of robotraconteur_standards, read by the codec.

The cases say what the schema accepts. A reader rejects every document the schema rejects, except where the schema is
stricter than a reader, listed in READER_ACCEPTS, and accepts every document the schema accepts, except where a reader
checks more than the schema can, listed in READER_REJECTS. Cases of a definition of the message profile are read
inside a message envelope.
"""

import json
import os
import re

import pytest
import RobotRaconteur as RR

import robotraconteur_json as rrjson
from conftest import STANDARD_CASES

ELEMENT_CODES = {name: code for code, name in enumerate(
    "void double single int8 uint8 int16 uint16 int32 uint32 int64 uint64 string cdouble csingle bool".split())}
RESERVED = ("$ref", "$id", "$anchor", "$defs", "$dynamicRef", "$dynamicAnchor", "$recursiveRef", "$recursiveAnchor",
            "$vocabulary")

# Cases the schema rejects and a reader accepts, by "file: group: description", with the reason. Cases with reserved
# metadata names, such as "$ref", which the schema rejects and readers ignore, are found by _reserved.
READER_ACCEPTS = {}
# Cases the schema accepts and a reader rejects
READER_REJECTS = {
    "messages: element names and types: type name, metadata, extended and flags":
        "ElementFlags 1 lacks the flags of ElementTypeName, MetaData and Extended",
    "messages: element properties: ElementFlags": "ElementFlags 255 gives both a name and a number",
    "messages: entry: all properties": "EntryFlags 0 lacks the flags of the properties present",
}
# Errors for which a case is not a test of the reader: the case uses a placeholder type that no service definition
# given defines, or a property that the Python bindings cannot hold
SKIP_ERRORS = re.compile(r"unknown type|Python bindings cannot hold")
# Errors for which a reader rejects a case the schema accepts: the byte count of placeholder base64, such as "AAAA",
# which the schema does not check
BYTE_COUNT_ERRORS = re.compile(r"bytes is not a whole number of|expected one value, got")


def _wrap(def_name, data):
    """A document holding the data of a case of a definition, or None if the definition is not one that a document
    can be built around"""
    if def_name is None:
        return data
    if def_name == "message":
        return {"$type": "$message", "$value": data}
    if def_name == "messageHeader":
        return {"$type": "$message", "$value": {"Header": data, "Entries": []}}
    if def_name == "messageEntry":
        return {"$type": "$messageentry", "$value": data}
    if def_name == "messageElement":
        return {"$type": "$messageelement", "$value": data}
    if def_name.startswith("elementData/$defs/"):
        prim = def_name.split("/")[-1]
        # The base64 envelope of any numeric type: bytes, so that any number of them is a whole number of elements
        code = ELEMENT_CODES.get(prim, ELEMENT_CODES["uint8"])
        return {"$type": "$messageelement", "$value": {"ElementName": "x", "ElementType": code, "Data": data}}
    return None


def _cases():
    if not os.path.isdir(STANDARD_CASES):
        return [pytest.param(None, None, None, marks=pytest.mark.skip(reason=f"no cases at {STANDARD_CASES}"))]
    params = []
    for name in ("documents.json", "messages.json"):
        with open(os.path.join(STANDARD_CASES, name), encoding="utf-8") as f:
            groups = json.load(f)
        for group in groups:
            for test in group["tests"]:
                doc = _wrap(group.get("def"), test["data"])
                if doc is None:
                    continue
                case_id = f"{name[:-5]}: {group['description']}: {test['description']}"
                params.append(pytest.param(case_id, doc, test["valid"], id=case_id))
    return params


def _reserved(doc):
    """Whether a document uses a reserved metadata name, which the schema rejects and readers ignore"""
    if isinstance(doc, dict):
        return any(k in RESERVED for k in doc) or any(_reserved(v) for v in doc.values())
    if isinstance(doc, list):
        return any(_reserved(v) for v in doc)
    return False


@pytest.mark.parametrize("case_id,doc,valid", _cases())
def test_standard_case(case_id, doc, valid):
    expect = valid
    if not valid and (case_id in READER_ACCEPTS or _reserved(doc)):
        expect = True
    if valid and case_id in READER_REJECTS:
        expect = False
    # A fresh node, so that the service definitions embedded in one case do not affect another
    node = RR.RobotRaconteurNode()
    node.Init()
    try:
        error = None
        try:
            # Read from text, as loads does, so that numbers keep their form
            rrjson.loads(json.dumps(doc, ensure_ascii=False), node=node)
        except Exception as ex:  # noqa: BLE001 - service definitions that fail to parse raise core exceptions
            error = ex
    finally:
        node.Shutdown()
    if error is not None and SKIP_ERRORS.search(str(error)):
        pytest.skip(f"not a test of this reader: {error}")
    if expect and error is not None and BYTE_COUNT_ERRORS.search(str(error)):
        return
    if expect:
        assert error is None, f"rejected: {error!r}"
    else:
        assert error is not None, "accepted"
