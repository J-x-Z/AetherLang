#!/bin/sh
# Optional, external reference only. Run the archived FileVeil scripts verbatim,
# in a private copy. No AetherLang runtime code depends on Python or FileVeil.
set -eu
umask 077
: "${REF:?}" "${FV_STUDY:?}" "${FV_TREE:?}" "${FILEVEIL:?}" "${PYTHON:?}"
unset PYTHONOPTIMIZE PYTHONPATH
export PYTHONDONTWRITEBYTECODE=1
check() { test "$(shasum -a 256 "$1" | awk '{print $1}')" = "$2" || { echo "Digest mismatch for $1" >&2; exit 1; }; }
cd "$FV_STUDY"
check SHA256SUMS 7da148055ae11909b7f079902e22f5242e99378cbda7b9edf08134d5b35bf6f8
shasum -a 256 -c SHA256SUMS > "$OUT/archive-verification.txt"
check "$AETHER_BIN/manifest.json" 33ec84902c1021ba56d9817382e7d3ad957f09034b5ff09974e84dc7161f4291
check "$FILEVEIL" d56243357e4273bbf800e1f87b2e50e9ebb3c836fdc450ccbc14d336a4e5f92f
check "$FV_TREE/tools/verify-evidence.py" dfa0ca577b8c6dab7ed89af0188b378b1c0b5e23d91404f8be135ce255ffdd9c
check "$FV_TREE/tools/software-watermark/oracle.py" 1131f50e7d03683d06f10c5aac547e614a0b1e0e0dea6cdc7c4d8250c4056aa2
check "$FV_TREE/tools/software-watermark/crypto_oracle.py" a49bde06e34238b19e584a7e9c5d7ffbce26d629253c709defddf580a158b21f
check scratch/official-pass/FileVeilWatermark.dylib 2012b484b9eb2e167fce3bd7a27db609dceb7b288532d611106bb8e838295ab2
"$PYTHON" -B -c 'import cryptography,numpy; assert __debug__'
mkdir -p "$REF/src" "$REF/data" "$REF/scratch/official-pass"
for name in fixture.py check.py study.py embedded.py capacity.py optimizer.aeth embedded.aeth phase.aeth \
            native.py binding.py phase_test.py resident.aeth resident.py device.py crypto.aeth crypto.c; do
    cp "src/$name" "$REF/src/"
done
cp scratch/official-pass/FileVeilWatermark.dylib scratch/official-pass/fileveil-plugin.json "$REF/scratch/official-pass/"
cp data/local-pass.json "$REF/data/"
cp -R data/example "$REF/data/"
for run in . replay.XMkgKz; do
    dest=$REF/check-$run
    mkdir -p "$dest/src" "$dest/scratch"
    cp "$REF"/src/*.py "$dest/src/"
    cp -R "$run/data" "$dest/"
    cp "$run"/scratch/cpu*.json "$run/scratch/phase" "$dest/scratch/"
    (cd "$dest" && "$PYTHON" -B src/check.py --read-only > readback.txt)
done
cd "$REF"
export TMPDIR=$REF/scratch
reference() { "$PYTHON" -B "src/$1.py"; }
reference study > study.log
aethc build src/optimizer.aeth -O2 -o scratch/optimizer
reference capacity > capacity.log
aethc build src/phase.aeth -O2 --backend llvm -o scratch/phase
aethc build src/phase.aeth -O2 --backend c -o scratch/phase-c
reference phase_test > phase.log
if [ "${FV_METAL:-0}" = 1 ]; then
    cc -O2 -c "$AETHER_BIN/runtime/compute/loader.c" -o scratch/loader.o
    aethc build src/resident.aeth -O2 --link-object scratch/loader.o -o scratch/resident
    reference resident > resident.log
    reference device > device.log
fi
reference embedded > embedded.log
reference native > native.log
"$PYTHON" -B src/native.py --grover > grover.log
"$PYTHON" -B src/binding.py --native > binding.log
test -z "$(find scratch \( -name '*.key' -o -name key.test \) -print)"
cc -std=c11 -D_POSIX_C_SOURCE=200809L -O2 -Wall -Wextra -Werror -I"$OPENSSL_ROOT/include" -c src/crypto.c -o scratch/crypto.o
aethc build src/crypto.aeth -O2 --link-object scratch/crypto.o --link-object "$LIBCRYPTO" -o scratch/crypto
scratch/crypto data/example/manifest.json data/example/work.aqi > data/crypto.json
scratch/crypto data/linked/example/manifest.json data/linked/example/work.aqi combined > data/open37.json
scratch/crypto data/linked/example38/manifest.json data/linked/example38/work.aqi combined > data/open38.json
