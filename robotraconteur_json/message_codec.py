"""The $message, $messageentry and $messageelement forms of the JSON Message Profile.

A field is written when its flag is set, so the flags can usually be derived from the fields present, and are only
written when they cannot. The flags are those of message version 4. With compact=True, empty strings are left out for
readability; the message then reads back the same, but version 4 serialization may differ, since it depends on the
flags.

The objects of a message are closed: readers reject any property not defined for them. Stated flags must include the
flag of every property present.

Robot Raconteur Core writes version 2 messages only when they have the version 2 flags, and libraries that support only
version 2 write no flags. So, as for a reader that holds messages independently of the serialization version, where a
header, entry or element states no flags, the reader uses the flags derived from the properties present together with
the version 2 flags, leaving out a _STR flag where only the matching _CODE property is present. Writers state the flags
only when they differ from these, so messages that Core builds, which start with the version 2 flags, are written
without flags.
"""

import base64
import re

import numpy as np
import RobotRaconteur.RobotRaconteurPython as RRP

from .element import (DTYPES, EXTENDED, META_INFO, NAME_CODE, NAME_STR, NESTED, NUMBER, TYPE_NAME_CODE,
                      TYPE_NAME_STR, Element, from_swig, to_swig)
from .types import CODE_TO_NAME
from .value_codec import (ROOT_KEYS, CodecError, array_to_b64, b64_decode, b64_policy, b64_to_array, check_json,
                          scalar_from_json, scalar_to_json, use_b64)

SENDABLE = set(range(0, 15)) | NESTED
NODE_ID = re.compile(r"\{?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}?")

# The properties of each object of a message, with the form of their values
HEADER_PROPS = {
    "MessageFlags": "uint8", "SenderNodeID": "nodeid", "ReceiverNodeID": "nodeid", "SenderNodeName": "string",
    "ReceiverNodeName": "string", "SenderEndpoint": "uint32", "ReceiverEndpoint": "uint32", "Priority": "uint16",
    "MetaData": "string", "MessageID": "uint16", "MessageResID": "uint16", "StringTable": "stringtable",
    "Extended": "base64",
}
ENTRY_PROPS = {
    "EntryFlags": "uint8", "EntryType": "uint16", "ServicePath": "string", "ServicePathCode": "uint32",
    "MemberName": "string", "MemberNameCode": "uint32", "RequestID": "uint32", "Error": "uint16", "MetaData": "string",
    "Extended": "base64", "Elements": "array",
}
ELEMENT_PROPS = {
    "ElementFlags": "uint8", "ElementName": "string", "ElementNameCode": "uint32", "ElementNumber": "int32",
    "ElementType": "uint16", "ElementTypeName": "string", "ElementTypeNameCode": "uint32", "MetaData": "string",
    "Extended": "base64", "Data": "any",
}
STRING_TABLE_PROPS = {"Code": "uint32", "Value": "string"}
# Properties that the Python bindings cannot hold
UNSUPPORTED = {"StringTable", "ServicePathCode"}


def _check_object(j, props, required, path, what):
    """Check that j is an object with only the given properties, the required ones among them, each of its form"""
    if not isinstance(j, dict):
        raise CodecError(path, f"expected a {what} object")
    for k in j:
        if k not in props:
            raise CodecError(path, f"a {what} has no property {k!r}")
    for k in required:
        if k not in j:
            raise CodecError(path, f"a {what} needs {k}")
    for k, form in props.items():
        if k not in j:
            continue
        v, p = j[k], f"{path}.{k}" if path else k
        if form == "string":
            if not isinstance(v, str):
                raise CodecError(p, "expected a string")
        elif form == "nodeid":
            if not isinstance(v, str) or not NODE_ID.fullmatch(v) or v.startswith("{") != v.endswith("}"):
                raise CodecError(p, f"expected a NodeID, got {v!r}")
        elif form == "base64":
            b64_decode(v, p)
        elif form == "array":
            if not isinstance(v, list):
                raise CodecError(p, "expected an array")
        elif form == "stringtable":
            if not isinstance(v, list):
                raise CodecError(p, "expected an array")
            for i, x in enumerate(v):
                _check_object(x, STRING_TABLE_PROPS, STRING_TABLE_PROPS, f"{p}[{i}]", "string table entry")
        elif form != "any":
            scalar_from_json(v, form, p)
    for k in UNSUPPORTED:
        if k in j:
            raise CodecError(f"{path}.{k}" if path else k, f"{k} is valid, but the Python bindings cannot hold it")


def _check_flags(stated, derived, path, name):
    """Stated flags must include the flag of every property present"""
    missing = derived & ~stated
    if missing:
        raise CodecError(path, f"{name} {stated:#04x} lacks the flags {missing:#04x} of properties present")


# ---------------- elements ----------------

ELEMENT_FIELDS = (("ElementName", NAME_STR), ("ElementNameCode", NAME_CODE), ("ElementNumber", NUMBER),
                  ("ElementTypeName", TYPE_NAME_STR), ("ElementTypeNameCode", TYPE_NAME_CODE),
                  ("MetaData", META_INFO), ("Extended", EXTENDED))


def element_flags(j):
    """The element flags derived from the properties present"""
    return sum(bit for key, bit in ELEMENT_FIELDS if key in j)


def _code_only(j, name):
    return name + "Code" in j and name not in j


def element_reader_flags(j):
    """The flags a reader gives an element that does not state them: the derived flags and the version 2 flags,
    ELEMENT_NAME_STR, or ELEMENT_NUMBER for a numbered element, ELEMENT_TYPE_NAME_STR and META_INFO"""
    f = element_flags(j) | META_INFO
    if "ElementNumber" not in j and not _code_only(j, "ElementName"):
        f |= NAME_STR
    if not _code_only(j, "ElementTypeName"):
        f |= TYPE_NAME_STR
    return f


def element_to_json(e: Element, b64=False, compact=False, b64_array_length_threshold=None):
    """A message element as JSON. With b64, numeric Data is written as $b64value. Otherwise, with
    b64_array_length_threshold, numeric Data with more elements than it is written as $b64value; None or a negative
    value turns it off"""
    return _element_to_json(e, b64_policy(b64, b64_array_length_threshold), compact)


def _element_to_json(e: Element, b64, compact):
    flags = e.flags if e.flags is not None else element_flags_of(e)
    j = {}
    if flags & NAME_STR and not (compact and e.name in (None, "") and e.number is not None):
        j["ElementName"] = e.name or ""
    if flags & NAME_CODE:
        j["ElementNameCode"] = e.name_code
    if flags & NUMBER:
        j["ElementNumber"] = e.number
    j["ElementType"] = e.type
    if flags & TYPE_NAME_STR and not (compact and not e.type_name):
        j["ElementTypeName"] = e.type_name
    if flags & TYPE_NAME_CODE:
        j["ElementTypeNameCode"] = e.type_name_code
    if flags & META_INFO and not (compact and not e.meta_data):
        j["MetaData"] = e.meta_data
    if flags & EXTENDED:
        j["Extended"] = base64.b64encode(e.extended).decode()
    if not ("ElementName" in j or "ElementNameCode" in j or "ElementNumber" in j):
        raise CodecError("", "a message element must have a name or a number")
    if not compact and element_reader_flags(j) != flags:
        j = {"ElementFlags": flags, **j}
    if e.type in NESTED:
        # A loop, not a comprehension: before Python 3.12 a comprehension adds a stack frame to each level
        data = []
        for c in e.data:
            data.append(_element_to_json(c, b64, compact))
        j["Data"] = data
    elif e.type == 0:
        j["Data"] = None
    elif e.type == 11:
        j["Data"] = e.data
    else:
        prim = CODE_TO_NAME[e.type]
        if use_b64(b64, len(e.data)):
            j["Data"] = {"$b64value": array_to_b64(e.data, prim)}
        else:
            j["Data"] = [scalar_to_json(x, prim) for x in e.data]
    return j


def element_flags_of(e: Element):
    f = 0
    if e.name is not None:
        f |= NAME_STR
    if e.number is not None:
        f |= NUMBER
    if e.type_name:
        f |= TYPE_NAME_STR
    if e.meta_data:
        f |= META_INFO
    if e.extended:
        f |= EXTENDED
    return f


def element_from_json(j, path="") -> Element:
    """A message element. Without ElementFlags, its flags are derived from the properties present."""
    check_json(j, path)
    return _element_from_json(j, path)


def _element_data(t, d, path):
    if t in NESTED:
        if not isinstance(d, list):
            raise CodecError(path, "expected a list of elements")
        # A loop, not a comprehension: before Python 3.12 a comprehension adds a stack frame to each level
        out = []
        for i, c in enumerate(d):
            out.append(_element_from_json(c, f"{path}[{i}]"))
        return out
    if t == 0:
        if d is not None:
            raise CodecError(path, "void Data must be null")
        return None
    if t == 11:
        if not isinstance(d, str):
            raise CodecError(path, "string Data must be a string")
        return d
    prim = CODE_TO_NAME[t]
    if isinstance(d, dict) and "$b64value" in d:
        # Metadata is allowed, as in any envelope, but not $value or $type, since ElementType gives the type, nor the
        # properties of the document root
        bad = [k for k in d if not k.startswith("$") or k in ("$value", "$type") + ROOT_KEYS]
        if bad:
            raise CodecError(path, f"Data envelope cannot hold {bad[0]!r}")
        return b64_to_array(d["$b64value"], prim, path)
    if isinstance(d, list):
        return np.array([scalar_from_json(x, prim, f"{path}[{i}]") for i, x in enumerate(d)], dtype=DTYPES[t])
    raise CodecError(path, "numeric Data must be an array or an envelope with $b64value")


def _element_from_json(j, path) -> Element:
    _check_object(j, ELEMENT_PROPS, ("ElementType", "Data"), path, "message element")
    t = j["ElementType"]
    if t not in SENDABLE:
        raise CodecError(path, f"ElementType {t} is not a type code that is sent in messages")
    derived = element_flags(j)
    flags = j.get("ElementFlags", element_reader_flags(j))
    if not derived & (NAME_STR | NAME_CODE | NUMBER):
        raise CodecError(path, "an element must have ElementName, ElementNameCode or ElementNumber")
    if derived & NUMBER and derived & (NAME_STR | NAME_CODE):
        raise CodecError(path, "an element has a name or a number, not both")
    if "ElementFlags" in j:
        _check_flags(flags, derived, path, "ElementFlags")
        if flags & NUMBER and flags & (NAME_STR | NAME_CODE):
            raise CodecError(path, "ElementFlags cannot give both a name and a number")
    data = _element_data(t, j["Data"], f"{path}.Data" if path else "Data")
    return Element(
        type=t, data=data, name=j.get("ElementName"), number=j.get("ElementNumber"),
        type_name=j.get("ElementTypeName", ""), flags=flags,
        name_code=j.get("ElementNameCode"), type_name_code=j.get("ElementTypeNameCode"),
        meta_data=j.get("MetaData", ""), extended=b64_decode(j.get("Extended", ""), path),
    )


# ---------------- entries ----------------

ENTRY_FIELDS = (("ServicePath", 0x01), ("ServicePathCode", 0x02), ("MemberName", 0x04), ("MemberNameCode", 0x08),
                ("RequestID", 0x10), ("Error", 0x20), ("MetaData", 0x40), ("Extended", 0x80))


def entry_reader_flags(j):
    """The flags a reader gives an entry that does not state them: the derived flags and the version 2 flags,
    SERVICE_PATH_STR, MEMBER_NAME_STR, REQUEST_ID, ERROR and META_INFO"""
    f = sum(bit for key, bit in ENTRY_FIELDS if key in j) | 0x10 | 0x20 | 0x40
    if not _code_only(j, "ServicePath"):
        f |= 0x01
    if not _code_only(j, "MemberName"):
        f |= 0x04
    return f


def entry_to_json(m, b64=False, compact=False, b64_array_length_threshold=None):
    """A message entry as JSON. See element_to_json for b64 and b64_array_length_threshold"""
    flags = m.EntryFlags
    j = {"EntryType": m.EntryType}
    if flags & 0x01:
        j["ServicePath"] = m.ServicePath
    if flags & 0x04:
        j["MemberName"] = m.MemberName
    if flags & 0x08:
        j["MemberNameCode"] = m.MemberNameCode
    if flags & 0x10:
        j["RequestID"] = m.RequestID
    if flags & 0x20 and not (compact and m.Error == 0):
        j["Error"] = m.Error
    if flags & 0x40 and not (compact and not m.MetaData):
        j["MetaData"] = m.MetaData
    if flags & 0x80:
        j["Extended"] = base64.b64encode(bytes(m.Extended[i] for i in range(len(m.Extended)))).decode()
    # An entry has a service path and a member name, as the string or its code. The bindings cannot hold
    # ServicePathCode, so an entry with only that code cannot be written.
    if "ServicePath" not in j or not ("MemberName" in j or "MemberNameCode" in j):
        raise CodecError("", "a message entry must have a service path and a member name")
    if not compact and entry_reader_flags(j) != flags:
        j = {"EntryFlags": flags, **j}
    els = m.elements
    j["Elements"] = [element_to_json(from_swig(els[i]), b64, compact, b64_array_length_threshold)
                     for i in range(len(els))]
    return j


def entry_from_json(j, path=""):
    check_json(j, path)
    return _entry_from_json(j, path)


def _entry_from_json(j, path):
    _check_object(j, ENTRY_PROPS, ("EntryType", "Elements"), path, "message entry")
    derived = sum(bit for key, bit in ENTRY_FIELDS if key in j)
    if not ("ServicePath" in j or "ServicePathCode" in j):
        raise CodecError(path, "an entry must have ServicePath or ServicePathCode")
    if not ("MemberName" in j or "MemberNameCode" in j):
        raise CodecError(path, "an entry must have MemberName or MemberNameCode")
    if "EntryFlags" in j:
        _check_flags(j["EntryFlags"], derived, path, "EntryFlags")
    m = RRP.MessageEntry()
    m.EntryType = j["EntryType"]
    for key in ("ServicePath", "MemberName", "MetaData", "MemberNameCode", "RequestID", "Error"):
        if key in j:
            setattr(m, key, j[key])
    if "Extended" in j:
        m.Extended = _vec(b64_decode(j["Extended"], path))
    for i, e in enumerate(j["Elements"]):
        m.elements.append(to_swig(_element_from_json(e, f"{path}.Elements[{i}]" if path else f"Elements[{i}]")))
    m.EntryFlags = j.get("EntryFlags", entry_reader_flags(j))
    return m


# ---------------- messages ----------------

HEADER_FIELDS = ((0x01, ("SenderNodeID", "ReceiverNodeID", "SenderNodeName", "ReceiverNodeName")),
                 (0x02, ("SenderEndpoint", "ReceiverEndpoint")), (0x04, ("Priority",)),
                 (0x10, ("MetaData", "MessageID", "MessageResID")), (0x20, ("StringTable",)), (0x80, ("Extended",)))
MULTIPLE_ENTRIES = 0x40
# The version 2 header flags: ROUTING_INFO, ENDPOINT_INFO, META_INFO and MULTIPLE_ENTRIES
V2_HEADER_FLAGS = 0x01 | 0x02 | 0x10 | MULTIPLE_ENTRIES


def _header_flags(h, entry_count):
    """The header flags derived from the properties present, with MULTIPLE_ENTRIES set unless there is one entry"""
    f = 0
    for bit, keys in HEADER_FIELDS:
        if any(k in h for k in keys):
            f |= bit
    if entry_count != 1:
        f |= MULTIPLE_ENTRIES
    return f


def message_to_json(m, b64=False, compact=False, b64_array_length_threshold=None):
    """A message as JSON. See element_to_json for b64 and b64_array_length_threshold"""
    h = m.header
    flags = h.MessageFlags
    j = {}
    if flags & 0x01:
        j["SenderNodeID"] = h.SenderNodeID.ToString()
        j["ReceiverNodeID"] = h.ReceiverNodeID.ToString()
        j["SenderNodeName"] = h.SenderNodeName
        j["ReceiverNodeName"] = h.ReceiverNodeName
    if flags & 0x02:
        j["SenderEndpoint"] = h.SenderEndpoint
        j["ReceiverEndpoint"] = h.ReceiverEndpoint
    if flags & 0x04:
        j["Priority"] = h.Priority
    if flags & 0x10:
        j["MetaData"] = h.MetaData
        j["MessageID"] = h.MessageID
        j["MessageResID"] = h.MessageResID
    if flags & 0x80:
        j["Extended"] = base64.b64encode(bytes(h.Extended[i] for i in range(len(h.Extended)))).decode()
    entries = m.entries
    if _header_flags(j, len(entries)) | V2_HEADER_FLAGS != flags:
        j = {"MessageFlags": flags, **j}
    return {"Header": j, "Entries": [entry_to_json(entries[i], b64, compact, b64_array_length_threshold)
                                     for i in range(len(entries))]}


def message_from_json(j):
    check_json(j)
    return _message_from_json(j)


def _message_from_json(j):
    _check_object(j, {"Header": "any", "Entries": "array"}, ("Header", "Entries"), "", "message")
    hj = j["Header"]
    _check_object(hj, HEADER_PROPS, (), "Header", "message header")
    if "MessageFlags" in hj:
        # MULTIPLE_ENTRIES is not checked against the number of entries
        _check_flags(hj["MessageFlags"], _header_flags(hj, 1), "Header", "MessageFlags")
    m = RRP.Message()
    m.header = RRP.MessageHeader()
    h = m.header
    for key in ("SenderNodeID", "ReceiverNodeID"):
        if key in hj:
            setattr(h, key, RRP.NodeID(hj[key]))
    for key in ("SenderNodeName", "ReceiverNodeName", "MetaData", "SenderEndpoint", "ReceiverEndpoint", "Priority",
                "MessageID", "MessageResID"):
        if key in hj:
            setattr(h, key, hj[key])
    if "Extended" in hj:
        h.Extended = _vec(b64_decode(hj["Extended"], "Header.Extended"))
    for i, e in enumerate(j["Entries"]):
        m.entries.append(_entry_from_json(e, f"Entries[{i}]"))
    h.MessageFlags = hj.get("MessageFlags", _header_flags(hj, len(j["Entries"])) | V2_HEADER_FLAGS)
    return m


def _vec(b):
    v = RRP.vector_uint8_t()
    for x in b:
        v.append(x)
    return v
