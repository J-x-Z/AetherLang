// A scalar interpreter for the serialized test DAGs. Never derive the
// reference from generated instructions. Build with -ffp-contract=off.
#define _GNU_SOURCE
#define _DARWIN_C_SOURCE
#include <assert.h>
#include <cpuid.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#ifdef NDEBUG
#error assertions required
#endif

typedef void (*Sysv)(const void *,const void *,void *,uint64_t);
typedef void (__attribute__((ms_abi)) *Win)(const void *,const void *,void *,uint64_t);
typedef struct {uint32_t op,a,b,value;} Node;
typedef struct {
    const char *name;
    uint32_t ty,count,root;
    Node node[128];
    Sysv sse,avx;
    Win win_sse,win_avx;
} Job;
#include "x86_data.h"

__attribute__((target("xsave"))) static uint64_t xcr0(void) {
    return __builtin_ia32_xgetbv(0);
}
static int has_avx2(void) {
    unsigned a,b,c,d;
    const unsigned need=(1u<<27)|(1u<<28);
    return __get_cpuid(1,&a,&b,&c,&d) && (c&need)==need && (xcr0()&6)==6 &&
           __get_cpuid_count(7,0,&a,&b,&c,&d) && (b&(1u<<5));
}

static void invoke_arch(const Job *j,int wide,int windows,const void *x,const void *y,void *out,uint32_t n) {
    uintptr_t before,after;
    __asm__ volatile("movq %%rsp,%0":"=r"(before)::"memory");
    if(windows) (wide?j->win_avx:j->win_sse)(x,y,out,n);
    else (wide?j->avx:j->sse)(x,y,out,n);
    __asm__ volatile("movq %%rsp,%0":"=r"(after)::"memory");
    assert(before==after);
}

#include "isa_client.h"
