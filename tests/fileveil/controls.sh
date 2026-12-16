#!/bin/sh
# Independent controls against the archived reader and unmodified FileVeil CLI.
set -eu
umask 077
cd "$OUT"
mkdir controls
cd controls
# Exhaust all circular starts on the original label 37, including blocks that
# may overlap a different identifier. The archived Aether program owns decoding.
jq -r '.flips[]|select(.flips==0)|.unmasked as $s |
  (8,16,32) as $width | range(64) as $start |
  [$width,$start,([range(64) as $i | $s[$i:$i+1] as $b |
  if (($i-$start+64)%64)<$width then (1-($b|tonumber)|tostring) else $b end]|join(""))]|@tsv' \
    "$REF/data/mutations.json" > blocks.tsv
while read -r width start bits; do
    "$REF/scratch/phase" "$bits" block.aqi > result.json
    jq -ce --argjson width "$width" --argjson start "$start" --arg bits "$bits" \
        '{width:$width,start:$start,bits:$bits,predicted}' result.json >> blocks.ndjson
done < blocks.tsv
jq -se 'if length!=192 then error("missing correlated cases") else
 group_by(.width)|map( .[0].width as $w | (6.4/$w) as $p |
  ([.[]|select(.predicted==37)]|length) as $ok |
  ([.[]|select(.predicted<0)]|length) as $reject |
  (length-$ok-$reject) as $wrong |
  {width:$w,starts:length,correct:$ok,rejected:$reject,wrong_id:$wrong,
   exact_mixture:{marginal_flip_p:0.1,block_probability:$p,otherwise:"no error",
     correct:1-$p+($p*$ok/length),rejected:$p*$reject/length,wrong_id:$p*$wrong/length}}) end' \
    blocks.ndjson > "$OUT/blocks.json"

# Identical real source, different compiler versions, optimizations and backends.
# The signed native-packet detector and the circuit-order reader are separate.
printf '%s\n' "$AETHER_BIN" > compilers.txt
if [ -n "${FV_OTHER_BINS:-}" ]; then printf '%s\n' "$FV_OTHER_BINS" | tr ':' '\n' >> compilers.txt; fi
index=0
while IFS= read -r tools; do
    test -n "$tools" || continue
    version=$("$tools/aethc" --version)
    sha=$(shasum -a 256 "$tools/aethc" | awk '{print $1}')
    for backend in c llvm; do
        for opt in O0 O2; do
            for program in fit ordinary; do
                case "$program" in fit) src="$ROOT/examples/math/fit.aeth" ;; ordinary) src="$ROOT/examples/upgrade/benchmark.aeth" ;; esac
                index=$((index+1))
                bin=$PWD/plain-$index
                "$tools/aethc" build "$src" --backend "$backend" "-$opt" -o "$bin"
                "$bin" > "$bin.stdout"
                case "$program" in fit) cmp "$bin.stdout" "$OUT/fit.expected.json" ;; ordinary) test "$(cat "$bin.stdout")" = 652496 ;; esac
                rc=0
                "$FILEVEIL" --json software detect "$bin" > plain.json || rc=$?
                if [ "$rc" != 0 ] && [ "$rc" != 4 ]; then exit "$rc"; fi
                jq -ce --arg version "$version" --arg sha "$sha" --arg program "$program" --arg opt "$opt" \
                    --arg backend "$backend" --arg bin "$(shasum -a 256 "$bin" | awk '{print $1}')" '
                  select((.result=="partially_verified" or .result=="verified_within_scope") and
                         .advanced.software.network_used==false and .input_sha256==$bin) |
                  {program:$program,version:$version,compiler_sha256:$sha,backend:$backend,opt:$opt,sha256:$bin,
                   result,known:.advanced.software.binary.known_watermark,packet_count:(.advanced.software.binary.packets|length)}
                  |select(.known!=null)' plain.json >> negatives.ndjson
            done
        done
    done
done < compilers.txt
jq -se 'if length<8 then error("missing negative controls") else
   {n:length,distinct_sha256:(map(.sha256)|unique|length),compiler_versions:(map(.version)|unique),
    detected:([.[]|select(.known=="detected")]|length),rows:.} end' negatives.ndjson > "$OUT/negatives.json"
jq -e 'all(.rows[];.known=="not_detected" and .packet_count==0)' "$OUT/negatives.json" >/dev/null
