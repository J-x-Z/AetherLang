#!/bin/sh
# Reuse the same two linked test programs for a separate second timing round.
set -eu
umask 077
cd "$OUT"
mkdir package
cd package
sha() { shasum -a 256 "$1" | awk '{print $1}'; }
bytes() { wc -c < "$1" | tr -d ' '; }
i=0
while [ "$i" -lt 52 ]; do
    if [ $((i%2)) = 0 ]; then order="base marked"; else order="marked base"; fi
    for name in $order; do "$REF/scratch/embedded-$name" > "$name.json"; done
    if [ "$i" -ge 4 ]; then
        jq -cse 'select(all(.[]; .duration_us>0 and (.z|length)==8))|
            {base:.[0].duration_us,marked:.[1].duration_us,
             delta_pct:(100*(.[1].duration_us/.[0].duration_us-1))}' base.json marked.json >> paired.ndjson
    fi
    i=$((i+1))
done
jq -se 'def median: sort|((.[23]+.[24])/2);
    if length!=48 then error("missing paired observations") else
     {n:length,base_us:(map(.base)|median),marked_us:(map(.marked)|median),
      paired_delta_pct:(map(.delta_pct)|median),scope:"same linked files, alternating order, 4 warm-ups, 128 simulations per launch, excludes launch and loading"} end' \
    paired.ndjson > "$OUT/paired.json"

# Separate signed metadata and the tar container from the actual file payload.
# Identical six file names and supporting runtime assets for all cases.
export COPYFILE_DISABLE=1
set -- application work.aqi phase metal.dylib pauli-metal.adk vqpu-metal.adk
cp "$REF/scratch/phase" .
for file in metal.dylib pauli-metal.adk vqpu-metal.adk; do cp "$AETHER_BIN/runtime/device/$file" .; done
previous=
for sample in unmarked copy-37 copy-38; do
    manifest=0; evidence=0; signed=null
    if [ "$sample" = unmarked ]; then
        cp "$REF/scratch/embedded-base" application
        cp "$REF/scratch/base.aqi" work.aqi
    else
        case "$sample" in copy-37) src="$REF/data/linked/example" ;; copy-38) src="$REF/data/linked/example38" ;; esac
        cp "$src/application.macho" application
        cp "$src/work.aqi" "$src/manifest.json" "$src/evidence.json" .
        chmod u+x application
        jq -e --arg copy "$sample" --arg prev "$previous" '
           .copy_id==$copy and (.previous_manifest_sha256//"")==$prev and (.files|length)==6' manifest.json >/dev/null
        previous=$(sha manifest.json)
        "$PYTHON" -B "$FV_TREE/tools/verify-evidence.py" evidence.json --asset manifest.json > "$sample.public.json"
        jq -e '.package_signature=="valid" and .chain=="valid" and .provided_assets_verified==1' "$sample.public.json" >/dev/null
        for file do
            jq -e --arg path "$file" --arg hash "$(sha "$file")" --argjson n "$(bytes "$file")" '
                .files[]|select(.path==$path)|.output_sha256==$hash and .source_sha256==$hash and .output_size==$n' manifest.json >/dev/null
        done
        manifest=$(bytes manifest.json); evidence=$(bytes evidence.json)
        tar -cf "$sample.signed.tar" "$@" manifest.json evidence.json
        test "$(tar -tf "$sample.signed.tar" | wc -l)" -eq 8
        signed=$(bytes "$sample.signed.tar")
    fi
    payload=0
    for file do payload=$((payload+$(bytes "$file"))); done
    tar -cf "$sample.tar" "$@"
    test "$(tar -tf "$sample.tar" | wc -l)" -eq 6
    jq -nc --arg sample "$sample" --argjson app "$(bytes application)" --argjson image "$(bytes work.aqi)" \
      --argjson payload "$payload" --argjson meta "$manifest" --argjson proof "$evidence" \
      --argjson plain "$(bytes "$sample.tar")" --argjson signed "$signed" '
      {case:$sample,embedded_app_bytes:$app,qisa_bytes:$image,six_file_bytes:$payload,manifest_bytes:$meta,
       evidence_bytes:$proof,all_file_bytes:($payload+$meta+$proof),six_file_tar_bytes:$plain,signed_tar_bytes:$signed}' >> sizes.ndjson
done
jq -se 'if length!=3 or (map(.six_file_bytes)|unique|length)!=1 then error("unexpected file-size delta") else . end' sizes.ndjson > "$OUT/packages.json"
