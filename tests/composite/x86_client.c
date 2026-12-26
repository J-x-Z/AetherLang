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

static uint32_t get(const void *ptr) {
    uint32_t v;
    memcpy(&v,ptr,4);
    return v;
}
static uint32_t evaluate(const Job *j,uint32_t x,uint32_t y) {
    uint32_t values[128]={0};
    for(uint32_t i=0;i<j->count;i++) {
        Node n=j->node[i];
        uint32_t a=values[n.a],b=values[n.b];
        if(n.op<=3) values[i]=n.op==1?x:n.op==2?y:n.value;
        else if(j->ty==10) {
            float left,right;
            memcpy(&left,&a,4);memcpy(&right,&b,4);
            volatile float result=n.op==4?left+right:n.op==5?left-right:left*right;
            float tmp=result;
            values[i]=get(&tmp);
        } else {
            switch(n.op) {
            case 4:values[i]=a+b;break;
            case 5:values[i]=a-b;break;
            case 6:values[i]=a*b;break;
            case 7:values[i]=a&b;break;
            case 8:values[i]=a|b;break;
            case 9:values[i]=a^b;break;
            case 10:assert(b<32);values[i]=a<<b;break;
            case 11:assert(b<32);values[i]=a>>b;break;
            default:abort();
            }
        }
    }
    return values[j->root];
}
static int nan32(uint32_t u) {return (u&0x7fffffffu)>0x7f800000u;}
static uint32_t input(uint32_t index) {
    static const uint32_t edge[]={
        0,0x80000000u,1,0x80000001u,0x007fffffu,0x00800000u,0x7f7fffffu,
        0xff7fffffu,0x7f800000u,0xff800000u,0x7fc00011u,0x7f800001u,
        0xffffffffu,0x3f800000u,0xbf800000u,0x3f800001u,0x3f7fffffu
    };
    if(index<sizeof edge/sizeof *edge) return edge[index];
    uint32_t z=index*0x9e3779b9u+17;
    z^=z<<13;z^=z>>17;z^=z<<5;
    return z;
}

static uint64_t calls,checked,nans,payload_variations;
enum { MAX_N=257, BUFFER=MAX_N*4+128 };
static void invoke(const Job *j,int wide,int windows,const void *x,const void *y,void *out,uint32_t n) {
    uintptr_t before,after;
    __asm__ volatile("movq %%rsp,%0":"=r"(before)::"memory");
    if(windows) (wide?j->win_avx:j->win_sse)(x,y,out,n);
    else (wide?j->avx:j->sse)(x,y,out,n);
    __asm__ volatile("movq %%rsp,%0":"=r"(after)::"memory");
    assert(before==after);
    calls++;
}
static void compare(const Job *j,int wide,int windows,const uint8_t *dst,const uint32_t *expect,uint32_t n) {
    for(uint32_t i=0;i<n;i++) {
        uint32_t got=get(dst+i*4);
        if(j->ty==10 && nan32(expect[i]) && nan32(got)) {
            nans++;payload_variations+=expect[i]!=got;
        } else if(got!=expect[i]) {
            fprintf(stderr,"%s wide=%d win=%d n=%u i=%u %08x != %08x\n",
                    j->name,wide,windows,n,i,got,expect[i]);
            abort();
        }
        checked++;
    }
}
static void cases(const Job *j,int wide,int windows,uint32_t n,unsigned mode,unsigned offset) {
    _Alignas(64) uint8_t bytes[3][BUFFER],copy[3][BUFFER];
    uint32_t expect[MAX_N];
    memset(bytes,0xa5,sizeof bytes);
    uint8_t *x=bytes[0]+32+offset,*y=bytes[1]+32+(offset*3)%32;
    if(mode==3) y=x;
    unsigned target=mode==0?2:mode==2?1:0;
    uint8_t *dst=mode==0?bytes[2]+32+(offset*7)%32:mode==2?y:x;
    for(uint32_t i=0;i<n;i++) {
        uint32_t a=input(i),b=input(i+7);
        if(mode==3) b=a;
        memcpy(x+4*i,&a,4);memcpy(y+4*i,&b,4);
        expect[i]=evaluate(j,a,b);
    }
    memcpy(copy,bytes,sizeof bytes);
    invoke(j,wide,windows,x,y,dst,n);
    compare(j,wide,windows,dst,expect,n);
    size_t pos=(size_t)(dst-bytes[target]);
    memcpy(copy[target]+pos,dst,4*n);
    assert(!memcmp(bytes,copy,sizeof bytes));
}
static void guard_pages(const Job *j,int wide,int windows,uint8_t *base,size_t page) {
    uint32_t expect[17];
    for(uint32_t n=1;n<=17;n++) {
        uint8_t *x=base+page-4*n,*y=x+page*2,*out=y+page*2;
        for(uint32_t i=0;i<n;i++) {
            uint32_t a=input(i),b=input(i+9);
            memcpy(x+i*4,&a,4);memcpy(y+i*4,&b,4);
            expect[i]=evaluate(j,a,b);
        }
        invoke(j,wide,windows,x,y,out,n);
        compare(j,wide,windows,out,expect,n);
    }
}
int main(int argc,char **argv) {
    if(argc>2 || (argc==2 && strcmp(argv[1],"--avx2"))) return 2;
    int wide=argc==2;
    if(wide && !has_avx2()) {puts("AVX2 unavailable");return 77;}
    size_t page=(size_t)sysconf(_SC_PAGESIZE);
    assert(page>=4096 && page<=1024*1024);
    uint8_t *base=mmap(NULL,page*6,PROT_READ|PROT_WRITE,MAP_ANON|MAP_PRIVATE,-1,0);
    assert(base!=MAP_FAILED);
    for(unsigned i=1;i<6;i+=2) assert(!mprotect(base+i*page,page,PROT_NONE));
    const unsigned sizes[]={1,2,3,4,5,7,8,9,15,16,17,31,32,33,65,257};
    const unsigned offsets[]={0,1,3,15,31};
    size_t count=sizeof jobs/sizeof jobs[0];
    for(size_t i=0;i<count;i++) for(int win=0;win<=1;win++) for(int v=0;v<=wide;v++) {
        const Job *j=jobs+i;
        invoke(j,v,win,NULL,NULL,NULL,0);
        for(unsigned m=0;m<4;m++) for(size_t k=0;k<sizeof sizes/sizeof *sizes;k++)
            for(size_t l=0;l<sizeof offsets/sizeof *offsets;l++)
                cases(j,v,win,sizes[k],m,offsets[l]);
        guard_pages(j,v,win,base,page);
    }
    assert(!munmap(base,page*6));
    printf("{\"programs\":%zu,\"lanes\":%u,\"abis\":2,\"calls\":%" PRIu64
           ",\"elements\":%" PRIu64 ",\"nan_pairs\":%" PRIu64 ",\"nan_payload_differences\":%" PRIu64 "}\n",
           count,wide?8:4,calls,checked,nans,payload_variations);
    return 0;
}
