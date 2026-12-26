# AetherLang Systems SDK · ABI 1

Set `S` to the unpacked SDK root or run `S=$(aether04 --systems-sdk)` with the local development kit. Keep the SDK read-only. The native package includes generators. Target-only packages contain headers, archives, generated examples and bindings for one target. Use the generators from a matching host kit when cross-compiling.

## First run

The following commands use a POSIX host kit and a new writable directory `W`. Compare the SHA-256 of `sdk.json` with the receipt from the supplier. The Python verifier is optional. The host tools and libraries have no Python runtime dependency.

```sh
S=${S:-$(aether04 --systems-sdk)}
test -r "$S/sdk.json" || exit 1
W=$(mktemp -d)
python3 -B "$S/verify.py" --native
"$S/bin/aether-vdevice" check "$S/examples/devices/input.json"
"$S/bin/aether-protocol" check "$S/examples/protocol/guest.ap"
"$S/bin/aether-blocks" inspect "$S/examples/blocks/words.asx"
"$S/bin/aether-dx" check "$S/examples/dx/mix.hlsl"
cc -std=c11 -O2 -I"$S/include" "$S/examples/queue.c" \
   "$S/lib/libaether_queue.a" -pthread -lm -o "$W/queue"
"$W/queue"
cc -std=c11 -O2 -I"$S/include" "$S/examples/doorbell.c" -L"$S/lib" \
   -laether_endpoint -laether_devices -laether_device -laether_region \
   -laether_commands -laether_pool -lm -o "$W/doorbell"
"$W/doorbell"
```

The first client completes one split and one packed request. The second checks a guest doorbell, transfers a scoped mapping, validates 120 bytes of commands, releases the mapping and returns fence 12345. Its plan mode dispatches zero GPU work. The hardware versions take a Graphics SDK and a host-selected device.

## Linking by component

| Archive suffix | Use | Companion |
| --- | --- | --- |
| `ir` | field layout, effects, legal transformations | `asys_ir.h` |
| `region` | leased shared regions and domain changes | `pool` |
| `pool` | suballocation, fence retirement and frame pacing | `include/gfx_pool.h` |
| `queue` | split and packed descriptors, batches, waits and input writes | `docs/SYS_QUEUE.md` |
| `device`, `devices` | MMIO, PCI reads, interrupts, snapshots and six built-in models | `include/devices/*/DEVICE.md` |
| `protocol`, `protocol_io` | typed frames, ownership and POSIX transport | `docs/SYS_PROTOCOL.md` |
| `endpoint` | mapped guest commands and completion | `devices`, `device`, `region`, `commands`, `pool` |
| `dx` | bounded graphics commands and shader conversion | `docs/SYS_DX.md` |
| `blocks` | explicitly supported numeric blocks, cache and AOT | `docs/SYS_BLOCKS.md` |
| `profile` | recording, analysis and seven policy goals | `docs/SYS_PROFILE.md` |
| `vector` | checked scalar and SIMD transforms | `docs/SYS_VECTOR.md` |

Use `lib/libaether_SUFFIX.a` or the imported targets from `cmake/AetherSystems.cmake`. When sharing a Graphics SDK, use its command and pool symbols in place of the two standalone archives. See `examples/hosts` for C, C++, Rust and Swift. `aether-profile analyze FILE.avp` accepts traces recorded by the host. `aether-dx` returns 3 when the caller should retain the original shader path.

The host owns guest execution, mappings, interrupt delivery, kernel handles and the GPU. Each queue has one consuming owner. Process any successful prefix and its interrupt flag even when a later descriptor stops a batch. Keep the borrow alive until the consumer completes. On Windows the socket adapter returns `AP_UNSUPPORTED`. Use the serializer with your own transport. Native host tools are separate from target code. No kernel driver is installed.

## Building from the source checkout

```sh
python3 -B scripts/build_systems.py --compiler "$AETHC" --out "$W/systems"
python3 -B tests/systems/check.py --compiler "$AETHC" --sdk "$W/systems" --work-dir "$W/check"
```

Use a new output directory for each build. `--backend c` selects the C backend. A cross build also takes `--target`, Zig and a cross-capable Clang. See `docs/SYS_WINDOWS_ARM.md` and `docs/SYS_LINUX.md`. A POSIX host suite needs Clang, Rust with Cargo, CMake, Python 3.11+ and Swift for the Swift clients. Choose `--hardware both --graphics-sdk PATH` on a configured Mac to check actual Metal and Vulkan work. Vulkan additionally needs its headers and glslc. Keep separate results for native devices, translated APIs, guest execution and linking.

The standalone kit includes just the standard modules imported by generated code and examples. Pass `--sysroot "$S"` with a matching compiler for these clients. Use the full development kit for general programs, checkout tests and compiler changes.
