#!/system/bin/sh
# Native Android runner. The host generates the matrix and verifies the complete log.
set -eu
cd "$(dirname "$0")"
backend=${1:-llvm}
group=${2:-acceptance}
case "$backend" in llvm|c) ;; *) exit 2;; esac
case "$group" in core|dense|tasks|pressure|acceptance|stress|features) ;; *) exit 2;; esac
sha256sum -c SHA256SUMS >/dev/null
echo "@start $backend $group $(sha256sum SHA256SUMS | cut -d' ' -f1)"
app=./scale-$backend
"$app" limits
set -- "$app" "$PWD/vulkan.so" "$PWD/vqpu-vulkan.adk" vulkan
max_buffer=0
heap=0
available=0

# Android mksh may use 32-bit arithmetic. Keep byte counts in awk, which
# represents all integers in this matrix exactly. No swap or zram credit.
memory() {
    awk -v total_need="$1" -v queue="$2" -v largest="$3" \
        -v buf="$max_buffer" -v heap="$heap" -v avail="$available" '
    /^MemTotal:/ { total=$2*1024 }
    /^MemAvailable:/ { free=$2*1024 }
    END {
        if (total<=0 || free<=0 || free>total) exit 3
        reserve=int(total/10)
        if (reserve<268435456) reserve=268435456
        if (reserve>2147483648) reserve=2147483648
        budget=int((free-reserve)*2/3)
        if (budget<0) budget=0
        if (budget>int(total/4)) budget=int(total/4)
        if (budget>1073741824) budget=1073741824
        ok=(total_need<=budget && (buf==0 || largest<=buf) &&
            (heap==0 || queue<=int(heap/2)) && (avail==0 || queue<=int(avail/2)))
        printf "%.0f %.0f %.0f %d\n",total,free,budget,ok
    }' /proc/meminfo
}

if [ "$group" != core ]; then
    pre=$(memory 335544320 0 0)
    case "$pre" in *" 1") ;; *) echo "@blocked init $pre"; exit 3;; esac
    caps=$(timeout 30 "$@" 1 8388608 caps)
    line=$(printf '%s\n' "$caps" | grep '^device backend=3 ')
    echo "$line"
    max_buffer=$(echo "$line" | sed -n 's/.* max_buffer=\([0-9]*\) .*/\1/p')
    heap=$(echo "$line" | sed -n 's/.* heap=\([0-9]*\) .*/\1/p')
    available=$(echo "$line" | sed -n 's/.* available=\([0-9]*\) .*/\1/p')
    [ -n "$max_buffer" ] && [ -n "$heap" ] && [ -n "$available" ] || exit 3
    if [ "$group" = dense ] || [ "$group" = acceptance ] || [ "$group" = stress ]; then
        for probe in pair last_lane; do
            timeout 30 "./dispatch-$backend" "$PWD/vulkan.so" "$PWD/$probe-vulkan.adk" vulkan pair
            timeout 30 "./dispatch-$backend" "$PWD/vulkan.so" "$PWD/$probe-vulkan.adk" vulkan bounds
        done
    fi
fi

if [ "$group" = features ]; then
    # Run the installed command paths and the mixed precision watchdog
    # sequentially. The largest test keeps two 256 MiB CPU pools, a 64
    # MiB device queue and a 256 MiB driver / process reserve.
    feature() {
        label=$1
        shift
        space=$(memory 872415232 67108864 33554432)
        echo "@feature $label $space"
        case "$space" in *" 1") ;; *) exit 3;; esac
        timeout 180 "$@" </dev/null
        echo
    }
    vk="$PWD/vulkan.so"
    grid="$PWD/vqpu-vulkan.adk"
    shots="./vqsample-$backend"
    feature energy "./vqobserve-$backend" vulkan two_spin.aqi two_spin.json
    feature wide "./observe-$backend" "$vk" "$grid" vulkan "$PWD/runtime/device/pauli-vulkan.adk" wide
    feature bell "$shots" --json vulkan bell_service.aqi 4096 731 6 7 1
    feature branch "$shots" --json vulkan-branch conditional.aqi 33 4294967280 2147483655
    feature four_ref "$shots" --json blocks four_banks.aqi 1021 4294967280 255
    feature four "$shots" --json vulkan-shared four_banks.aqi 1021 4294967280 255
    feature joint "$shots" --json vulkan-shared joint-22.aqi 1048576 731 2147483649
    feature noisy "$shots" --json vulkan-parity noisy_clifford.aqi 257 4294967295 7 0.25
    feature transfer "./transfer-$backend" "$vk" "$grid" vulkan 22
    feature watch "./watch-$backend" "$vk" "$grid" vulkan 32 0
    echo "@end 0"
    exit 0
fi

run_case() {
    case "$kind" in
        joint) set -- "./joint22-$backend";;
        compact) set -- "./scale_compact-$backend";;
        cpu) set -- "$app" cpu "$q";;
        cpu-depth) set -- "$app" cpu "$q" "$depth";;
        tasks) set -- "$@" "$q" "$queue" tasks "$count" "feedback-$q.aqi";;
        full|swap|deep|analytic) set -- "$@" "$q" "$queue" "$kind";;
        *) exit 4;;
    esac
    timeout 120 "$@" </dev/null
}

blocked=0
while read -r part kind q count depth combined queue largest; do
    case "$group" in
        stress) ;;
        acceptance) if [ "$part" = pressure ]; then continue; fi;;
        *) if [ "$part" != "$group" ]; then continue; fi;;
    esac
    mem=$(memory "$combined" "$queue" "$largest")
    echo "@case $kind $q $count $mem"
    case "$mem" in
        *" 1") ;;
        *) if [ "$kind" != analytic ]; then blocked=1; fi; continue;;
    esac
    start=$(date +%s%N)
    rc=0
    run_case "$@" || rc=$?
    echo "@result $rc $start $(date +%s%N)"
    if [ "$rc" != 0 ]; then exit "$rc"; fi
done < matrix.txt
echo "@end $blocked"
exit "$blocked"
