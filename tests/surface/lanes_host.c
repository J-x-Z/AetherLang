/* Host verifier. Only release a frame after validating all pixels and
 * receiving two independent input round trips during its ACK hold. */
#include "lanes_common.h"

static void verify(const ADeltaView *v,unsigned i) {
    unsigned base=1+(generation(i)-1)*BLOCK;
    unsigned active=i-(i%4==0);
    assert(v->pitch>=WIDTH && v->words>=v->offset+(HEIGHT-1)*v->pitch+WIDTH);
    for (unsigned y=0;y<HEIGHT;y++) for (unsigned x=0;x<WIDTH;x++) {
        unsigned stamp=x>=8 && x<12 && y>=8 && y<12?active:base;
        assert(v->pixels[v->offset+y*v->pitch+x]==sample(stamp,y*WIDTH+x));
    }
}
static uint32_t word(const uint8_t *src) {
    uint32_t n;
    memcpy(&n,src,sizeof n);
    return n;
}
static uint64_t input(Lanes *l,unsigned i,unsigned seq) {
    ap_guest_msg_input_event e={.f_window=ap_handle(SURFACE,generation(i)),.f_action=AIN_MOTION,
                                .f_x=(int32_t)(seq%WIDTH),.f_y=(int32_t)((3*seq)%HEIGHT)};
    e.f_time_ns=now_ns();
    send_input(l,&e,seq);
    ap_guest_msg_input_event reply=next_input(l,i,seq);
    uint64_t elapsed=now_ns()-e.f_time_ns;
    assert(reply.f_time_ns==e.f_time_ns && reply.f_x==e.f_x && reply.f_y==e.f_y);
    return elapsed;
}
int main(int argc,char **argv) {
    assert(argc==6);
    Lanes l={.ctrl.fd=atoi(argv[1]),.pixels.fd=atoi(argv[2]),.input.fd=atoi(argv[3])};
    unsigned frames=(unsigned)strtoul(argv[4],NULL,10);
    uint64_t delay=strtoul(argv[5],NULL,10)*UINT64_C(1000);
    assert(frames>=BLOCK && frames<=MAX_FRAMES && delay<=50000000);
    bind_lanes(&l);
    ASCChannel session={SESSION,0};
    ADelta *delta=NULL;
    uint8_t image[ADELTA_HEADER+WORDS*4],frame[1152];
    ADeltaPacket packet={image,0};
    unsigned stale=0;
    for (unsigned i=1;i<=frames;i++) {
        if (first(i)) {
            if (delta) adelta_drop(delta);
            delta=new_delta(i,ADELTA_RX);
            if (i>1) {
                assert(adelta_decode(delta,&packet,NULL,NULL)==ADELTA_STALE);
                stale++;
            }
        }
        /* ADL1 has a fixed 112-byte LE header. Use its packed size only
         * to bound the read. adelta_decode verifies all fields and bytes. */
        get(&l.pixels,image,ADELTA_HEADER);
        assert(!memcmp(image,"ADL1",4) && word(image+4)==ADELTA_HEADER);
        uint32_t payload=word(image+40);
        assert(payload<=WORDS*4);
        get(&l.pixels,image+ADELTA_HEADER,payload);
        packet.bytes=ADELTA_HEADER+payload;
        ADeltaStats stats;
        assert(!adelta_decode(delta,&packet,NULL,&stats));
        assert(stats.sequence==i && stats.wire_bytes==packet.bytes);
        assert(stats.mode==(first(i)?ADELTA_FULL:changed(i)?ADELTA_PATCH:ADELTA_REPEAT));
        ADeltaView view;
        assert(!adelta_view(delta,&view));
        verify(&view,i);

        uint32_t bytes=read_apr(&l.ctrl,frame,sizeof frame);
        APFrame header;
        ap_surface_msg_commit message;
        assert(!ap_surface_decode_commit(&l.profile,frame,bytes,&message,&header));
        ASCCommit commit;
        ASCReceipt receipt;
        assert(!asc_prepare(&session,header.fixed,header.fixed_bytes+header.tail_bytes,&commit,&receipt));
        assert(commit.serial==i && commit.session==SESSION && commit.buffer_id==OBJECT &&
               commit.surface_id==SURFACE && commit.generation==generation(i) &&
               commit.buffer_generation==generation(i) && commit.pixel_width==WIDTH &&
               commit.pixel_height==HEIGHT && commit.scale_120==120 && commit.damage_count==(unsigned)changed(i));
        if (changed(i)) assert(commit.damage[0].x==8 && commit.damage[0].y==8 &&
                               commit.damage[0].width==4 && commit.damage[0].height==4);
        assert(!asc_finish(&session,&receipt) && asc_finish(&session,&receipt)==ASC_ORDER);
        assert(asc_prepare(&session,header.fixed,header.fixed_bytes+header.tail_bytes,&commit,&receipt)==ASC_ORDER);
        assert(session.last==i);

        uint64_t start=now_ns();
        uint64_t a=input(&l,i,2*i-1),b=input(&l,i,2*i);
        uint64_t spent=now_ns()-start;
        if (spent<delay) {
            struct timespec nap={0,(long)(delay-spent)};
            while (nanosleep(&nap,&nap)) assert(errno==EINTR);
        }
        uint64_t hold=now_ns()-start;
        APMeta meta={0};
        ap_surface_msg_release ack={SESSION,i,i,OBJECT,generation(i),1,i};
        assert(!at_surface_send_release(&l.sender,&meta,&ack));
        assert(l.sender.plan.path==ATR_VIRTIO && l.sender.plan.count==1);
        printf("{\"serial\":%u,\"generation\":%u,\"mode\":%u,\"adl1\":%" PRIu64
               ",\"apr1\":%u,\"input_rtt_ns\":[%" PRIu64 ",%" PRIu64 "],\"hold_ns\":%" PRIu64 "}\n",
               i,generation(i),stats.mode,packet.bytes,bytes,a,b,hold);
    }
    assert(stale==generation(frames)-1);
    adelta_drop(delta);
    close_lanes(&l,frames);
    totals(&l,frames);
    return 0;
}
