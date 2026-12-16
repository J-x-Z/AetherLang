#!/bin/sh
# Only run by run.sh against the three explicitly named, locally compiled test programs.
# Keep final artifacts and measurements. The ephemeral test identity is discarded.
set -eu
umask 077
: "${OUT:?}" "${LLVM:?}" "${FILEVEIL:?}" "${REF:?}" "${AETHER_BIN:?}"
cd "$OUT"
mkdir llvm
secret=$(mktemp -d "$TMPDIR/identity.XXXXXX")
trap 'rm -f "$secret/test.key"; rmdir "$secret"' EXIT
trap 'exit 1' INT TERM HUP
"$FILEVEIL" heritage-keygen --output "$secret/test.key" >/dev/null
sdk=$(xcrun --show-sdk-path)
plugin="$REF/scratch/official-pass/FileVeilWatermark.dylib"
sha() { shasum -a 256 "$1" | awk '{print $1}'; }
digest() { printf '%s' "$1" | shasum -a 256 | awk '{print $1}'; }
# FileVeil returns 4 for scoped, partial verification. Validate the JSON itself.
fv() {
    rc=0
    "$FILEVEIL" --json software "$@" --mode compiler --key "$secret/test.key" \
        --optimization "$opt" --llvm-directory "$LLVM" --plugin "$plugin" > "$OUT/work/fv.json" || rc=$?
    if [ "$rc" != 0 ] && [ "$rc" != 4 ]; then jq '.warnings' "$OUT/work/fv.json" >&2; exit "$rc"; fi
    jq -ce 'select(.result=="partially_verified" or .result=="verified_within_scope") |
      {result, input_sha256, network_used:.advanced.software.network_used,
       known:.advanced.software.binary.known_watermark, packets:.advanced.software.binary.packets,
       build:.advanced.software.build_metrics} | select(.network_used==false)' "$OUT/work/fv.json"
}
# Normalize only the three self-reported clock fields. Compare the whole QISA too.
measure() {
    bin=$1
    case "$program" in
        phase) set -- "$bits" "$PWD/$bin.aqi" ;;
        grover) set -- "$PWD/$bin.aqi" ;;
        fit) set -- ;;
    esac
    elapsed=$("$OUT/work/wall" "$bin.stdout" "$PWD/$bin" "$@")
    case "$program" in
        phase) jq -ceS 'select(.predicted==37) | del(.walsh_ns,.state_ns,.oracle_plus_state_ns)' "$bin.stdout" > "$bin.result"
               cmp "$bin.aqi" "$REF/scratch/phase8.aqi" ;;
        grover) grep -q 'marked=5 probability=0.94531250' "$bin.stdout"
                cp "$bin.stdout" "$bin.result"; cmp "$bin.aqi" "$REF/scratch/sdk-grover.aqi" ;;
        fit) cmp "$bin.stdout" "$OUT/fit.expected.json"; cp "$bin.stdout" "$bin.result" ;;
    esac
    cmp "$bin.result" base.result
    if [ "$iteration" -ge 2 ]; then printf '%s\n' "$elapsed" >> "$bin.ns"; fi
}

bits=$(jq -er '.flips[]|select(.flips==8)|.unmasked' "$REF/data/mutations.json")
for program in fit grover phase; do
    case "$program" in
        fit) ll=$OUT/fit.ll ;;
        grover) ll=$OUT/llvm/grover.ll; "$AETHER_BIN/aethc" "$AETHER_BIN/examples/vqpu/grover.aeth" -O2 --emit-llvm -o "$ll" ;;
        phase) ll=$OUT/llvm/phase.ll; "$AETHER_BIN/aethc" "$REF/src/phase.aeth" -O2 --emit-llvm -o "$ll" ;;
    esac
    source_hash=$(sha "$ll")
    work=math-audit-$program
    for opt in O2 O3 LTO; do
        dir=$OUT/llvm/$program-$opt
        mkdir "$dir"
        cd "$dir"
        if [ "$opt" = LTO ]; then set -- -O3 -flto "-Wl,-lto_library,$LLVM/lib/libLTO.dylib"
        else set -- "-$opt"; fi
        "$LLVM/bin/clang" -isysroot "$sdk" -mmacosx-version-min=11.0 "$@" "$ll" -o base
        fv mark "$ll" --work-id "$work" --copy-id test-37 --author "AetherLang test" \
            --version test-1 --output "$PWD/issued" > mark.json
        test "$(sha "$ll")" = "$source_hash"
        "$LLVM/bin/llvm-strip" -o base-s base
        "$LLVM/bin/llvm-strip" -o issued-s issued
        for file in base base-s issued issued-s; do
            case "$file" in
                base*) fv detect "$PWD/$file" > "$file.check"
                       jq -e '.known=="not_detected" and .packets==[]' "$file.check" >/dev/null ;;
                issued*) fv verify "$PWD/$file" > "$file.check"
                         jq -e --arg h "$source_hash" --arg w "$(digest "$work")" --arg c "$(digest test-37)" '
                           .known=="detected" and (.packets|length)==1 and (.packets[0]|
                           .signature=="valid" and .decoded and .carrier_witness_matches and
                           .input_sha256==$h and .work_id_digest==$w and .copy_id_digest==$c)' "$file.check" >/dev/null ;;
            esac
            test "$(sha "$file")" = "$(jq -r '.input_sha256' "$file.check")"
        done
        test "$(jq -r '.packets[0].packet_sha256' issued.check)" = "$(jq -r '.packets[0].packet_sha256' issued-s.check)"
        iteration=0
        while [ "$iteration" -lt 10 ]; do
            if [ $((iteration%2)) = 0 ]; then order="base issued base-s issued-s"
            else order="issued-s base-s issued base"; fi
            for file in $order; do measure "$file"; done
            iteration=$((iteration+1))
        done
        for file in base base-s issued issued-s; do
            case "$file" in *-s) baseline=base-s ;; *) baseline=base ;; esac
            jq -cn --arg program "$program" --arg opt "$opt" --arg kind "$file" --arg ir "$source_hash" \
                --argjson bytes "$(wc -c < "$file")" --argjson baseline "$(wc -c < "$baseline")" \
                --slurpfile ns "$file.ns" --slurpfile check "$file.check" '
                if ($ns|length)!=8 then error("missing times") else
                {program:$program,opt:$opt,variant:$kind,ir_sha256:$ir,semantic_checks:10,
                 recognition:$check[0].known,signature:($check[0].packets[0].signature//null),
                 copy_and_input_checked:($check[0].known=="detected"),verifier_result:$check[0].result,
                 sha256:$check[0].input_sha256,bytes:$bytes,delta_vs_matching_base:$bytes-$baseline,
                 process_ns:$ns,median_ns:($ns|sort|((.[3]+.[4])/2)),p95_ns:($ns|max)} end' >> "$OUT/llvm/rows.ndjson"
        done
    done
done
jq -se 'if length!=36 then error("incomplete LLVM sweep") else
 {scope:"Mac ARM64, macOS 11 minimum. Local fixture credentials only. One representative input per workload. Includes launch, redirected output, program I/O and wait. 2 warm-ups, 8 alternating samples, nearest-rank p95.",
  recognized:([.[]|select(.recognition=="detected")]|length), unmarked:([.[]|select(.recognition=="not_detected")]|length),
  rows:.} end' "$OUT/llvm/rows.ndjson" > "$OUT/llvm.json"
