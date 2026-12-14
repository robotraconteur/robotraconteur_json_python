# robotraconteur-json

[![CI](https://github.com/robotraconteur/robotraconteur_json_python/actions/workflows/ci.yml/badge.svg)](https://github.com/robotraconteur/robotraconteur_json_python/actions/workflows/ci.yml)

Reference codec and round trip tests for the Robot Raconteur JSON encoding.

It implements the draft Robot Raconteur JSON encoding, specified in `draft/json_encoding.md` and
`draft/robotraconteur.schema.json` of [robotraconteur_standards](https://github.com/robotraconteur/robotraconteur_standards),
and is tested against the Robot Raconteur Python bindings (pip `robotraconteur` 1.3.2).

## Installing

```sh
pip install .            # the codec
pip install '.[schema]'  # also validation with jsonschema
```

```python
import numpy as np
import RobotRaconteur as RR
import robotraconteur_json

node = RR.RobotRaconteurNode.s
node.RegisterServiceTypeFromFile("experimental.example")

text = robotraconteur_json.dumps(np.array([1.5, 2.0]), "double[]")
# '{"$schema": "https://robotraconteur.com/schemas/json/1.0/robotraconteur.schema.json",
#   "$type": "double[]", "$value": [1.5, 2.0]}'
robotraconteur_json.loads(text)                          # array([1.5, 2. ])

s = node.NewStructure("experimental.example.MyStruct")
text = robotraconteur_json.dumps(s, "experimental.example.MyStruct", robdefs=True, indent=2)
s2 = robotraconteur_json.loads(text, "experimental.example.MyStruct")
```

| Function | Does |
| --- | --- |
| `dumps(value, type, *, b64, b64_array_length_threshold, indent, compact, robdefs, node, reg, **json_kwargs)` | Value to JSON text |
| `loads(text, type=None, *, node, reg)` | JSON text to value |
| `encode(...)`, `decode(doc, ...)` | The same, with the document as Python dicts and lists |

- Values are the ones the bindings use: numpy arrays, structures from `NewStructure`, dicts, lists and `VarValue`.
  The core packs and unpacks them, so named types must be registered with the node (`node`, by default
  `RobotRaconteurNode.s`).
- A `Message`, `MessageEntry` or `MessageElement` is written as `$message`, `$messageentry` or `$messageelement`,
  with no type argument, and read back as the same class.
- `dumps` writes `$schema` first, with the versioned URI of the base schema (`BASE`), so files can be recognized
  and their encoding version known. `loads` compares `$schema` as a string: a URI under
  `https://robotraconteur.com/schemas/json/` must give a version, `<major>.<minor>/`, of major version 1, and any
  minor version is read (`schema_version(doc)`). Any other `$schema`, such as a generated schema, or none, is read as
  version 1.
- `b64=True` writes numeric and namedarray arrays, and all numeric message element `Data`, as `$b64value`. Other
  scalars are written in plain form, as the C++ codec writes them. `compact=True` leaves out message fields that are empty.
- `b64_array_length_threshold=n` writes numeric and namedarray arrays, and numeric message element `Data`, with more
  than `n` elements as `$b64value`, and shorter ones in plain form, so small arrays stay readable and large ones
  compact. A namedarray array counts namedarray elements, and a multidimensional array all its elements. Scalars
  stay plain. `None` or a negative value, the default, turns it off, and `b64=True` writes every array as
  `$b64value`. An array that grows past `n` changes form, so a line diff shows all of it changed.
- `indent` `None` or negative writes one line with no spaces. `0` writes one element per line with no indentation,
  for small diffs in version control, and a positive value indents each level by that many spaces. Both write
  `"key": value` and end with a newline.
- `dumps` writes the same text as the C++ codec (`JsonCodec`) given the same options, so a file in version control
  does not change when the other codec writes it. Doubles are written as Python's `repr()` writes them (`1.0`,
  `1e-07`), and singles as the `repr()` of the double nearest their shortest decimal. `tests/test_cross_codec.py`
  checks this against files the C++ tests write.
- `robdefs=True` adds `$robotraconteur-robdef` with the service definitions the document needs, including imports
  and the types of varvalues. `loads` registers any of these the node does not already have, so a fresh node can
  read the document.
- `loads` with a `type` checks the document's `$type`. With `type="varvalue"` it accepts any type and returns a
  `VarValue`. `dumps(VarValue(...), "varvalue")` writes the value's own type as `$type`.
- Enums are written and read as their number, an `int32`. Names are not accepted.
- `loads` reads decimals exactly and rounds each `single` once, straight from the decimal. `decode` of a document
  already parsed with `json.loads` gets doubles, which can differ in the last bit of a `single`; parse with
  `parse_float=decimal.Decimal` to avoid this.
- `reg` is a `TypeRegistry`. By default it is built from the node's registered types on each call; pass one to
  avoid that when converting many values.
- `loads` reads any legal JSON number for `double` and `single`, and rejects one too large for the type, such as
  `1e39` for a `single`, rather than reading it as infinity. Integers must be written without a fraction or exponent,
  and not as `-0`.
- Invalid documents raise `robotraconteur_json.CodecError`. Besides type errors, this includes JSON nested more than
  512 deep, duplicate property names (in `loads`), strings with unpaired surrogates, base64 that is not strict, an
  envelope where one is not allowed, such as an element of an array, and `$schema` or `$robotraconteur-robdef` below
  the root. Metadata is ignored, including names that writers must not use, such as `$ref`.
- Properties of a structure, pod or namedarray that are not fields are ignored, so documents written with a newer
  service definition can be read, but their names must be valid field names, not keywords. `int64` and `uint64` are
  written as strings, and also read from JSON integers up to 2^53-1.
- The `$type` of an envelope must name the declared type, except that an array may state any length, which the value
  must also meet.
- The `$message`, `$messageentry` and `$messageelement` forms implement the optional JSON Message Profile. Their
  objects are closed, and stated flags must include the flag of every property present. Without stated flags, the
  flags are those derived from the properties present together with the version 2 flags, since the core writes
  version 2 messages only with them and libraries without version 4 write no flags. Writers state flags only when they
  differ from these. The bindings cannot hold `StringTable` and `ServicePathCode`, so
  messages that have them raise `CodecError`.

Lower level: `Codec(reg).from_json(value, t)` and `.to_json(element, t)` convert plain-form JSON to and from
`robotraconteur_json.Element` trees, `to_swig` and `from_swig` convert those to and from binding `MessageElement`s, and
`base_validator()` and `type_validator(reg, t)` validate documents against the base schema and a type's schema.

The base schema ships in the package as `robotraconteur_json/schemas/robotraconteur.schema.json`
(`load_schema()`). It is a copy of the draft; `tests/test_package.py` fails if the two differ.

## Layout

| Path | Contents |
| --- | --- |
| `robotraconteur_json/types.py` | Reads service definitions with the core parser and resolves type names |
| `robotraconteur_json/element.py` | Plain Python message element tree, and conversion to and from the bindings |
| `robotraconteur_json/value_codec.py` | JSON values to and from element trees, following service definition types |
| `robotraconteur_json/message_codec.py` | The `$message`, `$messageentry` and `$messageelement` forms |
| `robotraconteur_json/document.py` | `dumps`, `loads`, `encode` and `decode` for whole documents |
| `robotraconteur_json/schema.py` | The bundled base schema, and validators for any document or one type |
| `robotraconteur_json/schema_gen.py` | A JSON Schema for one type, by the rules of "Generated Schemas", built from the `$defs` of the base schema |
| `tests/gen.py` | Random values of any type, in canonical form |
| `tests/test_roundtrip.py` | Value round trips for every type in the test and standard service definitions |
| `tests/test_messages.py` | Message round trips through version 2 and version 4 wire bytes |
| `tests/test_negative.py` | Values that the codec, and where possible the schema, must reject |
| `tests/test_document.py` | `dumps` and `loads` for every type, messages, varvalue roots and embedded robdefs |
| `tests/test_package.py` | The installed package, its public API, and the bundled schema against the draft |
| `tests/test_standard_cases.py` | The shared cases of the standard (`schema/tests` of robotraconteur_standards) read by the codec |
| `tests/test_cross_codec.py` | Documents written by the C++ codec, written again by this codec to the same text |

## Running

```sh
./run_tests.sh -q
```

This builds the `rr-json-dev` podman image, builds a wheel from a copy of the source, installs it, and runs the tests
against the installed package, not the source tree. It mounts these read-only, from checkouts next to this one by
default:

| Variable | Repository | Used |
| --- | --- | --- |
| `RR_SOURCE` | [robotraconteur](https://github.com/robotraconteur/robotraconteur) | `test/robdef` |
| `RR_STANDARD_ROBDEF` | [robotraconteur_standard_robdef](https://github.com/robotraconteur/robotraconteur_standard_robdef) | `group1`, `group2` |
| `RR_STANDARDS` | [robotraconteur_standards](https://github.com/robotraconteur/robotraconteur_standards) | `draft` and `schema/tests`, optional |
| `RR_CPP_OUTPUT` | A C++ build of robotraconteur, default `../build-noble/test/json_out/xcodec` | Output of the `JsonCodec.CrossCodecFiles` test, optional |

Set the variables, or put them in `local.env`, to use other locations. Service definitions whose imports are missing
are left out. Without the standards checkout, the check that the bundled schema matches the draft, and the shared
cases of the standard, are skipped.

Outside the container, set `RR_JSON_ROBDEFS` to the robdef directories, separated by `:` (`;` on Windows), and
`RR_JSON_SCHEMA` to the draft schema file, `RR_JSON_STANDARD_CASES` to `schema/tests` of the standards, then run `pytest` from a copy of `tests` with the wheel installed.

GitHub Actions ([.github/workflows/ci.yml](.github/workflows/ci.yml)) builds the sdist and wheel, then tests the
wheel on Linux with Python 3.9, 3.12 and 3.14, and on Windows and macOS with Python 3.12. It checks out the
service definitions from `robotraconteur/robotraconteur` and `robotraconteur/robotraconteur_standard_robdef`. The
draft schema is not checked out until the JSON encoding is merged into `robotraconteur/robotraconteur_standards`.

## What the tests check

For each type and seed, a random value in canonical JSON is:

1. Validated against the base schema and a schema generated for its type.
2. Decoded to message elements, which must serialize to the same bytes as the core packs them, after the core
   unpacks the elements and packs the value again.
3. Encoded again, which must give the same JSON text.
4. Written with `$b64value` for all numeric data, with random envelopes and metadata, and in `$messageelement` form.
   Each must validate and decode to the same bytes, and the message element form also to the same version 4 bytes.

Messages are built with random header and entry fields and flags, serialized by the core as version 2 or 4, converted
to `$message` JSON and back, and serialized again; the bytes must match.

## License

Apache-2.0. See [LICENSE](LICENSE).
