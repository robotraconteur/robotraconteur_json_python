"""Values that must be rejected, by the codec and, where JSON Schema can express it, by the generated schema."""

import pytest

from robotraconteur_json.types import parse_type
from robotraconteur_json.value_codec import CodecError

S3 = "com.robotraconteur.testing.TestService3"
POSE = "com.robotraconteur.geometry.Pose"
POSE_OK = {"orientation": {"w": 1, "x": 0, "y": 0, "z": 0}, "position": {"x": 0, "y": 0, "z": 0}}

# (type, JSON value, whether the generated schema also rejects it)
CASES = [
    ("double", "nan", True),
    ("double", [1.0], True),
    ("int32", 2**31, True),
    ("int32", 1.5, True),
    ("int32", True, True),
    ("uint8", -1, True),
    ("int64", 2**53, True),                        # plain integers only up to 2^53-1
    ("int64", -2**53, True),
    ("int64", 1.5, True),
    ("uint64", -1, True),
    ("int64", "01", True),
    ("int64", "9223372036854775808", False),       # regex checks digits, not range
    ("uint64", "-1", True),
    ("bool", 1, True),
    ("cdouble", {"real": 1}, True),
    ("double[3]", [1, 2], True),
    ("double[4-]", [1, 2, 3, 4, 5], True),
    ("double[]", None, True),
    ("double[*]", {"dims": [2, 2], "array": [1, 2, 3]}, False),   # product of dims
    ("double[*]", {"dims": [], "array": []}, True),
    ("double[2,2]", {"dims": [4], "array": [1, 2, 3, 4]}, True),
    ("string", 5, True),
    ("string", "\ud800", False),                  # unpaired surrogate; JSON Schema cannot see it
    ("string{string}", {"\udc00x": "a"}, False),
    ("double{string}", {"$a": 1}, True),
    ("double{string}", {"%41a": 1}, True),
    ("double{int32}", {"x": 1}, True),
    ("double{int32}", {"2147483648": 1}, False),  # key pattern checks digits, not range
    ("double", {"$value": 1, "$b64value": "AAAAAAAAAAA="}, True),
    ("double", {"$value": 1, "other": 2}, True),
    ("double", {"$type": "single", "$value": 1}, True),
    ("double", {"$value": {"$value": 1}}, True),
    ("string", {"$b64value": "AAAA"}, True),
    ("double", {"$b64value": "AAAAAAAAAA=="}, False),  # 7 bytes is not a double
    ("double[3]", {"$b64value": "AAAAAAAAAAA="}, False),  # one double, three needed
    ("varvalue", 1.5, True),
    ("varvalue", {"$value": 1}, True),
    ("varvalue", {"$type": "varvalue", "$value": 1}, True),
    ("varvalue", {"$type": "$message", "$value": {}}, True),
    ("varvalue", {"$type": "double[]", "$value": ["x"]}, True),   # the schema checks varvalues of primitive types
    ("varvalue", {"$type": "double[]", "$value": [1], "$schema": "x"}, True),
    ("double[3]", [1, 2, {"$value": 3}], True),    # the elements of an array are plain
    ("double", {"$value": 1, "$robotraconteur-robdef": []}, True),
    ("double", {"$b64value": "AAAAAAAA+D9="}, False),  # unused bits set; the schema checks only the characters
    ("double", {"$b64value": "AAAAAAAA+D8"}, False),   # no padding
    ("double[*]", {"$b64value": "AAAAAAAA+D8="}, True),  # base64 only for the array of a multidim array
    ("double[*]", {"dims": [1], "array": {"$type": "double[1]", "$value": [1]}}, True),
    ("double[2]", {"$type": "double[3]", "$value": [1, 2]}, False),  # the stated length is checked by readers
    ("double[]", {"$type": "double[*]", "$value": [1]}, True),
    ("double[*]", {"dims": [1], "array": [1], "x": 1}, True),
    ("int32", "1", True),
    (POSE, {**POSE_OK, "end": 1}, True),            # keywords are not field names
    (POSE, {**POSE_OK, "position": {"$value": POSE_OK["position"], "$schema": "x"}}, True),
    (f"{S3}.testenum1", {"value": 1}, True),
    (POSE, {**POSE_OK, "bad name": 1}, True),      # unknown fields must have valid names in the schema
    (POSE, {"orientation": POSE_OK["orientation"]}, True),
    (POSE, {**POSE_OK, "$meta": 1}, True),
    (f"{S3}.testpod2", None, True),
    (f"{S3}.vector3", None, True),
    (f"{S3}.vector3", {"x": 1, "y": 2}, True),
    (f"{S3}.testenum1", "not_a_value", True),
    (f"{S3}.testenum1", {"name": "value1"}, True),
]


@pytest.mark.parametrize("type_str,value,schema_rejects", CASES, ids=[f"{t}:{v!r}"[:60] for t, v, _ in CASES])
def test_rejected(env, type_str, value, schema_rejects):
    t = parse_type(type_str)
    with pytest.raises(CodecError):
        env.codec.from_json(value, t)
    assert (not env.value_validator(t).is_valid(value)) == schema_rejects
