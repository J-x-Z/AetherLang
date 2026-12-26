/* Linux guest. One submitted image at a time. Keep pumping input until the
 * independently generated release event permits advancing ADL1 history. */
#include "lanes_common.h"
#include "input.generated.h"
#include <fcntl.h>
#include <poll.h>

static void deliver(void *user,const AINPacket *packets,uint32_t n) {
    assert(n==1 && packets->sources==1 && packets->event.kind==AIN_MOTION);
    *(AINEvent *)user=packets->event;
}
static void pump(Lanes *l,AINQueue *q,unsigned i) {
    const ain_demo_handlers sinks={deliver,deliver,deliver,deliver,deliver,deliver,deliver};
    unsigned sent=0;
    for (;;) {
        struct pollfd fds[]={{l->ctrl.fd,POLLIN,0},{l->input.fd,POLLIN,0}};
        int rc;
        do {rc=poll(fds,2,10000);} while (rc<0 && errno==EINTR);
        assert(rc>0 && !(fds[0].revents&~POLLIN) && !(fds[1].revents&~POLLIN));
        if (fds[0].revents&POLLIN) {
            assert(sent==INPUTS);
            uint8_t data[256];
            uint32_t n=read_apr(&l->ctrl,data,sizeof data);
            APFrame h;
            ap_surface_msg_release ack;
            assert(!ap_surface_decode_release(&l->profile,data,n,&ack,&h));
            assert(ack.f_session==SESSION && ack.f_serial==i && ack.f_commit_serial==i &&
                   ack.f_buffer_id==OBJECT && ack.f_buffer_generation==generation(i) &&
                   ack.f_fence_slot==1 && ack.f_timeline_value==i);
            return;
        }
        assert((fds[1].revents&POLLIN) && sent<INPUTS);
        unsigned sequence=(i-1)*INPUTS+(++sent);
        ap_guest_msg_input_event event=next_input(l,i,sequence);
        AINEvent input={.kind=event.f_action,.phase=AIN_UPDATE,.surface=SURFACE,
                        .generation=generation(i),.time_ns=event.f_time_ns,.x=event.f_x,.y=event.f_y};
        AINEvent applied={0};
        AINPacket packet;
        AINBatch batch;
        uint32_t accepted=0;
        assert(!ain_push(q,&input,1,&accepted) && accepted==1);
        assert(!ain_demo_dispatch(q,1,&packet,1,&sinks,&applied,&batch));
        assert(batch.consumed==1 && batch.packets==1 && applied.surface==SURFACE &&
               applied.generation==generation(i) && applied.time_ns==event.f_time_ns);
        event.f_x=(int32_t)applied.x; event.f_y=(int32_t)applied.y;
        send_input(l,&event,sequence);
    }
}
int main(int argc,char **argv) {
    assert(argc==2);
    unsigned frames=(unsigned)strtoul(argv[1],NULL,10);
    assert(frames>=BLOCK && frames<=MAX_FRAMES);
    Lanes l={0};
    l.ctrl.fd=open("/dev/vport0p1",O_RDWR);
    l.pixels.fd=open("/dev/vport0p2",O_RDWR);
    l.input.fd=open("/dev/vport0p3",O_RDWR);
    assert(l.ctrl.fd>=0 && l.pixels.fd>=0 && l.input.fd>=0);
    bind_lanes(&l);
    AINQueue *q=ain_new(8,AIN_SERIAL);
    assert(q && ain_abi()==1);
    ADelta *delta=NULL;
    uint32_t image[WORDS];
    ADeltaView view={image,WORDS,0,0,0,WIDTH};
    uint64_t elapsed[MAX_FRAMES];
    for (unsigned i=1;i<=frames;i++) {
        if (first(i)) {
            if (delta) adelta_drop(delta);
            delta=new_delta(i,ADELTA_TX);
            for (unsigned j=0;j<WORDS;j++) image[j]=sample(i,j);
        } else if (changed(i)) {
            for (unsigned y=8;y<12;y++) for (unsigned x=8;x<12;x++) image[y*WIDTH+x]=sample(i,y*WIDTH+x);
        }
        ADeltaFrame next={i,0,0},extra={i+1,0,0};
        ADeltaPacket packet,denied;
        assert(!adelta_encode(delta,&next,&view,NULL,0,&packet,NULL));
        uint64_t begin=now_ns();
        put(&l.pixels,packet.data,packet.bytes);
        ap_surface_msg_commit commit={SESSION,i,SURFACE,OBJECT,generation(i),generation(i),
            WIDTH,HEIGHT,WIDTH,HEIGHT,120,0,(unsigned)changed(i),first(i)?ASC_FULL:0};
        APMeta meta={0};
        uint8_t damage[16]={[0]=8,[4]=8,[8]=4,[12]=4};
        assert(!at_surface_send_commit(&l.sender,&meta,&commit,damage,changed(i)?16:0));
        assert(l.sender.plan.path==ATR_VIRTIO && l.sender.plan.count==1);
        assert(adelta_encode(delta,&extra,&view,NULL,0,&denied,NULL)==ADELTA_STATE);
        pump(&l,q,i);
        elapsed[i-1]=now_ns()-begin;
        assert(!adelta_finish(delta,i,1));
    }
    AINStats stats;
    assert(!ain_stats(q,&stats) && stats.consumed==frames*INPUTS && stats.packets==stats.consumed);
    assert(!ain_drop(q));
    adelta_drop(delta);
    close_lanes(&l,frames);
    totals(&l,frames);
    printf("{\"input_dispatches\":%" PRIu64 ",\"blocked_encodes\":%u,\"release_rtt_ns\":[",stats.consumed,frames);
    for (unsigned i=0;i<frames;i++) printf("%s%" PRIu64,i?",":"",elapsed[i]);
    puts("]}");
    return 0;
}
