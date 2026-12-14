"""robotraconteur_json.dumps and loads: Python values from the bindings to JSON documents and back."""

import json
import math
import random
import re
import zlib

import numpy as np
import pytest
import RobotRaconteur as RR
import RobotRaconteur.RobotRaconteurPython as RRP
from RobotRaconteur import RobotRaconteurPythonUtil as U

import robotraconteur_json as rrjson
from gen import Gen
from robotraconteur_json.element import to_swig
from robotraconteur_json.message_codec import entry_to_json
from test_messages import random_message
from test_roundtrip import PRIMITIVE_TYPES, dumps, named_types

SEEDS = 3
TS3 = "com.robotraconteur.testing.TestService3"
S = {"$schema": rrjson.BASE}


def core_bytes(env, value, t):
    return bytes(RRP.MessageElementToBytes(U.PackMessageElement(value, t, None, env.node)))


def check_type(env, type_str):
    t = rrjson.parse_type(type_str)
    gen = Gen(env.reg, seed=zlib.crc32(type_str.encode()))
    for _ in range(SEEDS):
        j = gen.value(t)
        value = U.UnpackMessageElement(to_swig(env.codec.from_json(j, t)), str(t), None, env.node)
        ref = core_bytes(env, value, str(t))
        for opts in ({"b64": False}, {"b64": True}, {"b64_array_length_threshold": 2}):
            text = rrjson.dumps(value, type_str, reg=env.reg, **opts)
            doc = json.loads(text)
            env.base.validate(doc)
            assert doc["$type"] == str(t)
            if opts == {"b64": False}:
                assert dumps(doc["$value"]) == dumps(j)
            back = rrjson.loads(text, type_str, reg=env.reg)
            assert core_bytes(env, back, str(t)) == ref


@pytest.mark.parametrize("type_str", PRIMITIVE_TYPES + named_types())
def test_value_roundtrip(env, type_str):
    check_type(env, type_str)


def test_registry_from_node(env):
    # Without reg, the types come from the node
    s = env.node.NewStructure(f"{TS3}.teststruct3")
    text = rrjson.dumps(s, f"{TS3}.teststruct3")
    env.base.validate(json.loads(text))
    back = rrjson.loads(text)
    assert core_bytes(env, back, f"{TS3}.teststruct3") == core_bytes(env, s, f"{TS3}.teststruct3")


def test_scalars_and_containers(env):
    assert json.loads(rrjson.dumps(0.1, "double")) == {**S, "$type": "double", "$value": 0.1}
    assert json.loads(rrjson.dumps(float("nan"), "double")) == {**S, "$type": "double", "$value": "NaN"}
    assert json.loads(rrjson.dumps(2**63 - 1, "int64")) == {**S, "$type": "int64", "$value": "9223372036854775807"}
    d = {"$x": "a", "y": "b"}
    assert json.loads(rrjson.dumps(d, "string{string}")) == {**S, "$type": "string{string}",
                                                             "$value": {"%24x": "a", "y": "b"}}
    assert rrjson.loads(rrjson.dumps(d, "string{string}")) == d
    a = rrjson.loads('{"$type": "double", "$b64value": "mpmZmZmZuT8="}')
    assert a == 0.1


def test_varvalue_root(env):
    v = U.VarValue(np.array([1, 2, 3], dtype=np.int32), "int32[]")
    doc = json.loads(rrjson.dumps(v, "varvalue"))
    assert doc == {**S, "$type": "int32[]", "$value": [1, 2, 3]}
    back = rrjson.loads(json.dumps(doc), "varvalue")
    assert back.datatype == "int32[]"
    assert back.data.tolist() == [1, 2, 3]
    assert rrjson.loads(json.dumps(doc)).tolist() == [1, 2, 3]


def test_type_mismatch(env):
    with pytest.raises(rrjson.CodecError):
        rrjson.loads('{"$type": "double", "$value": 1}', "int32")
    with pytest.raises(rrjson.CodecError):
        rrjson.loads('{"$value": 1}')
    with pytest.raises(rrjson.CodecError):
        rrjson.loads('{"$type": "varvalue", "$value": 1}')
    with pytest.raises(TypeError):
        rrjson.dumps(1.0)


def test_robdefs_embedded(env):
    s = env.node.NewStructure(f"{TS3}.teststruct3")
    text = rrjson.dumps(s, f"{TS3}.teststruct3", reg=env.reg, robdefs=True)
    doc = json.loads(text)
    env.base.validate(doc)
    names = [re.search(r"^\s*service\s+(\S+)", x, re.M).group(1) for x in doc["$robotraconteur-robdef"]]
    assert names == ["com.robotraconteur.testing.TestService1", "com.robotraconteur.testing.TestService2", TS3]

    # A new node with none of these types registered can read the document
    node = RR.RobotRaconteurNode()
    node.Init()
    try:
        assert not node.IsServiceTypeRegistered(TS3)
        back = rrjson.loads(text, node=node)
        assert node.IsServiceTypeRegistered(TS3)
        assert core_bytes(env, back, f"{TS3}.teststruct3") == core_bytes(env, s, f"{TS3}.teststruct3")
        # Registered types are not registered again
        rrjson.loads(text, node=node)
    finally:
        node.Shutdown()


def test_robdefs_duplicate_names(env):
    # Two embedded service definitions must not have the same name
    doc = json.loads(rrjson.dumps(1.0, "double", robdefs=True))
    robdef = "service experimental.dup\nstruct S\n    field double x\nend\n"
    doc["$robotraconteur-robdef"] = [robdef, robdef.replace("double x", "int32 x")]
    node = RR.RobotRaconteurNode()
    node.Init()
    try:
        with pytest.raises(rrjson.CodecError, match="duplicate service definition"):
            rrjson.loads(json.dumps(doc), node=node)
    finally:
        node.Shutdown()


def test_robdefs_from_varvalue(env):
    # Types inside varvalues are found too
    pose = rrjson.parse_type("com.robotraconteur.geometry.Pose")
    e = env.codec.from_json(Gen(env.reg, seed=1).value(pose), pose)
    v = U.VarValue(U.UnpackMessageElement(to_swig(e), str(pose), None, env.node), str(pose))
    doc = json.loads(rrjson.dumps({"p": v}, "varvalue{string}", reg=env.reg, robdefs=True))
    assert any(re.search(r"^\s*service\s+com\.robotraconteur\.geometry\s*$", x, re.M)
               for x in doc["$robotraconteur-robdef"])


@pytest.mark.parametrize("ver", [2, 4])
@pytest.mark.parametrize("seed", range(5))
def test_messages(env, ver, seed):
    original = bytes(RRP.MessageToBytes(random_message(env, random.Random(seed), ver), ver))
    m = RRP.MessageFromBytes(original)
    text = rrjson.dumps(m, reg=env.reg)
    env.base.validate(json.loads(text))
    assert json.loads(text)["$type"] == "$message"
    m2 = rrjson.loads(text, "$message", reg=env.reg)
    assert bytes(RRP.MessageToBytes(m2, ver)) == original

    entry = m.entries[0]
    e2 = rrjson.loads(rrjson.dumps(entry, reg=env.reg), reg=env.reg)
    assert isinstance(e2, RRP.MessageEntry)
    assert entry_to_json(e2) == entry_to_json(entry)
    if len(entry.elements):
        el = entry.elements[0]
        el2 = rrjson.loads(rrjson.dumps(el, reg=env.reg), reg=env.reg)
        assert isinstance(el2, RRP.MessageElement)
        # Elements from version 4 messages have flags that MessageElementToBytes cannot write on their own, so compare
        # the JSON, which holds ElementFlags whenever the fields do not imply them
        assert el2.ElementFlags == el.ElementFlags
        assert rrjson.encode(el2, reg=env.reg) == rrjson.encode(el, reg=env.reg)
    with pytest.raises(rrjson.CodecError):
        rrjson.loads(text, "$messageentry", reg=env.reg)



def test_schema_version(env):
    text = rrjson.dumps(1.0, "double", robdefs=True)
    assert text.startswith('{"$schema":"https://robotraconteur.com/schemas/json/1.0/robotraconteur.schema.json",')
    assert rrjson.load_schema()["$id"] == rrjson.BASE

    def doc(uri):
        return json.dumps({"$schema": uri, "$type": "double", "$value": 2})
    # Any minor version of major version 1, and any other schema, which is read as version 1
    for ok in ["https://robotraconteur.com/schemas/json/1.7/robotraconteur.schema.json",
               "https://robotraconteur.com/schemas/json/1.01/robotraconteur.schema.json",
               "https://robotraconteur.com/schemas/json/1.12/other.json",
               "https://example.com/my-type.schema.json", "./Reading.schema.json",
               # Compared as a string: another case or scheme is another schema
               "HTTPS://robotraconteur.com/schemas/json/2.0/robotraconteur.schema.json",
               "http://robotraconteur.com/schemas/json/2.0/robotraconteur.schema.json"]:
        assert rrjson.loads(doc(ok)) == 2.0, ok
    assert rrjson.schema_version(json.loads(doc(rrjson.BASE))) == (1, 0)
    assert rrjson.loads('{"$type": "double", "$value": 2}') == 2.0
    for bad in ["https://robotraconteur.com/schemas/json/2.0/robotraconteur.schema.json",
                "https://robotraconteur.com/schemas/json/10.0/robotraconteur.schema.json",
                "https://robotraconteur.com/schemas/json/01.0/robotraconteur.schema.json",
                "https://robotraconteur.com/schemas/json/1./robotraconteur.schema.json",
                "https://robotraconteur.com/schemas/json/1.0",
                "https://robotraconteur.com/schemas/json/robotraconteur.schema.json"]:
        with pytest.raises(rrjson.CodecError):
            rrjson.loads(doc(bad))
    for bad in ["1", "null"]:
        with pytest.raises(rrjson.CodecError):
            rrjson.loads('{"$schema": %s, "$type": "double", "$value": 2}' % bad)


POSE = "com.robotraconteur.geometry.Pose"
POSE_OK = {"orientation": {"w": 1.0, "x": 0.0, "y": 0.0, "z": 0.0}, "position": {"x": 0.5, "y": 0.0, "z": 1.0}}


def test_unknown_fields_ignored(env):
    # A document from a newer service definition, with fields this one does not have
    newer = {**POSE_OK, "frame": "world", "covariance": [1, 2, {"$x": 1}]}
    t = rrjson.parse_type(POSE)
    assert env.codec.to_json(env.codec.from_json(newer, t), t) == POSE_OK
    # Readers ignore the value of a property that is not a field. The schema still checks the envelopes in it, and
    # {"$x": 1} has no value, so the schema is stricter than a reader here.
    rrjson.type_validator(env.reg, t).validate({"$type": POSE, "$value": {**newer, "covariance": [1, 2]}})
    assert not rrjson.type_validator(env.reg, t).is_valid({"$type": POSE, "$value": newer})
    # Their names must be valid field names, which are not keywords or other reserved names
    for bad in ["end", "double", "_x", "x_", "1x", "x y", "\u00e9", "this", "self", "Me", "rrx", "RRx",
                "RobotRaconteurX", "get_x", "GET_x", "set_x", "async_x"]:
        with pytest.raises(rrjson.CodecError, match="field name"):
            env.codec.from_json({**POSE_OK, bad: 1}, t)
    # Names that only start like a reserved name are allowed
    for ok in ["robot", "rate", "getx", "me", "This", "selfie"]:
        assert env.codec.to_json(env.codec.from_json({**POSE_OK, ok: 1}, t), t) == POSE_OK
    # Namedarrays too
    nt = rrjson.parse_type(f"{TS3}.vector3")
    v = {"x": 1.0, "y": 2.0, "z": 3.0, "w": 4.0}
    assert env.codec.to_json(env.codec.from_json(v, nt), nt) == {"x": 1.0, "y": 2.0, "z": 3.0}
    with pytest.raises(rrjson.CodecError, match="missing field"):
        env.codec.from_json({"orientation": POSE_OK["orientation"], "frame": "world"}, t)


def test_int64_plain_integers(env):
    for prim, v in [("int64", 5), ("int64", -(2**53 - 1)), ("uint64", 2**53 - 1), ("int64[]", [1, "2", -3])]:
        doc = {"$type": prim, "$value": v}
        rrjson.base_validator().validate(doc)
        rrjson.type_validator(env.reg, prim).validate(doc)
        back = rrjson.decode(doc)
        expect = [int(x) for x in v] if isinstance(v, list) else v
        assert (back.tolist() if hasattr(back, "tolist") else back) == expect
        # Writers still write strings
        assert json.loads(rrjson.dumps(back, prim))["$value"] == ([str(x) for x in expect] if isinstance(v, list)
                                                                  else str(expect))


def nested_lists(depth):
    """A varvalue{list} document whose JSON is nested depth deep"""
    v = []
    for _ in range((depth - 2) // 2):
        v = [{"$type": "varvalue{list}", "$value": v}]
    return {"$type": "varvalue{list}", "$value": v}


def json_depth(x):
    deepest, stack = 0, [(x, 1)]
    while stack:
        y, d = stack.pop()
        if isinstance(y, (dict, list)):
            deepest = max(deepest, d)
            stack.extend((z, d + 1) for z in (y.values() if isinstance(y, dict) else y))
    return deepest


def test_depth_limit(env):
    ok = nested_lists(512)
    assert json_depth(ok) == 512
    v = rrjson.decode(ok)
    rrjson.loads(json.dumps(ok))
    # Encoding the deepest allowed value gives the same JSON
    out = json.loads(rrjson.dumps(v, "varvalue{list}"))
    out.pop("$schema", None)
    assert out == ok
    deep = nested_lists(514)
    assert json_depth(deep) == 514
    with pytest.raises(rrjson.CodecError, match="nested"):
        rrjson.decode(deep)
    with pytest.raises(rrjson.CodecError, match="nested"):
        rrjson.loads(json.dumps(deep))
    # Far too deep for a recursive parser: still a CodecError, not a crash
    with pytest.raises(rrjson.CodecError):
        rrjson.loads('{"$type": "varvalue{list}", "$value": ' + "[" * 100000 + "]" * 100000 + "}")
    # Message elements too
    el = {"ElementName": "a", "ElementType": 0, "Data": None}
    for _ in range(300):
        el = {"ElementName": "a", "ElementType": 108, "Data": [el]}
    with pytest.raises(rrjson.CodecError, match="nested"):
        rrjson.decode({"$type": "$messageelement", "$value": el})


def test_duplicate_keys(env):
    with pytest.raises(rrjson.CodecError, match="duplicate"):
        rrjson.loads('{"$type": "double", "$value": 1, "$value": 2}')
    with pytest.raises(rrjson.CodecError, match="duplicate"):
        rrjson.loads('{"$type": "double{string}", "$value": {"a": 1, "a": 2}}')


def test_unpaired_surrogates(env):
    for text in ['{"$type": "string", "$value": "a\\ud800b"}', '{"$type": "string{string}", "$value": {"\\udc00": "x"}}',
                 '{"$type": "$messageelement", "$value": {"ElementName": "\\ud800", "ElementType": 0, "Data": null}}']:
        with pytest.raises(rrjson.CodecError, match="surrogate"):
            rrjson.loads(text)
    # A surrogate pair is a valid character
    assert rrjson.loads('{"$type": "string", "$value": "\\ud83e\\udd16"}') == "\U0001F916"


# Rules from the reference codec refinements: enum names, single rounding, flat multidim pod fields,
# no $b64value in namedarray fields, and metadata in message Data envelopes

ENUM = f"{TS3}.testenum1"


def test_enum_as_number(env):
    t = rrjson.parse_type(ENUM)
    v = rrjson.type_validator(env.reg, t)
    # Numbers without a name are allowed
    for n in [0, -1, 0x11, 12345, -2**31, 2**31 - 1]:
        assert env.codec.to_json(env.codec.from_json(n, t), t) == n
        v.validate({"$type": ENUM, "$value": n})
    assert json.loads(rrjson.dumps(16, ENUM, reg=env.reg))["$value"] == 16
    # Names and the object form are rejected
    for bad in ["value2", {"value": 1}, {"value": 1, "name": "value2"}, 2**31, 1.5]:
        with pytest.raises(rrjson.CodecError):
            env.codec.from_json(bad, t)
        assert not v.is_valid({"$type": ENUM, "$value": bad})
    with pytest.raises(rrjson.CodecError):
        rrjson.loads(json.dumps({"$type": ENUM, "$value": 1}).replace("1}", "1.0}"), reg=env.reg)
    # An enum may not be an array, but may be in a container
    with pytest.raises(rrjson.CodecError, match="cannot be arrays"):
        rrjson.decode({"$type": ENUM + "[]", "$value": [1]}, reg=env.reg)
    assert rrjson.decode({"$type": ENUM + "{list}", "$value": [1, 2]}, reg=env.reg) == [1, 2]


def test_single_rounded_once(env):
    # Rounding to double first gives exactly 1 + 2**-24, which then rounds to even, 1.0
    text = json.dumps({**S, "$type": "single", "$value": 0}).replace("0}", "1.000000059604644775390626}")
    assert float(rrjson.loads(text)) == 1 + 2**-23
    assert float(rrjson.loads(text.replace("626}", "624}"))) == 1.0
    # Double is unaffected
    assert rrjson.loads(text.replace('"single"', '"double"')) == 1.000000059604644775390626
    # Signed zero, overflow and the largest single
    assert str(float(rrjson.loads(text.replace("1.000000059604644775390626", "-0.0")))) == "-0.0"
    biggest = float(np.finfo(np.float32).max)
    assert float(rrjson.loads(text.replace("1.000000059604644775390626", "3.4028235e38"))) == biggest
    # Numbers too large for a single are rejected, not read as infinity: the limit is halfway between the largest
    # single and 2^128, where rounding goes to infinity
    limit = "340282356779733661637539395458142568448"
    for big in ["-1e39", "1e39", limit, limit + ".0", "3.4028235677973366163753939545814256845e38", "1e99999999"]:
        with pytest.raises(rrjson.CodecError, match="too large"):
            rrjson.loads(text.replace("1.000000059604644775390626", big))
    just_below = "340282356779733661637539395458142568447.999999"
    assert float(rrjson.loads(text.replace("1.000000059604644775390626", just_below))) == biggest
    # Numbers too small are the nearest subnormal or zero
    assert float(rrjson.loads(text.replace("1.000000059604644775390626", "1e-46"))) == 0.0
    assert float(rrjson.loads(text.replace("1.000000059604644775390626", "-1e-99999999"))) == 0.0
    assert float(rrjson.loads(text.replace("1.000000059604644775390626", "1e-45"))) == float(np.float32(1e-45))
    # Every single round trips through its shortest decimal
    r = random.Random(1)
    for _ in range(2000):
        x = np.uint32(r.getrandbits(32)).view(np.float32)
        if not np.isfinite(x):
            continue
        s = np.format_float_positional(x, unique=True) if abs(x) < 1e16 else np.format_float_scientific(x, unique=True)
        assert rrjson.value_codec.decimal_to_single(rrjson.value_codec.Decimal(s)) == float(x)


def flatten(md):
    return md["array"]


def b64_of(env, v, type_str):
    t = rrjson.parse_type(type_str)
    return env.codec.to_json(env.codec.from_json(v, t), t, b64=True)["$b64value"]


def test_pod_flat_multidim_fields(env):
    t = rrjson.parse_type(f"{TS3}.testpod1")
    j = Gen(env.reg, seed=5).value(t)
    ref = env.codec.to_json(env.codec.from_json(j, t), t)
    v = rrjson.type_validator(env.reg, t)
    for d4, s4, t4 in [
        (flatten(j["d4"]), flatten(j["s4"]), flatten(j["t4"])),
        ({"$value": flatten(j["d4"]), "$units": "m"}, {"$value": flatten(j["s4"])}, {"$value": flatten(j["t4"])}),
        ({"$b64value": b64_of(env, flatten(j["d4"]), "double[]")},
         flatten(j["s4"]),
         {"$b64value": b64_of(env, flatten(j["t4"]), f"{TS3}.transform[]")}),
    ]:
        flat = {**j, "d4": d4, "s4": s4, "t4": t4}
        # Writers still write dims, and the value is the same
        assert env.codec.to_json(env.codec.from_json(flat, t), t) == ref
        v.validate({"$type": str(t), "$value": flat})
    with pytest.raises(rrjson.CodecError, match="9"):
        env.codec.from_json({**j, "d4": flatten(j["d4"])[:-1]}, t)
    with pytest.raises(rrjson.CodecError, match="does not match"):
        env.codec.from_json({**j, "d4": {"$type": "double[9]", "$value": flatten(j["d4"])}}, t)


def test_namedarray_field_b64_rejected(env):
    t = rrjson.parse_type(f"{TS3}.transform")
    j = Gen(env.reg, seed=2).value(t)
    b64 = json.loads(rrjson.dumps(np.zeros(4), "double[]", b64=True))["$b64value"]
    bad = {**j, "rotation": {"$b64value": b64}}
    with pytest.raises(rrjson.CodecError, match="b64value is not allowed"):
        env.codec.from_json(bad, t)
    assert not rrjson.type_validator(env.reg, t).is_valid({"$type": str(t), "$value": bad})
    # Envelopes with $value, for metadata, are still allowed
    ok = {**j, "rotation": {"$value": j["rotation"], "$note": "unit"}}
    assert env.codec.to_json(env.codec.from_json(ok, t), t) == env.codec.to_json(env.codec.from_json(j, t), t)


def test_message_data_metadata(env):
    e = env.codec.from_json([1.5, 2.5], rrjson.parse_type("double[]"))
    j = rrjson.element_to_json(e, b64=True)
    assert set(j["Data"]) == {"$b64value"}
    j["Data"]["$units"] = "m"
    doc = {**S, "$type": "$messageelement", "$value": j}
    rrjson.base_validator().validate(doc)
    assert rrjson.element_from_json(j).data.tolist() == [1.5, 2.5]
    for bad in ("$type", "$value", "$schema", "$robotraconteur-robdef"):
        j2 = {**j, "Data": {**j["Data"], bad: "double[]"}}
        with pytest.raises(rrjson.CodecError, match="Data envelope"):
            rrjson.element_from_json(j2)
        assert not rrjson.base_validator().is_valid({**doc, "$value": j2})


# Rules of the revised standard: number forms, strict base64, where envelopes go, $type lengths, and messages


def doc_text(t, value_text):
    return '{"$type": "%s", "$value": %s}' % (t, value_text)


def test_integer_forms(env):
    # Integers are written without a fraction or exponent, and zero is not -0, as numbers, strings and map keys
    for t, text in [("int32", "1.0"), ("int32", "1e3"), ("uint8", "-0"), ("int64", "-0"), ("int64", "1.0"),
                    ("int64", '"-0"'), ("uint64", '"-0"'), ("double{int32}", '{"-0": 1}'),
                    ("double[*]", '{"dims": [1.0], "array": [1]}'), ("double[*]", '{"dims": [-0], "array": []}'),
                    ("int32", "1" + "0" * 5000), ("int64", '"0001"'), ("int64", '"\\u0661"')]:
        with pytest.raises(rrjson.CodecError):
            rrjson.loads(doc_text(t, text))
    assert rrjson.loads(doc_text("int32", "0")) == 0
    assert rrjson.loads(doc_text("double{int32}", '{"0": 1, "-5": 2}')) == {0: 1.0, -5: 2.0}


def test_float_forms(env):
    # Any legal JSON number is read, with any number of digits
    for text, expect in [("1", 1.0), ("1e0", 1.0), ("-0", -0.0), ("0.1000000000000000055511151231257827021181583404541015625", 0.1),
                         ("1" + "0" * 400 + "e-400", 1.0), ("1e-400", 0.0), ("2.2250738585072011e-308", 2.225073858507201e-308)]:
        x = rrjson.loads(doc_text("double", text))
        assert x == expect and math.copysign(1, x) == math.copysign(1, expect), text
    for text in ["1e400", "-1e400", "1" + "0" * 400, "1.8e308"]:
        with pytest.raises(rrjson.CodecError, match="too large"):
            rrjson.loads(doc_text("double", text))
    # NaN and Infinity are strings, not JSON
    for text in ["NaN", "Infinity", "-Infinity"]:
        with pytest.raises(rrjson.CodecError):
            rrjson.loads(doc_text("double", text))
    assert math.isnan(rrjson.loads(doc_text("double", '"NaN"')))
    assert rrjson.loads(doc_text("double", '"-Infinity"')) == -math.inf


def test_strict_base64(env):
    assert rrjson.loads('{"$type": "double", "$b64value": "AAAAAAAA+D8="}') == 1.5
    for bad in ["AAAAAAAA+D9=", "AAAAAAAA+D8", "AAAAAAAA+D8==", "AAAA AAAA+D8=", "AAAAAAAA+D8=\\n", "AAAAAAAA-D8="]:
        with pytest.raises(rrjson.CodecError, match="base64"):
            rrjson.loads('{"$type": "double", "$b64value": "%s"}' % bad)
    # bool: 0 is false, and any other byte true
    b = rrjson.loads('{"$type": "bool[]", "$b64value": "AAECgP8="}')
    assert b.tolist() == [False, True, True, True, True]
    assert json.loads(rrjson.dumps(b, "bool[]", b64=True))["$b64value"] == "AAEBAQE="
    e = rrjson.element_from_json({"ElementName": "x", "ElementType": 14, "Data": {"$b64value": "AAI="}})
    assert e.data.tolist() == [False, True]
    for bad in ["A A", "AAE", "AAF="]:
        with pytest.raises(rrjson.CodecError, match="base64"):
            rrjson.element_from_json({"ElementName": "x", "ElementType": 0, "Data": None, "Extended": bad})


def test_envelope_places(env):
    # The elements of an array are always plain, including those of pod and namedarray arrays
    for t, v in [("double[]", [1, {"$value": 2}]), (f"{TS3}.vector3[]", [{"$value": {"x": 1, "y": 2, "z": 3}}]),
                 (f"{TS3}.testpod2[]", [{"$value": {"i1": 1, "i2": [0] * 15, "i3": []}}])]:
        with pytest.raises(rrjson.CodecError):
            rrjson.decode({"$type": t, "$value": v}, reg=env.reg)
    # but the fields of their elements may be envelopes
    na = rrjson.decode({"$type": f"{TS3}.vector3[]", "$value": [{"x": {"$value": 1, "$u": "m"}, "y": 2, "z": 3}]},
                       reg=env.reg)
    assert na.tolist() == [(1.0, 2.0, 3.0)]
    # $schema and $robotraconteur-robdef only at the root
    for k, v in [("$schema", rrjson.BASE), ("$robotraconteur-robdef", [])]:
        with pytest.raises(rrjson.CodecError, match="only allowed at the document root"):
            rrjson.decode({"$type": "double{list}", "$value": [{"$value": 1, k: v}]})
        with pytest.raises(rrjson.CodecError, match="only allowed at the document root"):
            rrjson.decode({"$type": "varvalue{list}", "$value": [{"$type": "double[]", "$value": [1], k: v}]})
    # Reserved and unknown metadata names are ignored by readers
    for k in ["$ref", "$id", "$defs", "$robotraconteur-future", "$comment"]:
        assert rrjson.decode({"$type": "double{list}", "$value": [{"$value": 1, k: "x"}], k: "x"}) == [1.0]


def test_type_lengths(env):
    # The $type of an array envelope may state any length, which the value must also meet
    for stated in ["double[]", "double[2]", "double[2-]", "double[9-]"]:
        assert rrjson.decode({"$type": "double[]{list}", "$value": [{"$type": stated, "$value": [1, 2]}]}) \
            [0].tolist() == [1, 2]
    for stated in ["double[3]", "double[1-]", "single[]", "double[*]", "double[2,]", "double"]:
        with pytest.raises(rrjson.CodecError):
            rrjson.decode({"$type": "double[]{list}", "$value": [{"$type": stated, "$value": [1, 2]}]})
    # The declared length still applies
    with pytest.raises(rrjson.CodecError):
        rrjson.decode({"$type": "double[3]{list}", "$value": [{"$type": "double[]", "$value": [1, 2]}]})
    # Pod and namedarray arrays too
    v = {"x": 1, "y": 2, "z": 3}
    rrjson.decode({"$type": f"{TS3}.vector3[]{{list}}", "$value": [{"$type": f"{TS3}.vector3[4-]", "$value": [v]}]},
                  reg=env.reg)
    with pytest.raises(rrjson.CodecError):
        rrjson.decode({"$type": f"{TS3}.vector3[]{{list}}", "$value": [{"$type": f"{TS3}.vector3[2]", "$value": [v]}]},
                      reg=env.reg)


def test_type_strings(env):
    for bad in ["double[0]", "double[0-]", "double[01]", "double[2,3,]", "double[2,0]", "string[]", "varvalue[]",
                "double\n", "MyStruct", "double{list}{list}", "void", "a.b[", "double[*,]", "é.x"]:
        with pytest.raises(rrjson.CodecError):
            rrjson.decode({"$type": bad, "$value": None})
    assert rrjson.decode({"$type": "double[3,]", "$value": {"dims": [3], "array": [1, 2, 3]}}).tolist() == [1, 2, 3]
    assert rrjson.decode({"$type": "double[1,2,1]", "$value": {"dims": [1, 2, 1], "array": [1, 2]}}).shape == (1, 2, 1)
    with pytest.raises(rrjson.CodecError, match="cannot be arrays"):
        rrjson.decode({"$type": f"{TS3}.teststruct3[]", "$value": []}, reg=env.reg)
    with pytest.raises(rrjson.CodecError, match="unknown type"):
        rrjson.decode({"$type": "varvalue{list}", "$value": [{"$type": "no.such.Type", "$value": 1}]}, reg=env.reg)


def test_multidim_array_envelope(env):
    # The array of a multidimensional array may be an envelope, whose $type is the element type as T[]
    for t, arr in [("double[*]", [1.0, 2.0]), (f"{TS3}.testpod2[*]", [{"i1": 1, "i2": [0] * 15, "i3": []}] * 2),
                   (f"{TS3}.vector3[*]", [{"x": 1, "y": 2, "z": 3}] * 2)]:
        base = rrjson.parse_type(t).base
        for env_arr in [{"$value": arr, "$u": 1}, {"$type": base + "[]", "$value": arr}]:
            rrjson.decode({"$type": t, "$value": {"dims": [2], "array": env_arr}}, reg=env.reg)
            rrjson.type_validator(env.reg, t).validate({"$type": t, "$value": {"dims": [2], "array": env_arr}})
        for bad in [base + "[2]", base + "[*]", base + "[2-]"]:
            with pytest.raises(rrjson.CodecError, match="does not match"):
                rrjson.decode({"$type": t, "$value": {"dims": [2], "array": {"$type": bad, "$value": arr}}},
                              reg=env.reg)
    # A whole multidimensional array cannot be base64, only its array
    for t in ["double[*]", "double[2,]", f"{TS3}.vector3[*]"]:
        with pytest.raises(rrjson.CodecError, match="b64value is not allowed"):
            rrjson.decode({"$type": t, "$b64value": "AAAAAAAA+D8="}, reg=env.reg)
    # Pods have no base64 form
    with pytest.raises(rrjson.CodecError):
        rrjson.decode({"$type": f"{TS3}.testpod2[*]", "$value": {"dims": [1], "array": {"$b64value": "AAAA"}}},
                      reg=env.reg)


def test_closed_objects(env):
    with pytest.raises(rrjson.CodecError):
        rrjson.decode({"$type": "cdouble", "$value": {"real": 1, "imag": 2, "x": 3}})
    with pytest.raises(rrjson.CodecError):
        rrjson.decode({"$type": "double[*]", "$value": {"dims": [1], "array": [1], "$u": 1}})


def message_doc(entries, **header):
    return {"$type": "$message", "$value": {"Header": header, "Entries": entries}}


def test_message_rules(env):
    el = {"ElementName": "a", "ElementType": 1, "Data": [1.5]}
    entry = {"EntryType": 1111, "ServicePath": "", "MemberName": "", "Elements": [el]}
    rrjson.decode(message_doc([entry]))
    bad_docs = [
        # Closed objects
        message_doc([entry], Note=1), message_doc([{**entry, "EntrySize": 1}]),
        message_doc([{**entry, "Elements": [{**el, "$note": 1}]}]),
        {"$type": "$message", "$value": {"Header": {}, "Entries": [], "Note": 1}},
        # Names and numbers
        message_doc([{**entry, "Elements": [{**el, "ElementNumber": 1}]}]),
        message_doc([{**entry, "Elements": [{"ElementNameCode": 1, "ElementNumber": 1, "ElementType": 0, "Data": None}]}]),
        message_doc([{**entry, "Elements": [{"ElementFlags": 0x05, "ElementName": "a", "ElementType": 0, "Data": None}]}]),
        # An element has a name or a number
        message_doc([{**entry, "Elements": [{"ElementType": 0, "Data": None}]}]),
        # Stated flags must include the flags of the properties present
        message_doc([{**entry, "Elements": [{**el, "ElementFlags": 0}]}]),
        message_doc([{**entry, "EntryFlags": 0, "ServicePath": "a"}]),
        message_doc([entry], MessageFlags=0, Priority=1),
        # Types and ranges
        message_doc([{**entry, "EntryType": 1.0}]),
        message_doc([{**entry, "Error": 65536}]), message_doc([entry], SenderNodeID="reynard"),
        message_doc([entry], SenderNodeID="{6f1a3c2e-0b4d-4e8f-9a7c-1d2e3f4a5b6c"),
        message_doc([{**entry, "Elements": [{**el, "ElementType": True}]}]),
        message_doc([{**entry, "Elements": [{**el, "ElementType": 104}]}]),
        message_doc([{**entry, "Elements": [{**el, "ElementName": None}]}]),
        message_doc([entry], MetaData=None), message_doc([{"Elements": []}]), message_doc([{"EntryType": 1}]),
        # An entry has a service path and a member name
        message_doc([{"EntryType": 1, "Elements": []}]), message_doc([{"EntryType": 1, "ServicePath": "", "Elements": []}]),
        message_doc([{"EntryType": 1, "MemberName": "", "Elements": []}]),
    ]
    for d in bad_docs:
        try:
            rrjson.decode(json.loads(json.dumps(d)))
        except rrjson.CodecError:
            continue
        pytest.fail(f"accepted {d}")
    # -0 and 1.0 can only be written in text
    for text in ['{"EntryType": -0, "ServicePath": "", "MemberName": "", "Elements": []}',
                 '{"EntryType": 1.0, "ServicePath": "", "MemberName": "", "Elements": []}',
                 '{"EntryType": 1, "ServicePath": "", "MemberName": "", "Elements": [], "EntryFlags": -0}']:
        with pytest.raises(rrjson.CodecError):
            rrjson.loads('{"$type": "$messageentry", "$value": %s}' % text)
    # A flag may be set without its property; a string and its code may both be present
    m = rrjson.decode(message_doc([{**entry, "EntryFlags": 0x1d, "MemberNameCode": 3, "Elements": [
        {"ElementFlags": 0x13, "ElementName": "a", "ElementNameCode": 5, "ElementType": 0, "Data": None}]}],
        MessageFlags=0x09, SenderNodeID="6f1a3c2e-0b4d-4e8f-9a7c-1d2e3f4a5b6c"))
    assert m.header.MessageFlags == 0x09
    assert m.entries[0].EntryFlags == 0x1d
    e = m.entries[0].elements[0]
    assert (e.ElementFlags, e.ElementName, e.ElementNameCode) == (0x13, "a", 5)
    # Without stated flags, they are the flags derived from the properties present and the version 2 flags, without
    # a _STR flag where only its _CODE property is present, so that the core can write version 2 messages
    def element(**props):
        return rrjson.decode({"$type": "$messageelement", "$value": {**props, "ElementType": 0, "Data": None}})
    assert element(ElementNumber=3).ElementFlags == 0x04 | 0x08 | 0x20
    assert element(ElementName="").ElementFlags == 0x01 | 0x08 | 0x20
    assert element(ElementNameCode=3, ElementTypeNameCode=4).ElementFlags == 0x02 | 0x10 | 0x20
    assert element(ElementName="a", Extended="AA==").ElementFlags == 0x01 | 0x08 | 0x20 | 0x80
    m = rrjson.decode(message_doc([{"EntryType": 1, "ServicePath": "", "MemberNameCode": 2, "Elements": []}, entry]))
    assert m.header.MessageFlags == 0x01 | 0x02 | 0x10 | 0x40
    assert m.entries[0].EntryFlags == 0x01 | 0x08 | 0x10 | 0x20 | 0x40
    assert m.entries[1].EntryFlags == 0x01 | 0x04 | 0x10 | 0x20 | 0x40
    # A hand-written message without flags, as a library without version 4 writes, can be written as version 2 and 4
    hand = message_doc([{"EntryType": 1111, "ServicePath": "reynard", "MemberName": "state", "Elements": [el]}])
    m = rrjson.decode(hand)
    # Messages that start with the version 2 flags, as those the core builds do, are written without flags
    written = rrjson.encode(m)
    assert "MessageFlags" not in written["$value"]["Header"]
    assert "EntryFlags" not in written["$value"]["Entries"][0]
    assert "ElementFlags" not in written["$value"]["Entries"][0]["Elements"][0]
    v2 = bytes(RRP.MessageToBytes(m, 2))
    assert rrjson.encode(RRP.MessageFromBytes(v2)) == written
    # Version 4 serialization recomputes the header flags, here leaving out META_INFO and MULTIPLE_ENTRIES
    v4 = RRP.MessageFromBytes(RRP.MessageToBytes(m, 4))
    assert v4.header.MessageFlags == 0x03
    # Properties the bindings cannot hold
    for d in [message_doc([entry], StringTable=[{"Code": 1, "Value": "a"}]),
              message_doc([{**entry, "ServicePathCode": 3}])]:
        with pytest.raises(rrjson.CodecError, match="bindings"):
            rrjson.decode(d)


def test_b64_array_length_threshold(env):
    def enc(value, type_str, **kw):
        return rrjson.encode(value, type_str, reg=env.reg, **kw)

    # Arrays longer than the threshold are written as $b64value, others in plain form
    assert enc(np.array([1.0, 2.0]), "double[]", b64_array_length_threshold=2)["$value"] == [1, 2]
    d = enc(np.array([1.0, 2.0, 3.0]), "double[]", b64_array_length_threshold=2)
    assert "$b64value" in d and "$value" not in d
    assert rrjson.loads(json.dumps(d)).tolist() == [1, 2, 3]
    # Off when None or negative, and b64=True wins
    for kw in ({}, {"b64_array_length_threshold": None}, {"b64_array_length_threshold": -1}):
        assert enc(np.arange(100.0), "double[]", **kw)["$value"] == list(range(100))
    assert "$b64value" in enc(np.zeros(0), "double[]", b64=True, b64_array_length_threshold=1000)
    # Scalars stay plain
    assert enc(1.5, "double", b64_array_length_threshold=0)["$value"] == 1.5
    # Multidimensional arrays count all their elements
    md = np.arange(4.0).reshape(2, 2, order="F")
    assert "$b64value" in enc(md, "double[*]", b64_array_length_threshold=3)["$value"]["array"]
    assert sorted(enc(md, "double[*]", b64_array_length_threshold=4)["$value"]["array"]) == [0, 1, 2, 3]

    # Namedarray arrays count namedarray elements, not numbers
    t = f"{TS3}.vector3[]"
    v = rrjson.decode({"$type": t, "$value": [{"x": 1, "y": 2, "z": 3}, {"x": 4, "y": 5, "z": 6}]}, reg=env.reg)
    assert isinstance(enc(v, t, b64_array_length_threshold=2)["$value"], list)
    d = enc(v, t, b64_array_length_threshold=1)
    assert "$b64value" in d
    assert np.array_equal(rrjson.decode(d, t, reg=env.reg), v)
    tv = f"{TS3}.vector3"
    v1 = rrjson.decode({"$type": tv, "$value": {"x": 1, "y": 2, "z": 3}}, reg=env.reg)
    assert enc(v1, tv, b64_array_length_threshold=0)["$value"] == {"x": 1, "y": 2, "z": 3}

    # Message element Data counts its numbers
    e = env.codec.from_json([1.5, 2.5], rrjson.parse_type("double[]"))
    assert rrjson.element_to_json(e, b64_array_length_threshold=2)["Data"] == [1.5, 2.5]
    assert set(rrjson.element_to_json(e, b64_array_length_threshold=1)["Data"]) == {"$b64value"}


def test_indent(env):
    a = np.array([1.0, 2.0])
    one_line = rrjson.dumps(a, "double[]")
    assert "\n" not in one_line
    assert rrjson.dumps(a, "double[]", indent=-1) == one_line
    lines = rrjson.dumps(a, "double[]", indent=0)
    assert lines.endswith("}\n")
    assert '\n"$value": [\n1.0,\n2.0\n]\n' in lines
    assert not any(x.startswith(" ") for x in lines.splitlines())
    indented = rrjson.dumps(a, "double[]", indent=2)
    assert indented.endswith("}\n") and '\n  "$value": [\n    1.0,' in indented
    for text in (one_line, lines, indented):
        assert rrjson.loads(text).tolist() == [1, 2]
