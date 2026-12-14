"""Documents written by the C++ codec, read and written again by this codec: the text must be byte for byte the same.

The C++ test JsonCodec.CrossCodecFiles writes them to json_out/xcodec of its build directory, which run_tests.sh mounts
when it exists. File names give the options they were written with: _i<indent>_t<threshold>.json, with m for -1, and
_tb64 for b64=True. The documents embed their service definitions, so this codec can read the C++ test types. When the
two codecs write the same text, files in version control do not change when written by the other codec.
"""

import json
import os
import re

import pytest
import RobotRaconteur.RobotRaconteurPython as RRP

import robotraconteur_json as rrjson
from conftest import CPP_OUTPUT

NAME = re.compile(r"(.+)_i(m1|[0-9]+)_t(m1|b64|[0-9]+)\.json")
FILES = sorted(f for f in os.listdir(CPP_OUTPUT) if NAME.fullmatch(f)) if os.path.isdir(CPP_OUTPUT) else []


def _option(s):
    return -1 if s == "m1" else int(s)


@pytest.mark.skipif(not FILES, reason=f"no C++ codec output in {CPP_OUTPUT}")
@pytest.mark.parametrize("name", FILES or ["none"])
def test_same_text_as_cpp(env, name):
    with open(os.path.join(CPP_OUTPUT, name), encoding="utf-8", newline="") as f:
        text = f.read()
    m = NAME.fullmatch(name)
    indent = _option(m.group(2))
    b64 = m.group(3) == "b64"
    threshold = None if b64 else _option(m.group(3))
    doc = json.loads(text)
    try:
        value = rrjson.loads(text)
    except rrjson.CodecError as e:
        if "Python bindings cannot hold" in str(e):
            pytest.skip(str(e))
        raise
    if isinstance(value, (RRP.Message, RRP.MessageEntry, RRP.MessageElement)):
        out = rrjson.dumps(value, indent=indent, b64=b64, b64_array_length_threshold=threshold)
    else:
        out = rrjson.dumps(value, doc["$type"], robdefs=rrjson.document.ROBDEF_KEY in doc, indent=indent,
                           b64=b64, b64_array_length_threshold=threshold)
    assert out == text
