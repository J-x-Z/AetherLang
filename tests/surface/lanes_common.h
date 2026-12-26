#ifndef LANES_COMMON_H
#define LANES_COMMON_H
#define _POSIX_C_SOURCE 200809L
#define _DARWIN_C_SOURCE
#include "control/transport.h"
#include "input/protocol.h"
#include "acommit.h"
#include "adelta.h"
#include "ainput.h"
#include <assert.h>
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#ifdef NDEBUG
#error Enable assertions
#endif

enum { WIDTH=64, HEIGHT=32, WORDS=WIDTH*HEIGHT, BLOCK=16, INPUTS=2, MAX_FRAMES=512 };
#define SESSION UINT64_C(0x12345678900)
#define OBJECT UINT64_C(0x100000009)
#define SURFACE 17u

typedef struct { int fd; uint64_t tx,rx; } Port;
typedef struct {
    Port ctrl,pixels,input;
    ATransport *transport;
    at_surface_tx sender;
    APProfile profile,guest;
    uint8_t frame[1152];
} Lanes;
static uint64_t now_ns(void) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_MONOTONIC,&t));
    return UINT64_C(1000000000)*t.tv_sec+t.tv_nsec;
}
static void put(Port *p,const uint8_t *src,size_t n) {
    while (n) {
        ssize_t k=write(p->fd,src,n);
        if (k<0 && errno==EINTR) continue;
        assert(k>0);p->tx+=k;src+=k;n-=(size_t)k;
    }
}
static void get(Port *p,uint8_t *dst,size_t n) {
    while (n) {
        ssize_t k=read(p->fd,dst,n);
        if (k<0 && errno==EINTR) continue;
        assert(k>0);p->rx+=k;dst+=k;n-=(size_t)k;
    }
}
static uint32_t read_apr(Port *p,uint8_t *dst,uint32_t capacity) {
    APReader r;
    assert(!ap_reader_init(&r,dst,capacity));
    while (r.status==AP_MORE) {
        uint32_t n=r.target-r.used,consumed=0;
        uint8_t *pos=r.data+r.used;
        assert(n && r.target<=capacity);
        get(p,pos,n);
        assert(ap_feed(&r,pos,n,&consumed)>=0 && consumed==n);
    }
    assert(r.status==AP_OK);
    return r.used;
}
static int32_t virtio_send(void *user,uint32_t mode,const uint8_t *frame,uint32_t n) {
    APFrame h;
    assert(mode==ATR_STAGE && !ap_inspect(frame,n,&h));
    put(user,frame,n);
    return ATR_OK;
}
static void bind_lanes(Lanes *l) {
    ATransportOffer offer={ATR_BIT(ATR_VIRTIO),ATR_BIT(ATR_STAGE),ATR_BIT(ATR_BUFFER),0};
    ATransportChannel channel={ATR_VIRTIO,offer.modes,offer.kinds,0,&l->ctrl,virtio_send};
    assert(atr_abi()==1 && adelta_abi()==1 && asc_abi()==1 && ap_abi()==1);
    assert(!atr_open(1,&l->transport) && !atr_bind(l->transport,&channel));
    l->profile=ap_surface_profile();
    l->guest=ap_guest_profile();
    assert(!at_surface_init(&l->sender,l->transport,1,&l->profile,&offer,&offer,l->frame,sizeof l->frame));
}
static void close_lanes(Lanes *l,unsigned frames) {
    ATransportStats stats;
    assert(!atr_stats(l->transport,&stats) && stats.sent==frames && stats.wire_bytes==l->ctrl.tx);
    assert(!atr_close(l->transport));
    close(l->ctrl.fd);close(l->pixels.fd);close(l->input.fd);
}
static void totals(Lanes *l,unsigned frames) {
    printf("{\"frames\":%u,\"ctrl_tx\":%" PRIu64 ",\"ctrl_rx\":%" PRIu64
           ",\"pixels_tx\":%" PRIu64 ",\"pixels_rx\":%" PRIu64
           ",\"input_tx\":%" PRIu64 ",\"input_rx\":%" PRIu64 "}\n",
           frames,l->ctrl.tx,l->ctrl.rx,l->pixels.tx,l->pixels.rx,l->input.tx,l->input.rx);
}
static unsigned generation(unsigned i) {return 1+(i-1)/BLOCK;}
static int first(unsigned i) {return i%BLOCK==1;}
static int changed(unsigned i) {return !first(i) && i%4!=0;}
static uint32_t sample(unsigned stamp,unsigned index) {
    return 0xff000000u|((stamp*0x1009u+index*0x21u)&0xffffffu);
}
static ADelta *new_delta(unsigned i,unsigned role) {
    ADeltaConfig cfg={SESSION,OBJECT,generation(i),1024*1024,WIDTH,HEIGHT,16,ADELTA_EDITOR,0,0,role,1};
    ADelta *delta=NULL;
    assert(!adelta_new(&cfg,&delta));
    return delta;
}
static void send_input(Lanes *l,const ap_guest_msg_input_event *event,uint64_t sequence) {
    uint8_t frame[256];
    uint32_t bytes;
    APMeta meta={.sequence=sequence};
    assert(!ap_guest_encode_input_event(&l->guest,&meta,event,NULL,0,frame,sizeof frame,&bytes));
    put(&l->input,frame,bytes);
}
static ap_guest_msg_input_event next_input(Lanes *l,unsigned i,unsigned sequence) {
    uint8_t frame[256];
    uint32_t n=read_apr(&l->input,frame,sizeof frame);
    APFrame h;
    ap_guest_msg_input_event e;
    assert(!ap_guest_decode_input_event(&l->guest,frame,n,&e,&h));
    assert(h.meta.sequence==sequence && e.f_action==AIN_MOTION && e.f_window==ap_handle(SURFACE,generation(i)));
    return e;
}
#endif
