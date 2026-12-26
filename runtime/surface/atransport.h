#ifndef AETHER_SURFACE_TRANSPORT_H
#define AETHER_SURFACE_TRANSPORT_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define ATR_ABI 1u
#define ATR_REF_BYTES 16u
#define ATR_MAX_ROUTES 32u
#define ATR_BIT(n) (UINT32_C(1) << ((n)-1u))

enum { ATR_OK=0, ATR_DEFERRED=1, ATR_WAIT=2, ATR_BUSY=3, ATR_AGAIN=4,
       ATR_INVALID=-1, ATR_STALE=-2, ATR_DENIED=-3, ATR_BOUNDS=-4, ATR_LIMIT=-5,
       ATR_MEMORY=-6, ATR_IO=-7, ATR_UNAVAILABLE=-8, ATR_FORMAT=-9, ATR_ALIAS=-10 };
enum { ATR_DIRECT=1, ATR_REFERENCE, ATR_SHARED, ATR_RING, ATR_UNIX, ATR_MACH,
       ATR_VIRTIO, ATR_VSOCK, ATR_TCP, ATR_QUIC, ATR_STREAM };
enum { ATR_BUFFER=1, ATR_TEXTURE, ATR_IOSURFACE, ATR_METAL_BUFFER, ATR_DMABUF,
       ATR_VK_MEMORY, ATR_FD, ATR_GUEST_REGION, ATR_VGPU, ATR_FENCE, ATR_TIMELINE, ATR_HANDLE };
enum { ATR_BORROW=1, ATR_IMPORT, ATR_MAP, ATR_METADATA, ATR_GPU_COPY,
       ATR_PARTIAL, ATR_CONVERT, ATR_STAGE, ATR_COMPRESS };
enum { ATR_READ=1, ATR_WRITE=2, ATR_EXPORT=4 };

typedef struct ATransport ATransport;
typedef struct { uint64_t id, generation; } ATransportRef;
/* The descriptor is authorized locally. Only the reference is serialized.
 * ready is an outstanding ordered fence value, zero for a ready allocation. */
typedef struct {
    ATransportRef ref;
    uint64_t bytes, ready;
    uint32_t kind, rights, owner, flags; /* flags reserved, zero */
} ATransportDesc;
typedef struct {
    ATransportRef ref;
    uint64_t serial;
    uint8_t *data;
    uint64_t bytes;
    uint32_t rights, owner;
} ATransportView;
typedef struct {
    uint64_t created, imported, exported, revoked, reclaimed, live, pinned, deferred;
    uint64_t maps, map_ns, mapped_bytes, peak_mapped, waits, wait_ns;
    uint64_t copies, copied_bytes, sent, received, wire_bytes, rejected;
} ATransportStats;

uint32_t atr_abi(void);
const char *atr_error(int32_t);
int32_t atr_ref_write(ATransportRef, uint8_t *wire, uint32_t capacity);
int32_t atr_ref_read(const uint8_t *wire, uint32_t size, ATransportRef *out);

/* One serialized owner per context. Capacity bounds distinct IDs, including
 * retired generation high-water marks. A context never opens a VM or device. */
int32_t atr_open(uint32_t slots, ATransport **out);
int32_t atr_close(ATransport *); /* ATR_BUSY leaves the context intact */
int32_t atr_stats(const ATransport *, ATransportStats *out);
int32_t atr_create(ATransport *, const ATransportDesc *); /* shared, initially zero */
/* Register an already acquired local mapping. After successful registration
 * its owner must keep it valid until release(user). Do not reenter here. */
typedef void (*ATransportRetire)(void *user);
int32_t atr_attach(ATransport *, const ATransportDesc *, void *local,
                   ATransportRetire release, void *user);
int32_t atr_lookup(ATransport *, ATransportRef, ATransportDesc *out);
int32_t atr_acquire(ATransport *, ATransportRef, uint32_t owner, uint32_t rights, ATransportView *out);
int32_t atr_release(ATransport *, const ATransportView *, uint32_t next_owner, uint64_t ready);
int32_t atr_signal(ATransport *, ATransportRef, uint64_t completed);
int32_t atr_revoke(ATransport *, ATransportRef);
int32_t atr_copy(ATransport *, const ATransportView *src, uint64_t from,
                 const ATransportView *dst, uint64_t to, uint64_t bytes);

/* POSIX. Borrow input descriptors. The caller closes a successful export.
 * Use an exclusive connected AF_UNIX channel for rights transfer. */
int32_t atr_import_fd(ATransport *, const ATransportDesc *, int fd);
int32_t atr_export_fd(ATransport *, ATransportRef, int *owned_fd);
int32_t atr_send_fd(ATransport *, int socket, ATransportRef);
int32_t atr_receive_fd(ATransport *, int socket, const ATransportDesc *expected);

#ifdef __APPLE__
/* Darwin. The host supplies a trusted IOSurfaceRef or an established private
 * Mach endpoint. Port names are process-local, never protocol integers. */
int32_t atr_import_surface(ATransport *, const ATransportDesc *, void *surface);
int32_t atr_send_surface(ATransport *, uint32_t send_right, ATransportRef, uint32_t timeout_ms);
int32_t atr_receive_surface(ATransport *, uint32_t receive_right,
                            const ATransportDesc *expected, uint32_t timeout_ms);
#endif

/* Features attest live host capabilities, not ordinary file metadata.
 * ATR_SAME_PROCESS allows a local borrow. ATR_SAME_OBJECT means both endpoints
 * already resolve the same reference. ATR_CAN_MAP/IMPORT require a verified
 * mechanism, and ATR_DEVICE requires matching, synchronized accelerator access. */
enum { ATR_SAME_PROCESS=1, ATR_SAME_OBJECT=2, ATR_CAN_MAP=4, ATR_CAN_IMPORT=8,
       ATR_DEVICE=16, ATR_CAN_DELTA=32, ATR_CAN_CONVERT=64, ATR_CAN_COMPRESS=128 };
enum { ATR_R_FIXED=1, ATR_R_LOCAL=2, ATR_R_PEER=4, ATR_R_KIND=8,
       ATR_R_FEATURE=16, ATR_R_SIZE=32, ATR_R_COST=64, ATR_R_UNBOUND=128, ATR_R_SLOWER=256 };
enum { ATR_SERIALIZE=0, ATR_COPY, ATR_SYNC, ATR_COMPRESSION, ATR_WAKEUP,
       ATR_QUEUE, ATR_GPU, ATR_NETWORK, ATR_ENERGY, ATR_COSTS };
typedef struct { uint32_t paths, modes, kinds, features; } ATransportOffer;
typedef struct {
    uint64_t bytes, changed, encoded;
    uint32_t kind, uses, fixed_path, fixed_mode, energy_weight, reserved;
} ATransportRequest;
typedef struct {
    uint32_t path, mode, kinds, required;
    uint64_t limit, setup_ns;
    /* serialize/copy/compress/GPU/network in ns per KiB, sync/wake/queue
     * in ns per operation, energy in nJ per KiB. Weight is ns per microjoule. */
    uint32_t cost[ATR_COSTS], reserved;
} ATransportRoute;
typedef struct {
    uint64_t total_ns, amortized_ns, energy_nj, payload_bytes, cost_ns[ATR_COSTS], epoch;
    uint32_t path, mode, index, count, rejected[ATR_MAX_ROUTES];
} ATransportPlan;

/* Static compilation is pure and does not open a channel. No candidate
 * returns ATR_UNAVAILABLE plus rejection masks. Zero fixed fields allow
 * runtime selection. An attached callback consumes bytes synchronously. */
int32_t atr_compile(const ATransportOffer *local, const ATransportOffer *peer,
                    const ATransportRequest *, const ATransportRoute *, uint32_t count,
                    ATransportPlan *out);
typedef int32_t (*ATransportSend)(void *user, uint32_t mode, const uint8_t *data, uint32_t bytes);
typedef struct {
    uint32_t path, modes, kinds, features;
    void *user;
    ATransportSend send;
} ATransportChannel;
int32_t atr_bind(ATransport *, const ATransportChannel *); /* replaces this path */
int32_t atr_unbind(ATransport *, uint32_t path);
int32_t atr_select(ATransport *, const ATransportOffer *local, const ATransportOffer *peer,
                   const ATransportRequest *, const ATransportRoute *, uint32_t count,
                   ATransportPlan *out);
int32_t atr_send(ATransport *, const ATransportPlan *, const uint8_t *message, uint32_t size);

#ifdef __cplusplus
}
#endif
#endif
