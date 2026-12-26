#ifndef AETHER_DX_WORKFLOW_H
#define AETHER_DX_WORKFLOW_H
#include "asys_dx.h"
#include <stdint.h>

/* Three command lists with local-only submission boundaries. Source/target
 * views are disjoint. Parameters are snapshots, in cbuffer declaration order. */
enum { COUNT=65543, WORDS=COUNT+9, GROUPS=(COUNT+63)/64, VIEWS=5, BLOCKS=3, PIPES=3 };
enum { INPUT, BG, TEMP, RESULT, FINAL };
enum { GENERIC, SPECIALIZED, CLAMP };
static const ADXResource initial[VIEWS]={
    {WORDS,ADX_SRV,0},{WORDS,ADX_SRV,0},{WORDS,ADX_UAV,0},{WORDS,ADX_UAV,0},{WORDS,ADX_UAV,0}
};
static const uint32_t constants[BLOCKS][32]={
    {COUNT,7,0x12345678u,0xfffffff7u}, {COUNT,5,0x10203040u,0xe0f7ffffu}, {COUNT,0x2ffffffu}
};
static const ADXOp commands[]={
    {ADX_PSO,GENERIC,2,SPECIALIZED,1,7},
    {ADX_CBV,0,0,0,0,0},
    {ADX_READ,0,INPUT,0,0,0},
    {ADX_READ,1,BG,0,0,0},
    {ADX_READ,1,BG,0,0,0},
    {ADX_WRITE,0,TEMP,0,0,0},
    {ADX_DISPATCH,GROUPS,1,1,0,0},
    {ADX_FENCE,TEMP,0,0,0,0},
    {ADX_DISPATCH,GROUPS,1,1,0,0},
    {ADX_TRANSITION,TEMP,ADX_UAV,ADX_SRV,0,0},
    {ADX_EXECUTE,0,1,0,0,0},

    {ADX_PSO,GENERIC,2,SPECIALIZED,1,7}, /* gain changed, choose generic */
    {ADX_CBV,1,0,0,0,0},
    {ADX_READ,0,TEMP,0,0,0},
    {ADX_READ,1,BG,0,0,0},
    {ADX_WRITE,0,RESULT,0,0,0},
    {ADX_DISPATCH,GROUPS,1,1,0,0},
    {ADX_TRANSITION,RESULT,ADX_UAV,ADX_SRV,0,0},
    {ADX_EXECUTE,0,1,0,0,0},

    {ADX_PSO,CLAMP,1,ADX_NONE,0,0},
    {ADX_CBV,2,0,0,0,0},
    {ADX_READ,0,RESULT,0,0,0},
    {ADX_WRITE,0,FINAL,0,0,0},
    {ADX_DISPATCH,GROUPS,1,1,0,0},
    {ADX_EXECUTE,0,1,0,0,0}
};
enum { OPS=sizeof(commands)/sizeof(*commands), CAPACITY=OPS*2 };
static inline uint32_t mix_pixel(uint32_t src,uint32_t bg,const uint32_t *params,uint32_t i) {
    return ((((src*params[1]+params[2])^bg)&params[3])>>3)+i;
}
static inline uint32_t clamp_pixel(uint32_t x,uint32_t limit) {
    return x/7<limit?x/7:limit;
}
#endif
