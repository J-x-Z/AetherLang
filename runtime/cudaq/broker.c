// One trusted, explicitly named local plugin per process. Exit after the
// response rather than unloading a live SDK or mixing two NVQIR runtimes.
#define _POSIX_C_SOURCE 200809L
#include "provider.h"
#include <dlfcn.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

_Static_assert(sizeof(AqRequest)==64 && sizeof(AqReply)==392, "protocol layout");
_Static_assert(sizeof(AetherQuantumGate)==24 && offsetof(AetherQuantumGate, angle)==16, "gate layout");
_Static_assert(sizeof(AetherComplex64)==16 && sizeof(AetherCudaqInfo)==96, "provider layout");

static int fail(AqReply *r, int code, const char *message) {
    snprintf(r->diagnostic, sizeof(r->diagnostic), "%s", message ? message : "cannot load plugin");
    return code;
}
static int validate(AqRequest *q, AqReply *r) {
    const uint32_t one = 1;
    if (*(const unsigned char *)&one != 1 || q->magic != AQ_MAGIC || q->version != 1 ||
        q->bytes != sizeof(*q) || !q->request || q->reserved || q->target > AQ_CUSTABILIZER ||
        q->count > AQ_MAX_GATES || q->op > AQ_CLIFFORD || !isfinite(q->flip_x))
        return fail(r, AQ_PROTOCOL, "invalid provider message");
    if (q->op == AQ_QUERY) {
        if (q->qubits || q->shots || q->count || q->capacity || q->flip_x != 0)
            return fail(r, AQ_PROTOCOL, "unexpected probe payload");
        return 0;
    }
    if (!q->qubits || q->qubits > 24 || q->capacity != (UINT64_C(1) << q->qubits))
        return fail(r, 1, "invalid result capacity");
    if (q->op == AQ_STATE && (q->shots || q->flip_x != 0))
        return fail(r, 1, "state request cannot sample");
    if (q->op == AQ_CLIFFORD && (q->qubits > 20 || q->shots < 2 || q->shots > AQ_MAX_SHOTS ||
            q->flip_x < 0 || q->flip_x > 1 || (q->target != AQ_STIM && q->target != AQ_CUSTABILIZER)))
        return fail(r, 1, "invalid Clifford request or target");
    return 0;
}
static int load_info(void *plugin, AqReply *r, AqState state, AqClifford sample) {
    AqVersion version = (AqVersion)dlsym(plugin, "aether_cudaq_abi_version");
    if (!version || version() != 1)
        return fail(r, AQ_ABI, "missing or incompatible v1 ABI");
    AqQuery query = (AqQuery)dlsym(plugin, "aether_cudaq_query_v1");
    AetherCudaqInfo *i = &r->info;
    if (!query) {
        if (!state) return fail(r, AQ_ABI, "legacy plugin must export state");
        i->version = 1; i->bytes = sizeof(*i); i->gates = 0x7fe;
        i->max_qubits = 24; i->features = AQ_LEGACY | AQ_FP64_STATE;
        if (dlsym(plugin, "aether_cudaq_quake_free")) {
            if (dlsym(plugin, "aether_cudaq_quake")) i->features |= AQ_QUAKE;
            if (dlsym(plugin, "aether_cudaq_template_quake")) i->features |= AQ_TEMPLATE;
        }
        strcpy(i->sdk, "unknown"); strcpy(i->name, "v1-unknown");
        return 0;
    }
    int rc = query(sizeof(*i), i, r->diagnostic, sizeof(r->diagnostic));
    if (rc) return rc;
    if (i->version!=1 || i->bytes!=sizeof(*i) || i->reserved || i->target<1 ||
        i->target>AQ_CUSTABILIZER || !i->max_qubits || i->max_qubits>24 ||
        !memchr(i->sdk, 0, sizeof(i->sdk)) || !memchr(i->name, 0, sizeof(i->name)) ||
        (i->features & AQ_LEGACY) || (i->gates & ~0x7feu) ||
        ((i->features & AQ_FP64_STATE) && (!state || i->target>AQ_CUSTATEVEC)) ||
        ((i->features & AQ_SHOTS) && (!sample || i->target<AQ_STIM || i->max_qubits>20 ||
                                     i->max_shots<2 || i->max_shots>AQ_MAX_SHOTS)) ||
        ((i->features & AQ_FLIP_X) && !(i->features & AQ_SHOTS)) ||
        ((i->features & AQ_QUAKE) && !dlsym(plugin, "aether_cudaq_quake")) ||
        ((i->features & AQ_TEMPLATE) && !dlsym(plugin, "aether_cudaq_template_quake")) ||
        ((i->features & (AQ_TEMPLATE|AQ_QUAKE)) && !dlsym(plugin, "aether_cudaq_quake_free")) ||
        (!!(i->features & AQ_GPU_TARGET) != (i->target==AQ_CUSTATEVEC || i->target==AQ_CUSTABILIZER)))
        return fail(r, AQ_ABI, "capability table and plugin exports disagree");
    return 0;
}
static int dispatch(const char *path, const AqRequest *q, const AetherQuantumGate *gates,
                    AqReply *r, void **payload) {
    if (!path || path[0]!='/') return fail(r, AQ_PROTOCOL, "absolute plugin path required");
    void *plugin = dlopen(path, RTLD_NOW | RTLD_GLOBAL);
    if (!plugin) return fail(r, AQ_MISSING, dlerror());
    AqState state = (AqState)dlsym(plugin, "aether_cudaq_state");
    AqClifford sample = (AqClifford)dlsym(plugin, "aether_cudaq_clifford_v1");
    int rc = load_info(plugin, r, state, sample);
    if (rc) return rc;
    const AetherCudaqInfo *i = &r->info;
    if (q->target && q->target!=i->target)
        return fail(r, AQ_UNAVAILABLE, "requested target absent or unverified");
    if (q->op==AQ_QUERY) return 0;
    if (q->qubits>i->max_qubits || q->shots>i->max_shots ||
        (q->flip_x && !(i->features & AQ_FLIP_X)) ||
        !(i->features & (q->op==AQ_STATE ? AQ_FP64_STATE : AQ_SHOTS)))
        return fail(r, AQ_UNAVAILABLE, "operation outside plugin capabilities");
    for (uint64_t n=0; n<q->count; n++)
        if (!(i->gates & (1u<<gates[n].kind)))
            return fail(r, AQ_UNAVAILABLE, "unsupported gate for this provider");
    if (q->op==AQ_STATE) {
        AetherComplex64 *values = *payload = calloc(q->capacity, sizeof(*values));
        if (!values) return fail(r, 2, "state allocation failed");
        int32_t gpu = -1;
        r->executed = 1;
        rc = state(q->qubits, gates, q->count, values, q->capacity, r->diagnostic,
                   sizeof(r->diagnostic), &gpu);
        if (rc) return rc;
        if ((gpu!=0 && gpu!=1) || (i->target && gpu!=!!(i->features&AQ_GPU_TARGET)))
            return fail(r, AQ_MISMATCH, "state placement mismatch");
        r->placement = gpu ? 2 : 1;
        double norm=0;
        for (uint64_t n=0; n<q->capacity; n++)
            norm += values[n].re*values[n].re + values[n].im*values[n].im;
        if (!isfinite(norm) || fabs(norm-1.0)>1e-9)
            return fail(r, AQ_INVALID_RESULT, "state is not normalized");
    } else {
        uint64_t *bins = *payload = calloc(q->capacity, sizeof(*bins));
        if (!bins) return fail(r, 2, "histogram allocation failed");
        r->executed = 1;
        rc = sample(q->qubits, gates, q->count, q->shots, q->flip_x, bins,
                    q->capacity, r->diagnostic, sizeof(r->diagnostic));
        if (rc) return rc;
        uint64_t remaining=q->shots;
        for (uint64_t n=0; n<q->capacity; n++) {
            if (bins[n]>remaining) return fail(r,AQ_INVALID_RESULT,"histogram overcount");
            remaining-=bins[n];
        }
        if (remaining) return fail(r,AQ_INVALID_RESULT,"histogram undercount");
        // Shots are classical data. No state placement can be inferred.
    }
    r->entries=q->capacity;
    return 0;
}
int main(int argc, char **argv) {
    if (argc!=2) return 2;
    // Keep any vendor logging out of the reply, including static initializers.
    int fd=dup(STDOUT_FILENO);
    if (fd<0 || dup2(STDERR_FILENO,STDOUT_FILENO)<0) return 3;
    FILE *sink=fdopen(fd,"wb");
    if (!sink) return 3;
    AqRequest q={0};
    AqReply r={.magic=AQ_MAGIC,.version=1,.bytes=sizeof(r)};
    void *payload=NULL;
    AetherQuantumGate *gates=NULL;
    if (fread(&q,sizeof(q),1,stdin)!=1) r.status=fail(&r,AQ_PROTOCOL,"truncated request");
    else r.status=validate(&q,&r);
    r.request=q.request;
    if (!r.status && q.count) {
        gates=calloc(q.count,sizeof(*gates));
        if (!gates) r.status=fail(&r,2,"gate allocation failed");
        else if (fread(gates,sizeof(*gates),q.count,stdin)!=q.count)
            r.status=fail(&r,AQ_PROTOCOL,"truncated gates");
    }
    if (!r.status && (fgetc(stdin)!=EOF || ferror(stdin)))
        r.status=fail(&r,AQ_PROTOCOL,"unexpected request length");
    for (uint64_t n=0; !r.status && n<q.count; n++) {
        const AetherQuantumGate *g=&gates[n];
        uint32_t padding;
        memcpy(&padding,(const unsigned char *)g+12,4);
        if (padding || g->kind<1 || g->kind>10 || g->target>=q.qubits || !isfinite(g->angle) ||
            (g->kind>=8 && (g->control>=q.qubits || g->control==g->target)))
            r.status=fail(&r,1,"invalid gate record");
    }
    if (!r.status) r.status=dispatch(argv[1],&q,gates,&r,&payload);
    r.diagnostic[sizeof(r.diagnostic)-1]=0;
    r.info.name[31]=0; r.info.sdk[31]=0;
    size_t stride=q.op==AQ_STATE ? sizeof(AetherComplex64) : sizeof(uint64_t);
    int ok=fwrite(&r,sizeof(r),1,sink)==1;
    if (ok && !r.status && r.entries) ok=fwrite(payload,stride,r.entries,sink)==r.entries;
    free(gates);free(payload);
    return fclose(sink)==0 && ok ? 0 : 4;
}
