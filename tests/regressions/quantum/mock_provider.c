// Intentionally small test doubles. Never linked into the real SDK tests.
#include "provider.h"
#include <math.h>
#include <unistd.h>
uint32_t aether_cudaq_abi_version(void) { return CASE==1 ? 2 : 1; }
#if CASE == 2 || CASE == 3 || CASE == 9
int32_t aether_cudaq_query_v1(uint32_t bytes,AetherCudaqInfo *out,char *err,uint64_t len) {
    (void)err;(void)len;
    *out=(AetherCudaqInfo){.version=1,.bytes=CASE==2 ? bytes+1 : bytes,.target=AQ_QPP,
        .features=AQ_FP64_STATE,.gates=0x7fe,.max_qubits=24,.sdk="test",.name="mock"};
    return 0;
}
#endif
#if CASE != 3 && CASE != 4
int32_t aether_cudaq_state(uint32_t qubits,const AetherQuantumGate *g,uint64_t count,
                         AetherComplex64 *out,uint64_t capacity,char *err,uint64_t len,int32_t *gpu) {
    (void)qubits;(void)g;(void)count;(void)capacity;(void)err;(void)len;
    *gpu=CASE==9;
    if (CASE==5) return AQ_UNAVAILABLE; // never retry once state was entered
    if (CASE==6) sleep(5);
    out[1].re=CASE==7 ? NAN : 1.0;
    return 0;
}
#endif
