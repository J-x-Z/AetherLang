#!/bin/sh
# Independent analytic check on every step in fit.aeth. Compare the final
# parameters and loss across generators and optimization levels as well.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd -P)
bin=$(CDPATH= cd -- "$1" && pwd -P)
out=$2
mkdir "$out"
cd "$out"
: >results.jsonl
first=
for compiler in aethc aethc-native; do
    for backend in c llvm; do
        for opt in 0 1 2 3; do
            name=$compiler-$backend-O$opt
            "$bin/$compiler" build "$root/examples/math/fit.aeth" --sysroot "$root" \
                --backend "$backend" "-O$opt" -o "$name" >"$name.log" 2>&1
            PATH="$bin" "./$name" >"$name.json"
            jq -e '.steps==48 and ((.slope-2)|fabs)<1e-12 and ((.intercept+0.5)|fabs)<1e-12
                and .loss>=0 and .loss<1e-24' "$name.json" >/dev/null
            vector=$(jq -c '[.slope,.intercept,.loss]' "$name.json")
            if [ -z "$first" ]; then first=$vector; fi
            PATH="$bin" "$bin/jxz" equiv tensor "$first" "$vector" strict >"$name.eq.json"
            jq -ce --arg id "$name" --slurpfile eq "$name.eq.json" '
                select($eq[0].status=="numerical" and $eq[0].scope.checked==3) |
                {variant:$id,value:.,comparison:$eq[0]}' "$name.json" >>results.jsonl
        done
    done
done
jq -es 'select(length==16)|{variants:length,results:(map(.value)|unique),mode:"strict"}' results.jsonl >summary.json
cat summary.json
