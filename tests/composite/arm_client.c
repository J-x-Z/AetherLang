// Exercise actual AAPCS64 functions, including argument aliases, stack
// restoration and the low 64 bits of preserved AdvSIMD registers.
#define _GNU_SOURCE
#define _DARWIN_C_SOURCE
#include <assert.h>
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
typedef void (*Kernel)(const void *,const void *,void *,uint64_t);
typedef struct {uint32_t op,a,b,value;} Node;
typedef struct {
    const char *name;
    uint32_t ty,count,root;
    Node node[128];
    Kernel isa4,isa8,ir4,ir8;
} Job;
#include "arm_data.h"
__attribute__((noinline)) static void invoke_arch(const Job *j,int wide,int ir,const void *x,
                                                   const void *y,void *out,uint32_t n) {
    Kernel k=ir?(wide?j->ir8:j->ir4):(wide?j->isa8:j->isa4);
    uintptr_t before,after;
    register uint64_t g19 __asm__("x19")=UINT64_C(0xfedcba9876543210);
    register uint64_t g26 __asm__("x26")=UINT64_C(0x1122334455667788);
    register double a __asm__("d8")=1234.5,b __asm__("d9")=1345.5;
    register double c __asm__("d10")=234.75,d __asm__("d11")=12.5;
    register double e __asm__("d12")=-42.5,f __asm__("d13")=-76.25;
    register double g __asm__("d14")=-543.75,h __asm__("d15")=98.5;
#define LIVE "+r"(g19),"+r"(g26),"+w"(a),"+w"(b),"+w"(c),"+w"(d),"+w"(e),"+w"(f),"+w"(g),"+w"(h)
    __asm__ volatile("mov %0, sp":"=&r"(before),LIVE::"memory");
    k(x,y,out,n);
    __asm__ volatile("mov %0, sp":"=&r"(after),LIVE::"memory");
    assert(before==after && !(after&15) && g19==UINT64_C(0xfedcba9876543210) &&
           g26==UINT64_C(0x1122334455667788));
    assert(a==1234.5 && b==1345.5 && c==234.75 && d==12.5 &&
           e==-42.5 && f==-76.25 && g==-543.75 && h==98.5);
}
#include "isa_client.h"
