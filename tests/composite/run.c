// Exercise the public preparation and execution ABI on a fan-out graph.
#include "ac_run.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "check failed at %d: %s\n", __LINE__, #x); exit(2); } } while (0)
#define CPU(a,b) {a,b,0,0,0,3,add}
#define GPU(a,b,d,k) {a,b,d,0,k,3,NULL}
enum { N = 1025 };
static void add(const void *ax,const void *ay,void *out,uint64_t n) {
    for(uint64_t i=0;i<n;i++) {
        uint32_t a,b;
        memcpy(&a,(const unsigned char *)ax+4*i,4);
        memcpy(&b,(const unsigned char *)ay+4*i,4);
        a+=b;
        memcpy((unsigned char *)out+4*i,&a,4);
    }
}
static void cpu(void) {
    CHECK(acx_abi()==1 && sizeof(ACXStep)==32 && sizeof(ACXStats)==64);
    ACXStep steps[128];
    int32_t err=0;
    for(unsigned i=0;i<128;i++) steps[i]=(ACXStep)CPU(i?i-1:ACP_X,ACP_Y);
    uint32_t x[N],y[N],out[N];
    for(unsigned i=0;i<N;i++) {x[i]=i*0x9e3779b9u;y[i]=i+1;}
    CHECK(!acx_prepare(steps,128,ACD_U32,N,8*N-1,NULL,NULL,&err) && err==ACX_BUDGET);
    ACXSession *s=acx_prepare(steps,128,ACD_U32,N,8*N,NULL,NULL,&err);
    CHECK(s && !err);
    CHECK(!acx_run(s,NULL,NULL,NULL,0));
    CHECK(acx_run(s,x,y,(uint8_t *)x+1,N)==ACX_ALIAS);
    CHECK(acx_run(s,x,y,out,N-1)==ACX_INVALID);
    CHECK(acx_run(s,x,(void *)(UINTPTR_MAX-5),out,N)==ACX_INVALID);
    CHECK(!acx_run(s,x,y,out,N));
    for(unsigned i=0;i<N;i++) CHECK(out[i]==x[i]+128*y[i]);
    CHECK(!acx_run(s,x,y,y,N) && !memcmp(out,y,sizeof out));
    ACXStats m;
    CHECK(!acx_stats(s,&m) && m.hosts==2 && m.scratch_bytes==8*N && m.runs==2);
    CHECK(!m.uploaded && !m.downloaded && m.commands==128 && m.calls==128);
    acx_close(s);
    ACXStep fork[]={CPU(ACP_X,ACP_Y),CPU(0,ACP_X),CPU(0,0),CPU(2,1)};
    s=acx_prepare(fork,4,ACD_U32,N,12*N,NULL,NULL,&err);
    CHECK(s && !acx_run(s,x,x,x,N));
    for(unsigned i=0;i<N;i++) CHECK(x[i]==7u*i*0x9e3779b9u);
    acx_close(s);
    steps[0].features=0x80000000;
    CHECK(!acx_prepare(steps,1,2,N,0,NULL,NULL,&err) && err==ACX_FEATURE);
    steps[0].features=0;steps[0].flags=1;
    CHECK(!acx_prepare(steps,1,2,N,0,NULL,NULL,&err) && err==ACX_VERIFY);
    steps[0].flags=3;steps[0].x=0;
    CHECK(!acx_prepare(steps,1,2,N,0,NULL,NULL,&err) && err==ACX_INVALID);
    CHECK(!acx_prepare(steps,129,2,N,0,NULL,NULL,&err) && err==ACX_INVALID);
    CHECK(!acx_prepare(steps,1,2,UINT64_MAX,0,NULL,NULL,&err) && err==ACX_INVALID);
    acx_close(NULL);
    puts("CPU 128 steps, two scratch slots, fanout, memory budget and ABI guards passed");
}

static unsigned char *image(const char *path,uint64_t *size) {
    FILE *f=fopen(path,"rb");
    CHECK(f && !fseek(f,0,SEEK_END));
    long n=ftell(f);
    CHECK(n>0 && n<16777216 && !fseek(f,0,SEEK_SET));
    unsigned char *p=malloc((size_t)n);
    CHECK(p && fread(p,1,(size_t)n,f)==(size_t)n && !fclose(f));
    *size=(uint64_t)n;
    return p;
}
static void *open_device(int domain,char **args,int *mul) {
    uint64_t n=0;
    int err=0;
    unsigned char *p=image(args[1],&n);
    void *s=acd_open(domain,args[0],1u<<23,p,n,&err);
    free(p);
    CHECK(s && !err);
    p=image(args[2],&n);
    *mul=acd_load(s,p,n);
    free(p);
    CHECK(*mul>0);
    return s;
}
static void mixed(char **a) {
    int m=0,v=0;
    void *metal=open_device(1,a,&m), *vulkan=open_device(2,a+3,&v);
    // A and B stay on Metal. B transfers to Vulkan. A also goes to the
    // CPU. D fans out on Vulkan. Reused Y and D are not uploaded twice.
    ACXStep ops[]={
        GPU(ACP_X,ACP_Y,1,0), GPU(0,ACP_Y,1,m), CPU(0,ACP_X),
        GPU(1,2,2,0), GPU(3,ACP_Y,2,v), GPU(4,3,2,0)
    };
    int err=0;
    ACXSession *s=acx_prepare(ops,6,ACD_U32,N,16*N*4,metal,vulkan,&err);
    CHECK(s && !err);
    uint32_t x[N],y[N],out[N];
    for(unsigned r=0;r<4;r++) {
        for(unsigned i=0;i<N;i++) {x[i]=i*521u+r;y[i]=0x123456u+r*257u+i;}
        CHECK(!acx_run(s,x,y,out,N));
        for(unsigned i=0;i<N;i++) {
            uint32_t a0=x[i]+y[i], b=a0*y[i], c=a0+x[i], d=b+c;
            CHECK(out[i]==d*y[i]+d);
        }
    }
    ACXStats stats;
    CHECK(!acx_stats(s,&stats) && stats.runs==4 && stats.calls==1 && stats.dispatches==5);
    CHECK(stats.uploaded==4u*5u*N*4u && stats.downloaded==4u*3u*N*4u);
    printf("Metal CPU Vulkan fanout (%u commands) upload=%" PRIu64 " read=%" PRIu64 " scratch=%" PRIu64 "\n",
           stats.commands,stats.uploaded,stats.downloaded,stats.scratch_bytes);
    acx_close(s);
    ACDStats ms,vs;
    CHECK(!acd_stats(metal,&ms) && !acd_stats(vulkan,&vs) && !ms.buffers && !vs.buffers);
    // Roll back after Metal has allocated and Vulkan runs out of slots.
    int keys[15];
    for(unsigned i=0;i<15;i++) CHECK((keys[i]=acd_alloc(vulkan,ACD_U32,4))>0);
    CHECK(!acx_prepare(ops,6,ACD_U32,N,16*N*4,metal,vulkan,&err) && err<0);
    CHECK(!acd_stats(metal,&ms) && !acd_stats(vulkan,&vs) && !ms.buffers && vs.buffers==15);
    for(unsigned i=0;i<15;i++) CHECK(!acd_free(vulkan,keys[i]));
    ops[0].y=ACP_X;
    CHECK(!acx_prepare(ops,6,ACD_U32,N,16*N*4,metal,vulkan,&err) && err==ACX_ALIAS);
    ops[0].y=ACP_Y;
    s=acx_prepare(ops,6,ACD_U32,N,16*N*4,metal,vulkan,&err);
    CHECK(s && !acd_unload(vulkan,v));
    memcpy(out,x,sizeof x);
    int failure=acx_run(s,x,y,x,N);
    CHECK(failure<0 && !memcmp(x,out,sizeof x) && acx_run(s,x,y,x,N)==failure);
    CHECK(!acx_stats(s,&stats) && !stats.runs && stats.error==failure && stats.failed_command>0);
    acx_close(s);
    CHECK(!acd_stats(metal,&ms) && !acd_stats(vulkan,&vs) && !ms.buffers && !vs.buffers);
    acd_close(vulkan);
    acd_close(metal);
    puts("Rollback, staged output and failure isolation passed");
}
int main(int argc,char **argv) {
    CHECK(argc==1 || argc==7);
    cpu();
    if(argc==7) mixed(argv+1);
    return 0;
}
