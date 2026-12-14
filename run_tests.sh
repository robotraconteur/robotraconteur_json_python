#!/bin/sh
# Build the robotraconteur-json wheel and run the tests against it in the rr-json-dev podman container.
#
# The service definitions and the draft schema are mounted read-only from checkouts of these repositories. Set the
# variables, or put them in local.env, to use other locations:
#
#   RR_SOURCE              robotraconteur/robotraconteur                 (test/robdef)
#   RR_STANDARD_ROBDEF     robotraconteur/robotraconteur_standard_robdef (group1, group2)
#   RR_STANDARDS           robotraconteur/robotraconteur_standards       (draft/robotraconteur.schema.json, schema/tests)
#   RR_CPP_OUTPUT          test/json_out/xcodec in a C++ build directory, written by the JsonCodec.CrossCodecFiles test
set -e
cd "$(dirname "$0")"
[ -f local.env ] && . ./local.env
RR_SOURCE=${RR_SOURCE:-../robotraconteur}
RR_STANDARD_ROBDEF=${RR_STANDARD_ROBDEF:-../robotraconteur_standard_robdef}
RR_STANDARDS=${RR_STANDARDS:-../robotraconteur_standards}
RR_CPP_OUTPUT=${RR_CPP_OUTPUT:-../build-noble/test/json_out/xcodec}

for d in "$RR_SOURCE/test/robdef" "$RR_STANDARD_ROBDEF/group1" "$RR_STANDARD_ROBDEF/group2"; do
    [ -d "$d" ] || { echo "missing $d; see the top of $0" >&2; exit 1; }
done
# The draft schema is optional: without it, the check that the bundled copy matches is skipped
SCHEMA_MOUNT=""
[ -d "$RR_STANDARDS/draft" ] && SCHEMA_MOUNT="-v $(realpath "$RR_STANDARDS/draft"):/schema:ro"
# So are the shared test cases of the standard: without them, tests/test_standard_cases.py is skipped
[ -d "$RR_STANDARDS/schema/tests" ] && SCHEMA_MOUNT="$SCHEMA_MOUNT -v $(realpath "$RR_STANDARDS/schema/tests"):/standard-cases:ro"
# And the output of the C++ codec's CrossCodecFiles test: without it, tests/test_cross_codec.py is skipped
[ -d "$RR_CPP_OUTPUT" ] && SCHEMA_MOUNT="$SCHEMA_MOUNT -v $(realpath "$RR_CPP_OUTPUT"):/cpp-output:ro"

podman build -q -t rr-json-dev . >/dev/null
# shellcheck disable=SC2086
exec podman run --rm \
    -v "$PWD":/src:ro \
    -v "$(realpath "$RR_SOURCE/test/robdef")":/robdef/test:ro \
    -v "$(realpath "$RR_STANDARD_ROBDEF/group1")":/robdef/std1:ro \
    -v "$(realpath "$RR_STANDARD_ROBDEF/group2")":/robdef/std2:ro \
    $SCHEMA_MOUNT \
    -e PYTHONDONTWRITEBYTECODE=1 \
    rr-json-dev sh -c '
        set -e
        cp -r /src /build && cd /build
        pip wheel -q --no-deps --no-build-isolation -w /dist .
        pip install -q --no-deps /dist/robotraconteur_json-*.whl
        cp -r /src/tests /work && cd /work
        pytest -p no:cacheprovider "$@"' sh "$@"
