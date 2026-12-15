// C wire records shared by the optional plugin and one-shot broker.
// All scalars are little-endian. Neither API exposes a vendor handle.
#ifndef AETHER_CUDAQ_PROVIDER_H
#define AETHER_CUDAQ_PROVIDER_H
#include <stdint.h>
#include <stddef.h>

typedef struct { int32_t kind; uint32_t target, control; double angle; } AetherQuantumGate;
typedef struct { double re, im; } AetherComplex64;

enum { AQ_QPP=1, AQ_CUSTATEVEC=2, AQ_STIM=3, AQ_CUSTABILIZER=4 };
enum {
    AQ_FP64_STATE=1, AQ_QUAKE=2, AQ_TEMPLATE=4, AQ_SHOTS=8, AQ_FLIP_X=16,
    AQ_GPU_TARGET=32, AQ_LEGACY=64
};
enum {
    AQ_QUERY=0, AQ_STATE=1, AQ_CLIFFORD=2,
    AQ_MISSING=40, AQ_ABI=41, AQ_UNAVAILABLE=42, AQ_PROTOCOL=43,
    AQ_INVALID_RESULT=44, AQ_TRANSPORT=45, AQ_TIMEOUT=46, AQ_MISMATCH=47
};
enum { AQ_MAX_SHOTS=1048576, AQ_MAX_GATES=65536, AQ_MAGIC=0x31505141 };

typedef struct {
    uint32_t version, bytes, target, features, gates, max_qubits, max_shots, reserved;
    char sdk[32], name[32];
} AetherCudaqInfo;

// New entry points are optional. Legacy plugins only have version and state.
typedef uint32_t (*AqVersion)(void);
typedef int32_t (*AqQuery)(uint32_t, AetherCudaqInfo *, char *, uint64_t);
typedef int32_t (*AqState)(uint32_t, const AetherQuantumGate *, uint64_t, AetherComplex64 *,
                           uint64_t, char *, uint64_t, int32_t *);
typedef int32_t (*AqClifford)(uint32_t, const AetherQuantumGate *, uint64_t, uint32_t, double,
                              uint64_t *, uint64_t, char *, uint64_t);

typedef struct {
    uint32_t magic, version, bytes, op, qubits, shots, target, reserved;
    uint64_t count;
    double flip_x;
    uint64_t capacity, request;
} AqRequest;
typedef struct {
    uint32_t magic, version, bytes;
    int32_t status;
    uint32_t executed, placement;
    uint64_t entries, request;
    AetherCudaqInfo info;
    char diagnostic[256];
} AqReply;
#endif
