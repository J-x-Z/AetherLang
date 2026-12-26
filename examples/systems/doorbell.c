/* Two generated devices using an actual pool lease. The shared device
 * consumes a counted slice. The GPU device submits an authorized AGC1 plan.
 * The caller supplies a trusted kernel and the only legal resource table. */
#include "asys_endpoint.h"
#include "devices/shared_mem/device.h"
#include "devices/gpu/device.h"
#include "gfx_commands.h"
#if defined(AV_METAL) || defined(AV_VULKAN)
#include "gfx_image.h"
#endif
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <inttypes.h>
#if defined(AV_METAL)
#include "gfx_metal.h"
#define ID "metal"
#define View ag_metal_view
#define drop ag_metal_release
#define allocate ag_metal_alloc
#define contents ag_metal_contents
#elif defined(AV_VULKAN)
#include "gfx_replay.h"
#define ID "vulkan"
#define View ag_vk_view
#define drop ag_vk_release
#define allocate ag_vk_alloc
#define contents ag_vk_contents
#else
#define ID "plan"
#endif
#ifdef NDEBUG
#error Assertions are required
#endif
enum { W=191, H=109, N=W*H, WORDS=N+9, PAGE=16384 };
static void post(AVDevice *d,AVDispatch fn,uint64_t base,uint64_t at,uint64_t n) {
    uint32_t seq=13;
    assert(!fn(d,base+32,8,1,(uint8_t *)&at));
    assert(!fn(d,base+40,8,1,(uint8_t *)&n));
    assert(!fn(d,base+64,4,1,(uint8_t *)&seq));
}
static void shared_device(ASRegion *region,uint8_t *payload) {
    AVDevice *d=NULL;
    assert(!avd_shared_mem_new(&d) && !asdev_start(d,1));
    for(unsigned i=0;i<4096;i++)payload[4096+i]=i%251;
    post(d,avd_shared_mem_mmio,avd_shared_mem_base,4096,4096);
    AVMessage m={0};
    ASView view={0};
    assert(asdev_read_view(d,region,51,9,4096,0,&m,&view)==AS_STALE);
    assert(!m.ticket && !view.host);
    assert(!asdev_read_view(d,region,51,10,4096,0,&m,&view));
    assert(view.host==payload+4096 && view.bytes==4096 && m.value==13 && view.rights==AS_READ);
    for(unsigned i=0;i<4096;i++)assert(view.host[i]==i%251);
    assert(asys_region_close(region)==AS_BUSY && asdev_reset(d)==AS_BUSY);
    assert(!asys_release(region,&view,AS_HOST,0));
    assert(!asdev_finish(d,m.ticket,1,99));
    uint64_t done=0;
    assert(!avd_shared_mem_mmio(d,avd_shared_mem_addr_fence,8,0,(uint8_t *)&done));
    assert(done==99 && asdev_pending(d)==AV_DONE_BIT);
    post(d,avd_shared_mem_mmio,avd_shared_mem_base,PAGE-4,16);
    assert(asdev_read_view(d,region,51,10,4,0,&m,&view)==AS_RANGE);
    assert(!asdev_reset(d) && !asdev_close(d));
}
#if defined(AV_METAL) || defined(AV_VULKAN)
static uint64_t execute(const char *kernel,AGCmdPlan *plan) {
    FILE *f=fopen(kernel,"rb");assert(f && !fseek(f,0,SEEK_END));
    long n=ftell(f);assert(n>0 && n<=1048576);
    rewind(f);
    void *bytes=malloc(n);assert(bytes && fread(bytes,1,n,f)==(size_t)n && !fclose(f));
    AGImageDesc desc; AGImage *im=NULL;
    assert(!ag_image_init(&desc,W,H,W,H));
    desc.ops=AG_READ_BGRA|AG_GAMMA2|AG_OPAQUE_INPUT;
    assert(!ag_image_compile(&desc,AG_FUSED,0,&im));
    AGImageStep step;
    assert(ag_image_steps(im)==1 && !ag_image_step(im,&desc,0,&step) && step.lanes==N);
    ag_image_drop(im);
    uint64_t timing=0;
#ifdef AV_METAL
    ag_metal_context *c=NULL;
    ag_metal_pipeline *k=NULL;
    assert(!ag_metal_open(NULL,NULL,2,1,&c));
    assert(!ag_metal_prepare(c,bytes,n,AG_METAL_GROUP64,&k));
#else
    ag_vk_context *c=NULL;
    ag_vk_pipeline *k=NULL;
    assert(!ag_vk_open(NULL,1,4,&c));
    assert(!ag_vk_prepare(c,bytes,n,&k));
#endif
    free(bytes);
    View v[3]={0};
    for(unsigned i=0;i<3;i++){
        assert(!allocate(c,WORDS*4,&v[i].buffer));
        v[i].count=WORDS;
    }
    uint32_t *src=contents(v[0].buffer), *dst=contents(v[2].buffer);
    assert(src && dst);
    memset(contents(v[1].buffer),0,WORDS*4);
    for(unsigned i=0;i<WORDS;i++) {src[i]=(i+111u)*0xd014ee43u;dst[i]=0x7bc0d3u;}
#ifdef AV_METAL
    AGCmd cmd[3];
    assert(!ag_cmd_expand(plan,NULL,0,cmd,3));
    assert(cmd[0].a==0 && cmd[1].a==0 && cmd[2].a==0);
    ag_metal_frame *frame=NULL;
    ag_metal_timing result;
    assert(!ag_metal_begin(c,&frame));
    assert(!ag_metal_dispatch(frame,k,step.p,v[cmd[1].b],v[cmd[1].c],v[cmd[1].d],cmd[1].e,64));
    assert(!ag_metal_submit(frame,NULL,NULL) && !ag_metal_wait(frame,&result));
    assert(!result.fault && result.dispatches==1);
    timing=result.gpu_ns;
    drop(frame);
#else
    ag_vk_bindings bind={&k,v,(const uint32_t (*)[AG_VK_PARAMS])&step.p,1,3,1,0};
    ag_vk_replay_result result;
    assert(!ag_vk_replay(c,plan,&bind,NULL,0,&result));
    assert(result.phase==AG_REPLAY_DONE && !result.fault && result.dispatches==1 && result.completions==1);
    timing=result.gpu_ns;
#endif
    for(unsigned i=0;i<WORDS;i++) {
        uint32_t pixel=0xff000000u;
        for(unsigned j=0;j<3;j++) {
            unsigned a=(src[i]>>(16-j*8))&255u;
            pixel|=((a*a+127)/255)<<(j*8);
        }
        assert(dst[i]==(i<N?pixel:0x7bc0d3u));
    }
    for(unsigned j=0;j<3;j++) drop(v[j].buffer);
    drop(k);drop(c);
    return timing;
}
#endif
int main(int argc,char **argv) {
    static _Alignas(PAGE) uint8_t payload[PAGE];
    void *pool=ag_pool_new(payload,PAGE,PAGE,2,51);
    uint64_t lease;
    assert(pool && !ag_pool_alloc(pool,PAGE,PAGE,1,&lease));
    ASMapping mapping={51,10,PAGE,0x90000000u,0,0,AS_RIGHTS(AS_HOST,AS_READ_WRITE),AS_COHERENT};
    ASRegion *region=NULL;
    assert(!asys_region_open(pool,lease,&mapping,AS_HOST,&region));
    shared_device(region,payload);
    AVDevice *d=NULL;
    assert(!avd_gpu_new(&d) && !asdev_start(d,1));
    AGCmd ops[3]={{.op=AG_CMD_BIND},{.op=AG_CMD_DISPATCH,.b=0,.c=1,.d=2,.e=N},{.op=AG_CMD_SUBMIT}};
    uint8_t *commands=payload+128;
    uint64_t len=ag_cmd_capture(ops,3,NULL,0,commands,PAGE-128);
    assert(len==120);
    post(d,avd_gpu_mmio,avd_gpu_base,128,len);
    AGCmdPlan *plan=NULL;
    AVMessage message={0};
    AVRoute route={0,0,0,1,2,N};
    #define CLAIM(g) asdev_gpu_take(d,region,51,g,0,&route,1,0,&message,&plan)
    assert(CLAIM(9)==AS_STALE && !plan);
    route.target=1;
    assert(CLAIM(10)==AS_PERMISSION && !plan);
    route.target=2;
    commands[0]^=1;
    assert(CLAIM(10)==AS_FORMAT && !plan);
    commands[0]^=1;
    assert(!CLAIM(10) && plan && message.value==13);
    assert(asdev_suspend(d)==AS_BUSY && !asdev_pending(d));
    memset(commands,0,len); /* only command bytes were snapshotted */
    assert(!asys_region_close(region));
    assert(!ag_pool_retire(pool,lease) && !ag_pool_destroy(pool));
    uint64_t timing=0;
#if defined(AV_METAL) || defined(AV_VULKAN)
    assert(argc==2); timing=execute(argv[1],plan);
    const unsigned pixels=N;
#else
    (void)argc;(void)argv;
    AGCmd parsed[3];
    assert(!ag_cmd_expand(plan,NULL,0,parsed,3) && !memcmp(parsed,ops,sizeof ops));
    const unsigned pixels=0;
#endif
    ag_cmd_drop(plan);
    assert(!asdev_finish(d,message.ticket,1,12345));
    uint64_t fence=0;
    assert(!avd_gpu_mmio(d,avd_gpu_addr_fence,8,0,(uint8_t *)&fence));
    assert(fence==12345 && asdev_pending(d)==AV_DONE_BIT && !asdev_close(d));
    printf("{\"backend\":\"%s\",\"pixels\":%u,\"command_bytes\":120,\"fence\":%" PRIu64 ",\"gpu_ns\":%" PRIu64 "}\n",ID,pixels,fence,timing);
}
