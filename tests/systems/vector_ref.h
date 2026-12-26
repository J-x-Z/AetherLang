/* Independent, optimizing C reference on little-endian hosts. No dispatch
   or bounds checks beyond the operation switch, timed separately. */
#include "asys_vector.h"
#include <assert.h>
#include <string.h>

static const uint32_t input_unit[]  = {0, 4,16,4,32,4,4,32};
static const uint32_t output_unit[] = {0, 4, 8,8,16,4,4,16};

static ASVJob job_for(uint32_t kind, uint64_t count) {
    ASVJob j = {count, 11,13, kind,ASV_AUTO,0,0,0,0};
    if (kind == ASV_AFFINE32) { j.arg0=0x80000003u; j.arg1=0xfffffff1u; }
    if (kind == ASV_XY16) { j.arg0=(uint32_t)-32768; j.arg1=32767; }
    return j;
}

static void fill_input(uint8_t *s, size_t bytes) {
    uint32_t x=0x6c078965;
    for (size_t i=0; i<bytes; i++) {
        x=x*1664525u+1013904223u;
        s[i]=(uint8_t)(x>>24);
    }
    const uint8_t edges[] = {0,128,255,127,255,255,0,0,0,0,0,128,255,255,255,255};
    memcpy(s, edges, bytes<sizeof edges ? bytes : sizeof edges);
}

static void reference(const uint8_t *s, uint8_t *d, const ASVJob *j) {
    size_t n=(size_t)j->count;
    switch (j->kind) {
    case ASV_BE32:
        for (size_t i=0;i<n;i++) {
            uint32_t x;
            memcpy(&x,s+i*4,4);
            x=__builtin_bswap32(x);
            memcpy(d+i*4,&x,4);
        }
        break;
    case ASV_DESCRIPTOR:
        for (size_t i=0;i<n;i++) memcpy(d+i*8,s+i*16+8,8);
        break;
    case ASV_XY16:
        for (size_t i=0;i<n;i++) {
            int16_t in[2]; int32_t out[2];
            memcpy(in,s+i*4,4);
            out[0]=in[0]+(int32_t)j->arg0; out[1]=in[1]+(int32_t)j->arg1;
            memcpy(d+i*8,out,8);
        }
        break;
    case ASV_METADATA:
        for (size_t i=0;i<n;i++) memcpy(d+i*16,s+i*32+16,16);
        break;
    case ASV_AFFINE32:
        for (size_t i=0;i<n;i++) {
            uint32_t x;
            memcpy(&x,s+i*4,4);
            x=x*j->arg0+j->arg1;
            memcpy(d+i*4,&x,4);
        }
        break;
    case ASV_RGBA8:
        for (size_t i=0;i<n;i++) {
            const uint8_t *p=s+i*4;
            uint8_t *q=d+i*4;
            q[0]=p[2]; q[1]=p[1]; q[2]=p[0]; q[3]=p[3];
        }
        break;
    case ASV_HEADER:
        for (size_t i=0;i<n;i++) memcpy(d+i*16,s+i*32,16);
        break;
    default:
        assert(0);
    }
}
