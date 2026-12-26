/* Wire vectors are produced independently of the implementation. */
#include "queue_fixture.h"

static AQRequest take(Fixture *f) {
    AQRequest r;
    uint32_t n;
    OK(aq_take(f->q, OWNER, &r, 1, &n));
    assert(n==1 && r.ticket!=0);
    return r;
}
static unsigned finish(Fixture *f, AQRequest r, uint32_t len) {
    AQDone d = {r.ticket, len, 0};
    uint32_t irq;
    OK(aq_complete(f->q, OWNER, &d, 1, &irq));
    return irq;
}
static void refuse(Fixture *f, int error) {
    AQStats a,b;
    AQRequest r;
    uint32_t n;
    OK(aq_stats(f->q, OWNER, &a));
    assert(aq_take(f->q, OWNER, &r, 1, &n)==error && n==0);
    OK(aq_stats(f->q, OWNER, &b));
    assert(a.available_cursor==b.available_cursor && a.used_cursor==b.used_cursor);
    assert(a.slots==b.slots && a.active==b.active);
}
static void sizes(void) {
    assert(aq_abi()==1 && (aq_capabilities()&127)==127 && (aq_capabilities()&AQ_CAP_WRITE_U64));
    AQLayout l;
    OK(aq_layout(AQ_SPLIT, 32768, AQ_EVENT_IDX, &l));
    assert(l.descriptor_bytes==524288 && l.driver_bytes==65542 && l.device_bytes==262150);
    assert((l.driver_offset|l.device_offset|l.payload_offset)%128==0);
    assert(aq_layout(AQ_SPLIT, 3, 0, &l)==AQ_INVALID);
    assert(aq_layout(AQ_PACKED, 0, 0, &l)==AQ_INVALID);
    assert(aq_layout(AQ_PACKED, 32769, 0, &l)==AQ_INVALID);
    assert(aq_layout(AQ_PACKED, 3, 4, &l)==AQ_INVALID);
    OK(aq_layout(AQ_PACKED, 3, 3, &l));
    assert(l.descriptor_bytes==48 && l.driver_bytes==4 && l.device_bytes==4);
    Fixture f;
    start(&f, 8, AQ_SPLIT, 3, 0);
    AQConfig c=f.c;
    AQQueue *bad;
    c.device=c.driver;
    assert(aq_open(&c,&bad)==AQ_GPA && !bad);
    c=f.c;c.descriptors++;
    assert(aq_open(&c,&bad)==AQ_INVALID);
    c=f.c;c.payload=c.device;
    assert(aq_open(&c,&bad)==AQ_GPA);
    c=f.c;c.guest=UINT64_MAX-128;
    assert(aq_open(&c,&bad)==AQ_INVALID);
    c=f.c;c.bytes--;
    assert(aq_open(&c,&bad)==AQ_GPA);
    c=f.c;c.segment_slots=2;
    assert(aq_open(&c,&bad)==AQ_INVALID);
    assert(aq_close(f.q, OWNER-1)==AQ_OWNER);
    OK(aq_close(f.q, OWNER));
}

static void split(void) {
    Fixture f;
    start(&f,8,AQ_SPLIT,AQ_INDIRECT|AQ_EVENT_IDX,0);
    uint64_t a=f.c.payload;
    uint8_t *table=f.payload+257; /* deliberately unaligned */
    wire(f.ram+5*16,a,3,AQ_NEXT,2);
    wire(f.ram+2*16,a+257,48,AQ_TABLE|AQ_WRITE,0);
    wire(table,a+8,2,AQ_NEXT,2);
    wire(table+32,a+12,4,AQ_NEXT|AQ_WRITE,1);
    wire(table+16,a+28,3,AQ_WRITE,0);
    memcpy(f.payload,"abc",3);memcpy(f.payload+8,"de",2);
    offer(&f,0,5);
    uint32_t ready;
    OK(aq_arm(f.q,OWNER,2,&ready));
    assert(ready==1 && get16(f.device+4+64)==1);
    AQRequest r=take(&f);
    assert(r.readable==5 && r.writable==7 && r.count==4 && r.slots==2 && r.id==5);
    assert(aq_close(f.q,OWNER)==AQ_BUSY && aq_reset(f.q,OWNER,3)==AQ_BUSY);
    /* A later peer mutation cannot change the snapshotted address or length. */
    memset(table,0xff,48);
    memset(f.ram+5*16,0xff,16);
    AQSegment seg;
    OK(aq_segment(f.q,OWNER,r.ticket,2,&seg));
    assert(seg.writable==1 && seg.guest==a+12 && seg.bytes==4);
    char buf[8]={0};
    OK(aq_read(f.q,OWNER,r.ticket,1,buf,4));
    assert(!memcmp(buf,"bcde",4));
    assert(aq_read(f.q,OWNER,r.ticket,1,buf,5)==AQ_LENGTH);
    assert(aq_read(f.q,OWNER,r.ticket,0,f.ram,4)==AQ_INVALID);
    assert(aq_write(f.q,OWNER,r.ticket,2,"hi",2)==AQ_LENGTH);
    OK(aq_write(f.q,OWNER,r.ticket,0,"123",3));
    OK(aq_write(f.q,OWNER,r.ticket,2,"34567",5));
    assert(!memcmp(f.payload+12,"1234",4) && !memcmp(f.payload+28,"567",3));
    AQDone d={r.ticket,8,0};
    assert(aq_complete(f.q,OWNER,&d,1,&ready)==AQ_LENGTH && get16(f.device+2)==0);
    put16(f.driver+4+16,1);
    assert(finish(&f,r,7)==0);
    assert(get16(f.device+2)==1 && get32(f.device+4)==5 && get32(f.device+8)==7);
    assert(aq_read(f.q,OWNER,r.ticket,0,buf,1)==AQ_STALE);
    assert(aq_complete(f.q,OWNER,&d,1,&ready)==AQ_STALE);
    OK(aq_handoff(f.q,OWNER,9));
    AQStats s;
    assert(aq_stats(f.q,OWNER,&s)==AQ_OWNER);
    OK(aq_stats(f.q,9,&s));
    assert(s.available_cursor==1 && s.used_cursor==1 && !s.active);
    memset(f.ram,0,sizeof(f.ram));
    OK(aq_reset(f.q,9,OWNER));
    wire(f.ram,a,1,0,0);offer(&f,0,0);
    AQRequest next=take(&f);
    assert(next.ticket!=r.ticket && finish(&f,next,0)==1);
    OK(aq_arm(f.q,OWNER,0,&ready));
    assert(!ready && get16(f.device+4+64)==0);
    OK(aq_close(f.q,OWNER));
}

static void packed(void) {
    Fixture f;
    start(&f,5,AQ_PACKED,3,0);
    uint64_t a=f.c.payload;
    wire(f.ram,a,2,9,AQ_AVAIL|AQ_NEXT);
    wire(f.ram+16,a+8,3,0xef47,AQ_AVAIL|AQ_WRITE);
    wire(f.ram+32,a+64,32,1234,AQ_AVAIL|AQ_TABLE);
    wire(f.payload+64,a,2,0,0);
    wire(f.payload+80,a+16,2,0,AQ_WRITE);
    wire(f.ram+48,a+40,1,71,AQ_AVAIL);
    AQRequest r[4];
    uint32_t n,irq;
    assert(aq_take(f.q,OWNER,r,4,&n)==AQ_EMPTY && n==3);
    assert(r[0].id==0xef47 && r[0].slots==2 && r[1].id==1234 && r[1].count==2);
    OK(aq_write(f.q,OWNER,r[0].ticket,0,"abc",3));
    OK(aq_write(f.q,OWNER,r[1].ticket,0,"xy",2));
    AQDone d[]={{r[1].ticket,2,0},{r[0].ticket,3,0},{r[1].ticket,2,0}};
    assert(aq_complete(f.q,OWNER,d,3,&irq)==AQ_STALE && get16(f.ram+14)==(AQ_AVAIL|AQ_NEXT));
    d[2]=(AQDone){r[2].ticket,0,0};
    put32(f.driver,(AQ_DESC<<16)|0x8002);
    OK(aq_complete(f.q,OWNER,d,3,&irq));
    assert(irq && get16(f.ram+12)==1234 && get32(f.ram+8)==2);
    assert(get16(f.ram+14)==(AQ_AVAIL|AQ_USED|AQ_WRITE));
    assert(get16(f.ram+28)==0xef47 && get16(f.ram+60)==71);
    assert(get16(f.ram+46)==(AQ_AVAIL|AQ_TABLE)); /* skipped */
    OK(aq_arm(f.q,OWNER,2,&n));
    assert(!n && get32(f.device)==(AQ_DESC<<16));
    wire(f.ram+64,a,4,1,AQ_AVAIL|AQ_NEXT);
    refuse(&f,AQ_CHAIN);
    wire(f.ram,a+4,4,77,AQ_USED);
    OK(aq_arm(f.q,OWNER,1,&n));
    assert(n && get32(f.device)==((AQ_DESC<<16)|0x8004));
    AQRequest cross=take(&f);
    assert(cross.id==77 && cross.head==4 && cross.readable==8);
    put32(f.driver,AQ_DESC<<16);
    assert(finish(&f,cross,0)==1 && get16(f.ram+76)==77);
    wire(f.ram+16,a,1,8,AQ_USED);
    put32(f.driver,(AQ_DESC<<16)|0x8001);
    assert(finish(&f,take(&f),0)==0 && get16(f.ram+30)==0);
    OK(aq_arm(f.q,OWNER,0,&n));
    assert(get32(f.device)==(AQ_DISABLE<<16));
    OK(aq_close(f.q,OWNER));
}

static void bad_chains(void) {
    Fixture f;
    start(&f,4,AQ_SPLIT,AQ_INDIRECT,4);
    uint64_t a=f.c.payload;
    uint32_t n;
    OK(aq_arm(f.q,OWNER,0,&n));
    assert(!n && get16(f.device)==1);
    OK(aq_arm(f.q,OWNER,1,&n));
    assert(!n && !get16(f.device));
    offer(&f,0,4);refuse(&f,AQ_CHAIN);
    offer(&f,0,0);
    wire(f.ram,UINT64_MAX-1,4,0,0);refuse(&f,AQ_GPA);
    wire(f.ram,f.c.driver,4,AQ_WRITE,0);refuse(&f,AQ_GPA);
    wire(f.ram,a,4,AQ_NEXT,0);refuse(&f,AQ_CHAIN);
    wire(f.ram,a,4,AQ_NEXT,4);refuse(&f,AQ_CHAIN);
    wire(f.ram,a,4,AQ_NEXT|AQ_WRITE,1);
    wire(f.ram+16,a+5,4,0,0);refuse(&f,AQ_ORDER);
    wire(f.ram,a,32,AQ_NEXT|AQ_TABLE,1);refuse(&f,AQ_CHAIN);
    wire(f.ram,a,31,AQ_TABLE,0);refuse(&f,AQ_CHAIN);
    wire(f.ram,a,32,AQ_TABLE,0);
    wire(f.payload,a,32,AQ_TABLE,0);refuse(&f,AQ_CHAIN);
    wire(f.payload,a+64,1,AQ_NEXT,0);refuse(&f,AQ_CHAIN);
    wire(f.payload,a+64,1,AQ_NEXT,1);
    wire(f.payload+16,a+65,1,AQ_NEXT,2);refuse(&f,AQ_CHAIN);
    wire(f.payload+16,a+65,1,AQ_WRITE,0);
    put16(f.driver+2,5);refuse(&f,AQ_CHAIN);
    offer(&f,1,0);
    AQRequest r[2];
    assert(aq_take(f.q,OWNER,r,2,&n)==AQ_CHAIN && n==1);
    wire(f.ram+16,a+128,48,AQ_TABLE,0);
    for (unsigned k=0;k<3;++k) wire(f.payload+128+16*k,a+64,1,k<2?AQ_NEXT:0,k+1);
    offer(&f,1,1);refuse(&f,AQ_FULL); /* bounded segment pool */
    put16(f.driver,1);
    assert(!finish(&f,r[0],0));
    assert(!finish(&f,take(&f),0));
    OK(aq_close(f.q,OWNER));

    start(&f,3,AQ_PACKED,AQ_INDIRECT,0);
    a=f.c.payload;
    wire(f.ram,a,16,0,AQ_AVAIL|AQ_NEXT|AQ_TABLE);refuse(&f,AQ_CHAIN);
    wire(f.ram,a,16,0,AQ_AVAIL|AQ_NEXT);
    wire(f.ram+16,a,16,2,AQ_AVAIL|AQ_TABLE);refuse(&f,AQ_CHAIN);
    wire(f.ram,a,32,0,AQ_AVAIL|AQ_TABLE);
    wire(f.payload,a+80,4,0,AQ_WRITE);
    wire(f.payload+16,a+88,4,0,0);refuse(&f,AQ_ORDER);
    wire(f.payload+16,BASE-4,4,0,AQ_WRITE);refuse(&f,AQ_GPA);
    OK(aq_close(f.q,OWNER));

    start(&f,1,AQ_PACKED,0,0);
    wire(f.ram,f.c.payload,16,0,AQ_AVAIL|AQ_TABLE);refuse(&f,AQ_CHAIN);
    wire(f.ram,f.c.payload,1,0,AQ_AVAIL);
    r[0]=take(&f);refuse(&f,AQ_FULL);
    put32(f.driver,AQ_DISABLE<<16);
    assert(!finish(&f,r[0],0));
    OK(aq_close(f.q,OWNER));
}
static void fixed(unsigned format) {
    Fixture f;
    start(&f,4,format,AQ_EVENT_IDX,0);
    uint64_t out[4];
    uint64_t a=f.c.payload;
    uint32_t n,irq;
    uint64_t data[]={UINT64_MAX,0xabae0897};
    memcpy(f.payload+1,data,sizeof(data));
    int packed=format==AQ_PACKED;
    wire(f.ram,a+1,8,0,packed?AQ_AVAIL:0);
    wire(f.ram+16,a+9,8,packed?1:AQ_WRITE,packed?AQ_AVAIL|AQ_WRITE:0);
    wire(f.ram+32,UINT64_MAX-1,8,packed?2:0,packed?AQ_AVAIL:0);
    if (!packed) for (int j=0;j<3;j++) offer(&f,j,j);
    assert(aq_pull_u64(f.q,OWNER,out,4,&n,&irq)==AQ_VARIANT);
    assert(n==1 && irq && out[0]==data[0]);
    AQRequest other=take(&f);
    assert(other.id==1 && aq_pull_u64(f.q,OWNER,out,1,&n,&irq)==AQ_BUSY);
    finish(&f,other,0);
    assert(aq_pull_u64(f.q,OWNER,out,2,&n,&irq)==AQ_GPA && !n && !irq);
    wire(f.ram+32,a+9,8,packed?2:0,packed?AQ_AVAIL:0);
    assert(aq_pull_u64(f.q,OWNER,out,2,&n,&irq)==AQ_EMPTY && n==1 && out[0]==data[1]);
    if (!packed) {
        offer(&f,3,0);offer(&f,4,0);
        assert(aq_pull_u64(f.q,OWNER,out,2,&n,&irq)==AQ_CHAIN && n==1);
    }
    OK(aq_close(f.q,OWNER));
}
static void writable(unsigned format) {
    Fixture f;
    start(&f,4,format,AQ_EVENT_IDX,0);
    const uint8_t data[25]={0,3,0,4,0,1,2,3,4,8,7,6,5,4,3,2,1,42,43,44,45,46,47,48,49};
    uint64_t a=f.c.payload;
    uint32_t n,irq;
    int packed=format==AQ_PACKED;
    memset(f.payload,0x55,32);
    wire(f.ram,a+1,8,packed?91:AQ_WRITE,packed?AQ_AVAIL|AQ_WRITE:0);
    wire(f.ram+16,a+9,9,packed?92:AQ_WRITE,packed?AQ_AVAIL|AQ_WRITE:0);
    wire(f.ram+32,a+17,8,packed?93:AQ_WRITE,packed?AQ_AVAIL|AQ_WRITE:0);
    if (!packed) for (int j=0;j<3;j++) offer(&f,j,j);
    assert(aq_write_u64(f.q,0,data+1,3,&n,&irq)==AQ_OWNER && !n && !irq);
    assert(aq_write_u64(f.q,OWNER,data+1,5,&n,&irq)==AQ_INVALID && !n && !irq);
    assert(aq_write_u64(f.q,OWNER,data+1,3,&n,&irq)==AQ_VARIANT);
    assert(n==1 && irq && !memcmp(f.payload+1,data+1,8) && f.payload[0]==0x55);
    for (unsigned j=9;j<32;j++) assert(f.payload[j]==0x55);
    if (packed) assert(get16(f.ram+12)==91 && get16(f.ram+14)==(AQ_AVAIL|AQ_USED|AQ_WRITE) &&
                       get32(f.ram+8)==8 && get16(f.ram+30)==(AQ_AVAIL|AQ_WRITE));
    else assert(get16(f.device+2)==1 && get32(f.device+4)==0 && get32(f.device+8)==8);
    AQRequest other=take(&f);
    assert(other.writable==9 && aq_write_u64(f.q,OWNER,data+9,1,&n,&irq)==AQ_BUSY && !n && !irq);
    OK(aq_write(f.q,OWNER,other.ticket,0,data+9,8));
    finish(&f,other,8);
    wire(f.ram+32,UINT64_MAX-1,8,packed?93:AQ_WRITE,packed?AQ_AVAIL|AQ_WRITE:0);
    assert(aq_write_u64(f.q,OWNER,data+17,1,&n,&irq)==AQ_GPA && !n && !irq);
    wire(f.ram+32,a+17,8,packed?93:0,packed?AQ_AVAIL:0);
    assert(aq_write_u64(f.q,OWNER,data+17,1,&n,&irq)==AQ_VARIANT && !n && !irq);
    wire(f.ram+32,a+17,8,packed?93:AQ_WRITE,packed?AQ_AVAIL|AQ_WRITE:0);
    if (packed) put32(f.driver,AQ_DISABLE<<16);
    assert(aq_write_u64(f.q,OWNER,data+17,2,&n,&irq)==AQ_EMPTY && n==1 && !irq);
    assert(!memcmp(f.payload+1,data+1,24) && f.payload[25]==0x55);
    AQStats stats;
    OK(aq_stats(f.q,OWNER,&stats));
    assert(stats.completed==3 && !stats.active && stats.taken==3 && stats.rejected==1);
    OK(aq_close(f.q,OWNER));
}
static void split_word_window(void) {
    Fixture f;
    start(&f,128,AQ_SPLIT,AQ_EVENT_IDX,0);
    uint8_t data[1025]={0};
    for (unsigned i=0;i<128;i++) {
        wire(f.ram+16*i,f.c.payload+1+8*i,8,AQ_WRITE,0xabcd); /* ignored next */
        put16(f.driver+4+2*i,i);
        put32(data+1+8*i,i+1);
    }
    uint32_t n,irq;
    for (unsigned at=0;at<65528;) {
        unsigned count=at==65408?120:128;
        put16(f.driver+4+256,at+count-1);
        at+=count;
        put16(f.driver+2,at);
        OK(aq_write_u64(f.q,OWNER,data+1,count,&n,&irq));
        assert(n==count && irq);
    }
    /* At slot 120, IDs 55 and 56 straddle the bitmap boundary.
     * A duplicate in the overflow list must not be delivered twice. */
    const uint16_t ids[]={120,55,56,0,56,1,56,65,3,4};
    for (unsigned i=0;i<10;i++) offer(&f,65528+i,ids[i]);
    put16(f.driver+4+256,65531);
    assert(aq_write_u64(f.q,OWNER,data+1,10,&n,&irq)==AQ_CHAIN && n==4 && irq);
    assert(get16(f.device+2)==65532 && get32(f.payload+1+56*8)==3);
    /* At slot 124, ID 56 now belongs to the window. */
    put16(f.driver+4+256,65534);
    assert(aq_write_u64(f.q,OWNER,data+33,6,&n,&irq)==AQ_CHAIN && n==2 && !irq);
    assert(get16(f.device+2)==65534 && get32(f.payload+1+56*8)==5);
    put16(f.driver+4+256,0);
    wire(f.ram+4*16,f.c.payload-1,8,AQ_WRITE,0);
    assert(aq_write_u64(f.q,OWNER,data+49,4,&n,&irq)==AQ_GPA && n==3 && irq);
    assert(get16(f.device+2)==1 && get32(f.payload+1+56*8)==7);
    assert(get32(f.device+4+127*8)==65 && get32(f.device+4)==3);
    wire(f.ram+4*16,f.c.payload+33,8,AQ_WRITE,0);
    OK(aq_write_u64(f.q,OWNER,data+73,1,&n,&irq));
    assert(n==1 && !irq && get32(f.payload+33)==10);
    AQStats stats;
    OK(aq_stats(f.q,OWNER,&stats));
    assert(!stats.active && !stats.slots && stats.taken==65538 && stats.completed==65538 &&
           stats.rejected==3 && stats.available_cursor==2 && stats.used_cursor==2);
    OK(aq_close(f.q,OWNER));
}
int main(void) {
    sizes();split();packed();bad_chains();fixed(AQ_SPLIT);fixed(AQ_PACKED);
    writable(AQ_SPLIT);writable(AQ_PACKED);split_word_window();
    puts("queue wire, indirect, scatter/gather, reset, out-of-order, rollback and bounds passed");
    return 0;
}
