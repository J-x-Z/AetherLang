#!/bin/busybox sh
# PID 1 in a disposable RAM-only guest. No interface except loopback.
set -eu
if [ "$$" != 1 ] || [ ! -f /aether-test-ramdisk ] || [ ! -x /bin/busybox ]; then
    echo 'Run tests/engineering04/linux_guest.py on the host.' >&2
    exit 64
fi
trap 'echo AETHER-LINUX-EXIT "$?"; /bin/busybox reboot -f' EXIT
/bin/busybox --install -s /bin
export PATH=/bin HOME=/tmp TMPDIR=/tmp AETHC=/bin/aethc-native AETHER_PATH=/tree/stdlib
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
ip link set dev lo up
uname -mrs
aethc-native --version
jxz --version
cd /tree
echo AETHER-SELF
aethc-native build src_aether/core/aethc.aeth --sysroot /tree --backend c -O2 --emit-c -o /tmp/self.c
sha256sum /tmp/self.c
aethc-native build jxz/src/main.aeth --sysroot /tree --backend llvm -O0 --emit-llvm -o /tmp/package.ll
sha256sum /tmp/package.ll
aethc-native build jxz/src/main.aeth --sysroot /tree --target "$(uname -m)-unknown-linux-gnu" --backend llvm -O0 --emit-llvm -o /tmp/explicit.ll
sha256sum /tmp/explicit.ll
echo AETHER-WORKSPACE
(cd examples/verified && jxz workspace --all check --frozen)
cd /tmp
run_service() {
    backend=$1
    port=$2
    other=$3
    echo AETHER-RUN "$backend"
    for k in 1 3; do
        train-"$backend" fit 1 "$k" 11 2 model.train >training.jsonl
        train-"$backend" export model.train 1 "$k".anm
        echo AETHER-MODEL "$k" "$(base64 "$k".anm | tr -d '\n')"
        train-"$backend" score "$k".anm 0 0 7114 1
    done
    train-"$backend" score 3.anm 256 40000 7114 1 --joint
    log=server-"$backend".log
    server-"$backend" 1.anm 3.anm "$port" 2 16 65536 >"$log" &
    pid=$!
    i=0
    while [ ! -s "$log" ]; do
        kill -0 "$pid"
        i=$((i+1))
        test "$i" -le 100
        sleep 0.05
    done
    query() { client-"$other" "$port" "$1" 20000; }
    query '{"op":"infer","x":[[0,0.5],[0,-0.5]]}'
    query '{"op":"simulate","x":[[0,0.5],[0,-0.5]]}'
    query '{"op":"switch","version":2}'
    query '{"op":"infer","x":[[0,0.5],[0,-0.5]]}'
    query '{"op":"infer","x":[]}' && exit 4 || test "$?" = 2
    query '{"op":"infer","x":[[0,0.5]],"delay_ms":1000,"timeout_ms":5}' && exit 5 || test "$?" = 2
    query '{"op":"simulate","x":[[0,0.5]],"delay_ms":3000,"timeout_ms":5000}' >"pending-$backend" &
    job=$!
    i=0
    until grep -q '"status":"queued".*}$' "pending-$backend"; do
        kill -0 "$job"
        i=$((i+1))
        test "$i" -le 100
        sleep 0.01
    done
    cancel=$(sed -n '1s/{"status":"queued",\(.*\),"version":[12]}/{"op":"cancel",\1}/p' "pending-$backend")
    query "$cancel"
    wait "$job" && exit 6 || test "$?" = 2
    cat "pending-$backend"
    query "$cancel" && exit 7 || test "$?" = 2
    query '{"op":"stop"}'
    wait "$pid"
    cat "$log"
}
run_service c 18132 llvm
run_service llvm 18133 c
echo AETHER-LINUX-PASS
