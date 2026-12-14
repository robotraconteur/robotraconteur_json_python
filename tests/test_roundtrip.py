"""Round trip tests, with the Robot Raconteur Python bindings as the reference for packing.

For each type and seed: random canonical JSON -> schema checks -> codec -> elements -> core unpack -> core pack ->
elements -> codec -> JSON, which must equal the original. The elements the codec builds must serialize to the same
bytes as the elements the core packs.
"""

import json
import random
import zlib

import pytest
import RobotRaconteur.RobotRaconteurPython as RRP
from RobotRaconteur import RobotRaconteurPythonUtil as U

from conftest import all_named
from gen import Gen
from robotraconteur_json.element import from_swig, normalize, to_bytes, to_swig
from robotraconteur_json.message_codec import element_from_json, element_to_json
from robotraconteur_json.types import NUMERIC, TypeDef, parse_type
from robotraconteur_json.value_codec import is_envelope

SEEDS = 12

PRIMITIVE_TYPES = [p + s for p in NUMERIC for s in ("", "[]", "[3]", "[4-]", "[*]", "[2,3]", "{list}", "{string}")]
PRIMITIVE_TYPES += ["double[]{int32}", "string", "string{list}", "string{string}", "varvalue{string}",
                    "varvalue{int32}", "varvalue{list}", "uint8[2,]"]


def named_types():
    out = [n for n in all_named("struct")]
    for n in all_named("pod") + all_named("namedarray"):
        out += [n, n + "[]", n + "[2]", n + "[3-]", n + "[*]", n + "[2,2]"]
    out += [n + "{list}" for n in all_named("struct")[:20]]
    out += [n for n in all_named("enum")]
    return out


def dumps(v):
    return json.dumps(v, sort_keys=True, allow_nan=False, ensure_ascii=False)


def core_repack(env, e1, t):
    """Unpack the codec's element with the core, pack it again, and check the bytes match"""
    s1 = to_swig(e1)
    value = U.UnpackMessageElement(s1, str(t), None, env.node)
    s2 = U.PackMessageElement(value, str(t), None, env.node)
    b1 = bytes(RRP.MessageElementToBytes(s1))
    b2 = bytes(RRP.MessageElementToBytes(s2))
    assert b1 == b2, "codec elements differ from core packing"
    return normalize(s2)


def add_envelopes(env, v, t: TypeDef, r: random.Random, in_pod=False):
    """Wrap values in envelopes with metadata, at random, following the type"""
    reg = env.reg
    if v is None:
        return v
    if t.base == "varvalue" and not t.container:
        inner_t = parse_type(v["$type"])
        if "$value" in v:
            v = {**v, "$value": add_envelopes(env, v["$value"], inner_t, r, False)}
            if is_envelope(v["$value"]):
                v["$value"] = v["$value"]["$value"]
        return {**v, "$x-test-meta": r.randint(0, 9)} if r.random() < 0.5 else v
    if t.container:
        item = t.item()
        if isinstance(v, list):
            v = [add_envelopes(env, x, item, r) for x in v]
        else:
            v = {k: add_envelopes(env, x, item, r) for k, x in v.items()}
    elif t.base not in NUMERIC and t.base != "string":
        nt = reg.get(t.base)
        if nt.kind in ("struct", "pod", "namedarray"):
            pod = nt.kind != "struct"

            def obj(o):
                return {f: add_envelopes(env, o[f], ft, r, pod) for f, ft in nt.fields}
            if t.array == "multidim":
                v = {"dims": v["dims"], "array": [obj(o) for o in v["array"]]}
            elif t.array:
                v = [obj(o) for o in v]
            else:
                v = obj(v)
    if r.random() < 0.3:
        env_v = {"$value": v, "$x-test-meta": {"note": "metadata", "n": r.randint(0, 9)}}
        if r.random() < 0.5:
            env_v["$type"] = str(t)
        return env_v
    return v


def check_type(env, type_str):
    t = parse_type(type_str)
    gen = Gen(env.reg, seed=zlib.crc32(type_str.encode()))
    validator = env.validator(t)
    for seed in range(SEEDS):
        r = random.Random(seed)
        j = gen.value(t)
        doc = {"$type": str(t), "$value": j}
        env.base.validate(doc)
        validator.validate(doc)

        e1 = env.codec.from_json(j, t)
        s2 = core_repack(env, e1, t)
        e2 = from_swig(s2)
        ref_bytes = to_bytes(e2)
        assert to_bytes(e1) == ref_bytes

        # Plain JSON round trip
        assert dumps(env.codec.to_json(e2, t)) == dumps(j)

        # Base64 for all numeric data
        jb = env.codec.to_json(e2, t, b64=True)
        docb = {**jb, "$type": str(t)} if is_envelope(jb) else {"$type": str(t), "$value": jb}
        env.base.validate(docb)
        validator.validate(docb)
        assert to_bytes(env.codec.from_json(jb, t)) == ref_bytes

        # Envelopes and metadata anywhere
        jn = add_envelopes(env, j, t, r)
        docn = {"$type": str(t), "$value": jn} if not is_envelope(jn) else {**jn, "$type": str(t)}
        env.base.validate(docn)
        validator.validate(docn)
        assert to_bytes(env.codec.from_json(jn, t)) == ref_bytes

        # Message element form, exact and compact
        for b64 in (False, True):
            m = element_to_json(e2, b64=b64)
            env.base.validate({"$type": "$messageelement", "$value": m})
            e4 = element_from_json(json.loads(dumps(m)))
            assert to_bytes(e4) == ref_bytes
            assert bytes(RRP.MessageElementToBytes(to_swig(e4), 4)) == bytes(RRP.MessageElementToBytes(s2, 4))
        mc = element_to_json(e2, compact=True)
        env.base.validate({"$type": "$messageelement", "$value": mc})
        assert to_bytes(element_from_json(mc)) == ref_bytes


@pytest.mark.parametrize("type_str", PRIMITIVE_TYPES)
def test_primitive(env, type_str):
    check_type(env, type_str)


@pytest.mark.parametrize("type_str", named_types())
def test_named(env, type_str):
    check_type(env, type_str)
