#define _GNU_SOURCE 1
#define _DARWIN_C_SOURCE 1
#include "vector_ref.h"
#include <stdio.h>
#if defined(__unix__) || defined(__APPLE__)
#include <sys/mman.h>
#include <unistd.h>
#endif

static unsigned cases, rejects, guarded;
static uint32_t native;

static uint32_t fast_path(uint32_t k) {
    if (k==ASV_AFFINE32 || k==ASV_METADATA || k==ASV_HEADER) return ASV_AETHER;
    return native ? native : ASV_GENERIC;
}

static void compare(uint32_t k, size_t n, unsigned off, uint32_t path, int inplace) {
    _Alignas(16) uint8_t input[2240], output[2240], expect[2240], backup[2240];
    size_t left=n*input_unit[k], right=n*output_unit[k];
    unsigned out_off=inplace ? off : 15-off;
    uint8_t *s=input+off, *d=inplace ? s : output+out_off;
    memset(input,0x61,sizeof input); memset(output,0xcd,sizeof output);
    fill_input(s,left);
    memcpy(backup,input,sizeof input);
    memcpy(expect,inplace?input:output,sizeof expect);

    ASVJob j=job_for(k,n);
    j.path=path;
    if (inplace) { j.flags=ASV_IN_PLACE; j.target_generation=j.source_generation; }
    ASVSpan src={s,left,21,11,64,AS_READ|ASV_CPU_READY,off?1:16};
    ASVSpan dst={d,right,inplace?21:22,j.target_generation,64,AS_WRITE|ASV_CPU_READY,out_off?1:16};
    ASVShape shape;
    ASVReport result;
    assert(!asys_vector_shape(k,n,&shape));
    assert(shape.source_unit==input_unit[k] && shape.target_unit==output_unit[k]);
    assert(shape.source_bytes==left && shape.target_bytes==right);
    reference(s,expect+out_off,&j);
    assert(!asys_vector_run(&src,&dst,&j,&result));
    uint32_t selected=n<4 || path==ASV_GENERIC ? ASV_GENERIC : fast_path(k);
    uint64_t bulk=selected==ASV_GENERIC ? 0 : n/4*4;
    assert(result.path==selected && !result.reserved);
    assert(result.bulk_records==bulk && result.tail_records==n-bulk);
    assert(result.source_bytes==left && result.target_bytes==right);
    if (memcmp(expect,inplace?input:output,sizeof expect)) {
        fprintf(stderr,"mismatch k=%u n=%zu off=%u path=%u inplace=%d\n",k,n,off,path,inplace);
        assert(0);
    }
    if (!inplace) assert(!memcmp(backup,input,sizeof input));
    ++cases;
}

static void negative(void) {
    _Alignas(16) uint8_t input[64],output[64],backup[64];
    memset(input,7,sizeof input); memset(output,5,sizeof output); memcpy(backup,output,sizeof backup);
    ASVSpan s={input,32,21,11,8,AS_READ|ASV_CPU_READY,8};
    ASVSpan d={output,32,22,13,8,AS_WRITE|ASV_CPU_READY,8};
    ASVJob j=job_for(ASV_BE32,8);
    ASVReport r, initial;
    memset(&initial,0x55,sizeof initial);
#define REJECT(code, ...) do { \
    ASVSpan a=s, b=d; ASVJob w=j; r=initial; \
    __VA_ARGS__; \
    assert(asys_vector_run(&a,&b,&w,&r)==(code)); \
    assert(!memcmp(&r,&initial,sizeof r) && !memcmp(backup,output,sizeof backup)); \
    for (size_t i=0;i<sizeof input;i++) assert(input[i]==7); \
    rejects++; \
} while (0)
    REJECT(AS_INVALID, a.object=0);
    REJECT(AS_INVALID, b.generation=0);
    REJECT(AS_INVALID, b.access|=8);
    REJECT(AS_INVALID, a.data=NULL);
    REJECT(AS_INVALID, w.kind=0);
    REJECT(AS_INVALID, w.flags=2);
    REJECT(AS_INVALID, w.reserved=1);
    REJECT(AS_INVALID, w.arg1=1);
    REJECT(AS_RANGE, w.kind=ASV_XY16; w.arg0=32768);
    REJECT(AS_RANGE, w.kind=ASV_XY16; w.arg1=(uint32_t)-32769);
    REJECT(AS_RANGE, w.count=UINT64_MAX);
    REJECT(AS_RANGE, a.bytes--);
    REJECT(AS_RANGE, b.bytes--);
    REJECT(AS_RANGE, a.offset=UINT64_MAX-31);
    REJECT(AS_RANGE, b.data=(uint8_t *)(uintptr_t)(UINT64_MAX-15));
    REJECT(AS_ALIGN, b.alignment=3);
    REJECT(AS_ALIGN, b.alignment=0);
    REJECT(AS_ALIGN, a.data++);
    REJECT(AS_PERMISSION, a.access=AS_WRITE|ASV_CPU_READY);
    REJECT(AS_PERMISSION, b.access=AS_READ|ASV_CPU_READY);
    REJECT(AS_STALE, w.source_generation++);
    REJECT(AS_STALE, w.target_generation++);
    REJECT(AS_STALE, a.object=b.object);
    REJECT(AS_SYNC, a.access=AS_READ);
    REJECT(AS_SYNC, b.access=AS_WRITE);
    REJECT(ASV_ALIAS, b.data=input+8);
    REJECT(ASV_ALIAS, a.object=b.object; a.generation=w.source_generation=b.generation; a.offset++);
    REJECT(ASV_ALIAS, b=a; b.access=6; w.target_generation=a.generation);
    REJECT(ASV_ALIAS, b=a; b.access=6; w.target_generation=a.generation; w.flags=1; b.offset++);
    REJECT(ASV_ALIAS, b=a; b.access=6; w.target_generation=a.generation; w.flags=1; w.kind=ASV_XY16; w.count=4);
    REJECT(ASV_UNAVAILABLE, w.path=ASV_GENERIC|ASV_NEON);
    REJECT(ASV_UNAVAILABLE, w.path=ASV_AETHER);
    REJECT(ASV_UNAVAILABLE, w.path=native==ASV_NEON ? ASV_SSE2 : ASV_NEON);
#undef REJECT
    assert(asys_vector_run(NULL,&d,&j,&r)==AS_INVALID);
    assert(asys_vector_run(&s,NULL,&j,&r)==AS_INVALID);
    assert(asys_vector_run(&s,&d,NULL,&r)==AS_INVALID);
    assert(asys_vector_run(&s,&d,&j,NULL)==AS_INVALID);
    ASVShape shape={7,3,2,1}, saved=shape;
    assert(asys_vector_shape(8,1,&shape)==AS_INVALID);
    assert(asys_vector_shape(ASV_XY16,UINT64_MAX/8+1,&shape)==AS_RANGE);
    assert(!memcmp(&shape,&saved,sizeof shape));
    assert(!asys_vector_shape(ASV_METADATA,UINT64_MAX/32,&shape));
    assert(shape.source_bytes==UINT64_MAX-31);
    d=s; d.data+=32; d.offset+=32; d.access=AS_WRITE|ASV_CPU_READY;
    j.target_generation=s.generation;
    assert(!asys_vector_run(&s,&d,&j,&r)); /* adjacent views */
    s.data=NULL; s.bytes=0; s.access=AS_READ_WRITE|ASV_CPU_READY;
    j.count=0;
    assert(!asys_vector_run(&s,&s,&j,&r));
    assert(!r.source_bytes && !r.target_bytes && !r.bulk_records && !r.tail_records);
    s.data=input; s.bytes=32; j.count=8; j.flags=ASV_IN_PLACE;
    assert(!asys_vector_run(&s,&s,&j,&r));
}

static void guard_pages(void) {
#if defined(__unix__) || defined(__APPLE__)
    size_t page=(size_t)sysconf(_SC_PAGESIZE);
    uint8_t *p=mmap(NULL,page*4,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);
    assert(p!=MAP_FAILED);
    assert(!mprotect(p+page,page,PROT_NONE));
    assert(!mprotect(p+page*3,page,PROT_NONE));
    for (uint32_t k=1;k<=ASV_HEADER;k++) for (size_t n=1;n<=19;n++) {
        size_t left=input_unit[k]*n, right=output_unit[k]*n;
        ASVSpan s={p+page-left,left,21,11,0,5,1};
        ASVSpan d={p+page*3-right,right,22,13,0,6,1};
        ASVJob j=job_for(k,n);
        ASVReport r;
        uint8_t expect[320];
        fill_input(s.data,left);
        reference(s.data,expect,&j);
        assert(!mprotect(p,page,PROT_READ));
        assert(!asys_vector_run(&s,&d,&j,&r));
        assert(!memcmp(d.data,expect,right));
        assert(!mprotect(p,page,PROT_READ|PROT_WRITE));
        guarded++;
    }
    assert(!munmap(p,page*4));
#endif
}

int main(int argc, char **argv) {
    assert(asys_vector_abi()==1 && asys_vector_paths(0)==0 && asys_vector_paths(8)==0);
    native=asys_vector_paths(ASV_BE32)&~ASV_GENERIC;
    assert(!native || native==ASV_NEON || native==ASV_SSE2);
    if (argc==2) {
        if (!strcmp(argv[1],"portable")) assert(!native);
        else if (!strcmp(argv[1],"neon")) assert(native==ASV_NEON);
        else { assert(!strcmp(argv[1],"sse2")); assert(native==ASV_SSE2); }
    }
    for (uint32_t k=1;k<=ASV_HEADER;k++) {
        assert(asys_vector_paths(k)==(ASV_GENERIC|fast_path(k)));
        for (size_t n=0;n<=67;n++) for (unsigned off=0;off<16;off++) {
            compare(k,n,off,ASV_GENERIC,0);
            compare(k,n,off,ASV_AUTO,0);
            compare(k,n,off,fast_path(k),0);
            if (input_unit[k]==output_unit[k]) {
                compare(k,n,off,ASV_AUTO,1);
                compare(k,n,off,ASV_GENERIC,1);
            }
        }
    }
    negative();
    guard_pages();
    printf("{\"cases\":%u,\"guard_pages\":%u,\"rejections\":%u,\"native\":%u}\n",
           cases,guarded,rejects,native);
}
