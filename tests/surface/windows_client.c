/* A real Windows consumer. The cross-link test builds this executable but
   never executes it. All storage and transports in this fixture are local. */
#include "acommit.h"
#include "adelta.h"
#include "ainput.h"
#include "asurface_plan.h"
#include "asys_region.h"
#include "protocols/routes/transport.h"
#include "protocols/wayland/protocol.h"
#include <assert.h>
#include <string.h>
#if !defined(_WIN64) || defined(NDEBUG)
#error Windows x64 or ARM64 target with assertions required
#endif
_Static_assert(sizeof(void *)==8 && sizeof(long)==4, "Windows LLP64");
_Static_assert(sizeof(AINEvent)==224 && sizeof(ASurfacePlanStep)==304, "Surface ABI");
_Static_assert(sizeof(ATransportRef)==16 && sizeof(ATransportView)==48, "Transport ABI");

extern int windows_inventory(void);
extern int windows_surface(void);
extern int windows_plan(void);
extern int windows_input(void);
extern int windows_delta(void);

static void retired(void *count) { ++*(unsigned *)count; }

static void channels(void) {
    /* FD passing and built-in POSIX sockets have no Windows implementation.
       A host mapping and the generated in-process ring route are portable. */
    ATransport *c=NULL;
    APTransport stream;
    int fd=-1;
    ATransportDesc pixels={{88,7},256,0,ATR_BUFFER,ATR_READ,1,0};
    assert(atr_open(2,&c)==ATR_OK);
    assert(atr_create(c,&pixels)==ATR_UNAVAILABLE);
    assert(atr_import_fd(c,&pixels,-1)==ATR_UNAVAILABLE);
    assert(atr_export_fd(c,pixels.ref,&fd)==ATR_UNAVAILABLE);
    assert(atr_send_fd(c,-1,pixels.ref)==ATR_UNAVAILABLE);
    assert(atr_receive_fd(c,-1,&pixels)==ATR_UNAVAILABLE);
    assert(ap_socket_transport(&stream,AP_TCP,-1)==AP_UNSUPPORTED);
    unsigned count=0;
    uint8_t local[256]={0};
    assert(!atr_attach(c,&pixels,local,retired,&count));
    _Alignas(64) uint8_t map[448];
    APRing writer,reader;
    ATransportAPR adapter={0};
    assert(ap_ring_bytes(1,256)==sizeof map && !ap_ring_init(map,sizeof map,1,256));
    assert(!ap_ring_open(map,sizeof map,AP_PRODUCER,&writer));
    assert(!ap_ring_open(map,sizeof map,AP_CONSUMER,&reader));
    assert(!atr_bind_ring(c,&adapter,&writer));
    ATransportOffer caps={ATR_BIT(ATR_RING),ATR_BIT(ATR_STAGE),ATR_BIT(ATR_BUFFER),ATR_SAME_OBJECT};
    APProfile profile=ap_surface_profile();
    uint8_t frame[1152],damage[16]={[8]=8,[12]=8};
    at_surface_tx tx={0};
    assert(!at_surface_init(&tx,c,1,&profile,&caps,&caps,frame,sizeof frame));
    ap_surface_msg_commit value={77,1,3,pixels.ref.id,2,(uint32_t)pixels.ref.generation,8,8,8,8,120,0,1,0};
    APMeta meta={0};
    assert(!at_surface_send_commit(&tx,&meta,&value,damage,sizeof damage));
    assert(tx.plan.path==ATR_RING);
    APSpan span;
    APFrame header;
    ap_surface_msg_commit got;
    assert(!ap_acquire(&reader,&span));
    assert(!ap_surface_decode_commit(&profile,span.data,span.len,&got,&header));
    assert(got.f_buffer_id==pixels.ref.id && got.f_buffer_generation==pixels.ref.generation);
    assert(header.tail_bytes==16 && !memcmp(header.tail,damage,16));
    assert(!ap_release(&reader,span.ticket));
    assert(!atr_unbind(c,ATR_RING) && !atr_revoke(c,pixels.ref) && count==1);
    assert(!atr_close(c));
}

static void wayland(void) {
    const AWSchema *schema=awp_wayland_schema();
    AWConnection *client=aw_open(schema,AW_CLIENT,16), *server=aw_open(schema,AW_SERVER,16);
    assert(client && server);
    AWRef display;
    uint8_t wire[128];
    AWOutput out={.data=wire,.capacity=sizeof wire};
    assert(!aw_lookup(client,1,&display));
    assert(!awp_wayland_wl_display_request_sync(client,&display,&out,2));
    AWEvent event;
    assert(!aw_decode(server,wire,out.size,out.fds,out.fd_count,&event));
    assert(event.sender.id==1 && event.args[0].value==2);
    aw_close(client);aw_close(server);
}

int main(void) {
    assert(!windows_inventory());
    assert(asys_abi()==ASYS_ABI && asys_region_abi()==1 && atr_abi()==ATR_ABI);
    assert(ap_abi()==AP_ABI && aw_abi()==AW_ABI && asc_abi()==ASC_ABI);
    assert(asurf_abi()==ASURF_ABI && asurf_plan_abi()==ASURF_PLAN_ABI);
    assert(ain_abi()==AIN_ABI && adelta_abi()==1);
    assert(!(adelta_capabilities()&(ADELTA_LZ4|ADELTA_ZSTD)));
    channels();
    wayland();
    return windows_surface() || windows_plan() || windows_input() || windows_delta();
}
