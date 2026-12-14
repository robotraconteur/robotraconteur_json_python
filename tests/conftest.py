import glob
import json
import os
import re

import pytest

import RobotRaconteur as RR  # noqa: E402
from jsonschema import Draft202012Validator  # noqa: E402
from referencing import Registry, Resource  # noqa: E402

from robotraconteur_json.schema import load_schema  # noqa: E402
from robotraconteur_json.schema_gen import BASE, SchemaGenerator  # noqa: E402
from robotraconteur_json.types import TypeRegistry  # noqa: E402
from robotraconteur_json.value_codec import Codec  # noqa: E402

ROBDEF_DIRS = os.environ.get("RR_JSON_ROBDEFS", "/robdef/test:/robdef/std1:/robdef/std2").split(os.pathsep)
# The draft schema in the standards repository; the tests use the copy bundled in the package
DRAFT_SCHEMA = os.environ.get("RR_JSON_SCHEMA", "/schema/robotraconteur.schema.json")
# The shared test cases of the standard, schema/tests in the standards repository
STANDARD_CASES = os.environ.get("RR_JSON_STANDARD_CASES", "/standard-cases")
# Documents written by the C++ codec's CrossCodecFiles test, in json_out/xcodec of its build directory
CPP_OUTPUT = os.environ.get("RR_JSON_CPP_OUTPUT", "/cpp-output")


def robdef_texts():
    files = []
    for d in ROBDEF_DIRS:
        files += sorted(glob.glob(os.path.join(d, "*.robdef")))
    texts = {}
    for f in files:
        text = open(f, encoding="utf-8").read()
        name = re.search(r"^\s*service\s+(\S+)", text, re.M).group(1)
        texts[name] = (text, set(re.findall(r"^\s*import\s+(\S+)", text, re.M)))
    # Leave out definitions whose imports are missing, and those that import them
    while True:
        bad = [n for n, (_, imports) in texts.items() if not imports <= texts.keys()]
        if not bad:
            break
        for n in bad:
            del texts[n]
    return [text for text, _ in texts.values()]


class Env:
    def __init__(self):
        texts = robdef_texts()
        self.reg = TypeRegistry()
        self.reg.add_robdefs(texts)
        self.node = RR.RobotRaconteurNode.s
        self.node.RegisterServiceTypes(texts)
        self.codec = Codec(self.reg)
        self.schema = load_schema()
        Draft202012Validator.check_schema(self.schema)
        self.registry = Registry().with_resource(BASE, Resource.from_contents(self.schema))
        self.base = Draft202012Validator(self.schema, registry=self.registry)
        self._validators = {}

    def validator(self, t):
        key = str(t)
        if key not in self._validators:
            s = SchemaGenerator(self.reg).document(t)
            Draft202012Validator.check_schema(s)
            self._validators[key] = Draft202012Validator(s, registry=self.registry)
        return self._validators[key]

    def value_validator(self, t):
        """A validator for a value of type t at an ordinary position, where envelopes are allowed"""
        g = SchemaGenerator(self.reg)
        s = g.value(t)
        s = {"$schema": "https://json-schema.org/draft/2020-12/schema", **s, "$defs": g.defs}
        Draft202012Validator.check_schema(s)
        return Draft202012Validator(s, registry=self.registry)


_env = None


@pytest.fixture(scope="session")
def env():
    global _env
    if _env is None:
        _env = Env()
    return _env


def all_named(kind):
    reg = TypeRegistry()
    reg.add_robdefs(robdef_texts())
    return sorted(n for n, t in reg.types.items() if t.kind == kind)
