// A fixed selector sequence and a native C reference, same calling convention.
// Time per batch. Include identical output consumption in every trial.
#ifndef __APPLE__
#define _POSIX_C_SOURCE 200809L
#endif
#include "device.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
enum { N=262144, ROUNDS=31 };
static uint64_t clockns(void) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_MONOTONIC,&t));
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static uint32_t regs[64];
static int32_t direct(AVDevice *d,uint64_t addr,uint32_t width,uint32_t write,uint8_t *bytes){
    if(!d || !bytes || write>1)return AS_INVALID;
    if(addr<avd_bank_base || addr-avd_bank_base>=256 || (addr&3) || width!=4)return AS_RANGE;
    uint32_t i=(uint32_t)(addr-avd_bank_base)/4;
    if(write)memcpy(regs+i,bytes,4);else memcpy(bytes,regs+i,4);
    return 0;
}
static uint64_t round_ns(AVDevice *d,AVDispatch io) {
    uint32_t acc=0;
    uint64_t start=clockns();
    for(uint32_t j=0;j<N;j++){
        uint64_t addr=avd_bank_base+4*((j*29)&63);
        uint32_t v=(j*7919u)^0x4a66b;
        assert(!io(d,addr,4,1,(uint8_t *)&v));
        v=0;
        assert(!io(d,addr,4,0,(uint8_t *)&v));
        acc+=v;
    }
    uint64_t elapsed=clockns()-start;
    uint32_t expected=0;
    for(uint32_t j=0;j<N;j++)expected+=(j*7919u)^0x4a66b;
    assert(acc==expected && elapsed);
    return elapsed;
}
#ifdef AETHER_MMIO_CHECKED
#include <stdlib.h>
AVDevice *mmio_checked_new(AVDevice *);
int32_t mmio_checked(AVDevice *,uint64_t,uint32_t,uint32_t,uint8_t *);
#endif
#ifdef AETHER_MMIO_PEERS
#include "cbank/device.h"
int32_t mmio_rust(AVDevice *,uint64_t,uint32_t,uint32_t,uint8_t *);
#endif
int main(void) {
    AVDevice *d=0;
#ifdef AETHER_MMIO_CHECKED
    assert(!avd_bank_new(&d));
    AVDevice *checked=mmio_checked_new(d);
#else
    assert(!avd_bank_new(&d) && !asdev_start(d,0));
#endif
    uint8_t b[4]={0};
    assert(avd_bank_mmio(d,avd_bank_base+255,4,0,b)==AS_RANGE);
    assert(avd_bank_mmio(d,avd_bank_base+256,4,0,b)==AS_RANGE);
    assert(avd_bank_mmio(d,avd_bank_base-1,4,0,b)==AS_RANGE);
    assert(avd_bank_mmio(d,UINT64_MAX,4,0,b)==AS_RANGE);
#ifdef AETHER_MMIO_CHECKED
    const struct { AVDispatch io; const char *label; AVDevice *device; } modes[]={
        {asdev_mmio,"lookup",d},{avd_bank_mmio,"static",d},{direct,"c_bank",d},
        {mmio_checked,"c_checked",checked},
#ifdef AETHER_MMIO_PEERS
        {avd_cbank_mmio,"aether_c",d},{mmio_rust,"rust_checked",checked},
#endif
#ifdef AETHER_DIRECT_IR
        {avd_bank_mmio_ir,"direct_ir",d},
#endif
#ifdef AETHER_DIRECT_ARM64
        {avd_bank_mmio_arm64,"direct_arm64",d},
#endif
    };
    enum { MODES=sizeof modes/sizeof modes[0] };
    for(int r=0;r<=ROUNDS;r++)for(int i=0;i<MODES;i++) {
        int k=(i+r)%MODES;
        uint64_t dt=round_ns(modes[k].device,modes[k].io);
        if(r) printf("%d,%s,%d,%" PRIu64 "\n",r-1,modes[k].label,2*N,dt);
    }
    free(checked);
#else
    const AVDispatch dispatch[]={asdev_mmio,avd_bank_mmio,direct};
    const char *labels[]={"lookup","static","c_bank"};
    for(int r=0;r<=ROUNDS;r++)for(int i=0;i<3;i++) {
        int k=(i+r)%3;
        uint64_t dt=round_ns(d,dispatch[k]);
        if(r) printf("%d,%s,%d,%" PRIu64 "\n",r-1,labels[k],2*N,dt);
    }
#endif
    assert(!asdev_close(d));
}
