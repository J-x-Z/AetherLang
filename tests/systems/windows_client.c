/* Compile device.c and queue.c as separate units with their entry points
 * renamed by windows_link.py. All SDK includes come from the staged package. */
#if !defined(_WIN64) || defined(NDEBUG)
#error This client requires 64-bit Windows with assertions enabled
#endif
#include "asys_blocks.h"
#include "asys_dx.h"
#include "asys_endpoint.h"
#include "asys_profile.h"
#include "asys_protocol.h"
#include "asys_queue.h"
#include "asys_vector.h"
#include "devices/shared_mem/device.h"
#include "gfx_commands.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

int windows_devices(void);
int windows_queue(void);
_Static_assert(sizeof(long)==4 && sizeof(void *)==8, "Windows LLP64 required");
_Static_assert(sizeof(AQConfig)==88 && sizeof(AQRequest)==40 && sizeof(AQDone)==16, "queue ABI");
_Static_assert(sizeof(ASView)==72 && sizeof(AGCmd)==32 && sizeof(ASOp)==40, "systems ABI");

static void event_delivery(void) {
    uint32_t value=0;
    ASBinding binding={(uint8_t *)&value,sizeof value,AS_SHARED,AS_READ_WRITE};
    ASOp ops[]={{0,73,AS_ASTORE,0,4,AS_RELEASE,0,0},
                {0,0,AS_ALOAD,0,4,AS_ACQUIRE,1,0},
                {0,63,AS_SIGNAL,0,0,0,0,0}};
    ASResult result={0};
    binding.rights=AS_READ;
    assert(asys_execute(&binding,1,ops,3,1,&result)==AS_PERMISSION && !value);
    binding.rights=AS_READ_WRITE;
    assert(!asys_execute(&binding,1,ops,3,1,&result));
    assert(value==73 && result.registers[1]==73 && result.events==(UINT64_C(1)<<63));

    AQChannel *queue=aq_channel_new(2,AQ_MPSC);
    AQSignal *event=aq_signal_new();
    AVPCollector *profile=avp_new(73,AVP_LOCAL,1,2);
    uint64_t batch[]={result.registers[1],result.events}, received[2];
    assert(queue && event && profile && aq_signal_wait(event,0)==AQ_TIMEOUT);
    assert(aq_push(queue,batch,2)==2 && aq_push(queue,batch,1)==0);
    assert(!aq_signal_raise(event) && !aq_signal_raise(event));
    assert(!aq_signal_wait(event,1000) && !avp_count(profile,AVP_WAKE,1));
    assert(aq_pop(queue,received,2)==2 && !memcmp(batch,received,sizeof batch));
    uint32_t budget=2;
    assert(!aq_poll(queue,received,1,&budget) && budget==1);
    assert(!aq_pop(queue,received,1) && aq_signal_wait(event,1)==AQ_TIMEOUT);
    assert(aq_signal_wait(NULL,0)==AQ_INVALID && aq_signal_raise(NULL)==AQ_INVALID);
    AVPStats stats;
    assert(!avp_stats(profile,&stats) && stats.counts[AVP_WAKE]==1);
    avp_drop(profile);
    aq_signal_drop(event);
    aq_channel_drop(queue);
}

static void shared_commands(void) {
    static _Alignas(128) uint8_t ram[4096];
    void *pool=ag_pool_new(ram,sizeof ram,sizeof ram,2,51);
    uint64_t lease=0,offset=128;
    assert(pool && !ag_pool_alloc(pool,sizeof ram,128,1,&lease));
    AGCmd ops[]={{.op=AG_CMD_BIND},{.op=AG_CMD_DISPATCH,.c=1,.d=2,.e=32},{.op=AG_CMD_SUBMIT}};
    uint64_t bytes=ag_cmd_capture(ops,3,NULL,0,ram+offset,sizeof ram-offset);
    assert(bytes==120);
    ASMapping mapping={51,10,sizeof ram,0,0,0,AS_RIGHTS(AS_HOST,AS_READ),AS_COHERENT};
    ASRegion *region=NULL;
    assert(!asys_region_open(pool,lease,&mapping,AS_HOST,&region));
    AVDevice *d=NULL;
    uint32_t sequence=13;
    assert(!avd_shared_mem_new(&d) && !asdev_start(d,1));
    assert(!avd_shared_mem_mmio(d,avd_shared_mem_addr_position,8,1,(uint8_t *)&offset));
    assert(!avd_shared_mem_mmio(d,avd_shared_mem_addr_bytes,8,1,(uint8_t *)&bytes));
    assert(!avd_shared_mem_mmio(d,avd_shared_mem_addr_submit,4,1,(uint8_t *)&sequence));
    AVMessage message={0};
    ASView view={0};
    assert(asdev_read_view(d,region,51,9,128,0,&message,&view)==AS_STALE);
    assert(!message.ticket && !view.host);
    assert(!asdev_read_view(d,region,51,10,128,0,&message,&view));
    assert(view.host==ram+offset && view.bytes==bytes && message.value==sequence);
    assert(asys_region_close(region)==AS_BUSY && asdev_reset(d)==AS_BUSY);
    AGCmdPlan *plan=NULL;
    AGCmd parsed[3];
    assert(!ag_cmd_replay(view.host,view.bytes,0,&plan) && plan);
    assert(!ag_cmd_expand(plan,NULL,0,parsed,3) && !memcmp(parsed,ops,sizeof ops));
    ag_cmd_drop(plan);
    assert(!asys_release(region,&view,AS_HOST,0) && !asdev_finish(d,message.ticket,1,99));
    assert(asdev_pending(d)==AV_DONE_BIT && !asdev_close(d));
    assert(!asys_region_close(region) && !ag_pool_retire(pool,lease) && !ag_pool_destroy(pool));
}

int main(void) {
    assert(asys_abi()==ASYS_ABI && asys_region_abi()==1 && asys_blocks_abi()==1);
    assert(asys_vector_abi()==1 && adx_abi()==1 && avp_abi()==AVP_ABI && ap_abi()==AP_ABI);
    assert(!windows_devices() && !windows_queue());
    event_delivery();
    shared_commands();
    APTransport transport={0};
    assert(ap_socket_transport(&transport,AP_UNIX,0)==AP_UNSUPPORTED);
    assert(ap_socket_transport(&transport,AP_TCP,0)==AP_UNSUPPORTED);
    assert(ap_socket_transport(&transport,AP_VSOCK,0)==AP_UNSUPPORTED);
    puts("{\"windows_client\":\"passed\",\"event\":\"auto-reset\",\"posix_sockets\":\"unsupported\"}");
    return 0;
}
