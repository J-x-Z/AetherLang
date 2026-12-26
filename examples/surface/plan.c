/* Tiny CPU consumer of the standalone execution plan. The same steps also feed
   the optional AG_PRESENT_ABI adapter in asurface_plan_graphics.h. */
#include "asurface_plan.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#define OK(expr) do { int rc=(expr); if (rc) { \
    fprintf(stderr,"line %d: %s -> %d\n",__LINE__,#expr,rc); return 1; } } while (0)

int main(void) {
    ASurfaceRuntime *rt=asurf_new(1,2,1);
    ASurfaceRef surface,buffer={5,1};
    OK(asurf_create(rt,21,ASURF_OFFSCREEN,NULL,0,&surface));
    ASurfaceState state;
    OK(asurf_get_state(rt,&surface,ASURF_PENDING,&state));
    state.physical_width=state.logical_width=16;
    state.physical_height=state.logical_height=8;
    state.pixel_format=10; /* Host code for premultiplied RGBA8. */
    state.alpha_mode=ASURF_ALPHA_PREMULTIPLIED;
    OK(asurf_state(rt,&surface,&state));
    ASurfacePlanConfig config={surface,asurf_plan_layout(&state),16,16,8,ASPLAN_RGBA8,ASPLAN_RGBA8,0};
    ASurfacePlan *plan=NULL;
    OK(asurf_plan_new(&config,&plan));
    ASurfacePlanTarget target={{99,1},1,0};
    uint32_t image[128],output[128]={0};
    for (uint32_t i=0;i<128;++i) image[i]=0xff000000u+i;
    uint64_t drawn=0;
    unsigned callbacks=0,releases=0;
    for (unsigned i=0;i<3;++i) {
        OK(asurf_attach(rt,&surface,&buffer,0));
        if (i==1) {
            image[17]=0xff112233u;image[18]=0xff445566u;
            const ASurfaceRect a={1,1,1,1},b={2,1,1,1};
            OK(asurf_damage(rt,&surface,&a,ASURF_PHYSICAL));
            OK(asurf_damage(rt,&surface,&b,ASURF_PHYSICAL));
        }
        OK(asurf_request_frame(rt,&surface,i+1));
        ASurfaceReceipt receipt;
        OK(asurf_commit(rt,&surface,&receipt));
        ASurfaceFrame f;
        OK(asurf_frame(rt,receipt.ticket,&f));
        ASurfacePlanStep step;
        OK(asurf_plan_prepare(plan,&f,&target,&step));
        /* This particular configuration is a 1:1 copy. */
        for (uint32_t j=0;j<step.count;++j) {
            ASurfaceRect r=step.clips[j];
            for (uint32_t y=0;y<r.height;++y) {
                uint32_t pos=(r.y+y)*16+r.x;
                memcpy(output+pos,image+pos,r.width*sizeof(uint32_t));
            }
        }
        if (memcmp(output,image,sizeof output)) return 1;
        drawn+=step.pixels;
        OK(asurf_present(rt,step.transaction,i+1));
        ASurfaceCallbacks cb;
        OK(asurf_callbacks(rt,step.ticket,&cb));
        callbacks+=cb.count;
        OK(asurf_complete(rt,step.ticket));
        OK(asurf_plan_finish(rt,plan,&step));
        ASurfaceRelease release;
        OK(asurf_release(rt,step.ticket,&release));
        releases+=release.emit;
        OK(asurf_retire(rt,step.ticket));
        target.base_ticket=step.ticket;
    }
    OK(asurf_plan_drop(plan));
    OK(asurf_destroy(rt,&surface));
    OK(asurf_drop(rt));
    printf("pixels=%" PRIu64 " callbacks=%u releases=%u\n",drawn,callbacks,releases);
    return 0;
}
