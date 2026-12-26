/* Randomized wire model: absolute positions for both roles, unrelated IDs,
 * partial batches and variable chain lengths, complete in shuffled order. */
#include "queue_fixture.h"
#include <stdlib.h>

static uint32_t seed=0x719325bd;
static unsigned choose(unsigned n) {
    seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;
    return seed%n;
}
static unsigned phase(unsigned at,unsigned size) {return (at/size)%2==0;}
static unsigned offwrap(unsigned at,unsigned size) {return (phase(at,size)<<15)|(at%size);}
static unsigned slot(unsigned ordinal,unsigned size,int packed) {
    return packed ? ordinal%size : (ordinal*5+3)%size;
}
typedef struct { unsigned id, first, slots, in, bytes; } Packet;
static void test(int packed,unsigned iterations) {
    Fixture f;
    unsigned size=packed?13:16;
    start(&f,size,packed?AQ_PACKED:AQ_SPLIT,AQ_EVENT_IDX,0);
    unsigned step=0, issued=0, used=0, interrupts=0;
    for (unsigned epoch=0;epoch<iterations;epoch++) {
        Packet expected[16];
        AQRequest req[16];
        unsigned count=0,load=0;
        unsigned total=1+choose(size);
        unsigned after=1+choose(size);
        uint32_t ready;
        OK(aq_arm(f.q,OWNER,after,&ready));
        assert(!ready);
        if (packed) assert(get32(f.device)==((AQ_DESC<<16)|offwrap(step+after-1,size)));
        else assert(get16(f.device+4+8*size)==(uint16_t)(issued+after-1));
        while (load<total) {
            unsigned slots=1+choose(total-load);
            unsigned in=choose(slots+1);
            unsigned first=step+load;
            unsigned id=packed?choose(65536):slot(first,size,0);
            unsigned bytes=4*(slots-in);
            expected[count]=(Packet){id,first,slots,in,bytes};
            for (unsigned k=slots;k>0;k--) {
                unsigned i=first+k-1;
                unsigned index=slot(i,size,packed);
                unsigned flags=(k>in?AQ_WRITE:0)|(k<slots?AQ_NEXT:0);
                uint32_t word=i^0x52ac148c;
                put32(f.payload+4*index,k<=in?word:0);
                if (packed) flags|=phase(i,size)?AQ_AVAIL:AQ_USED;
                wire(f.ram+16*index,f.c.payload+4*index,4,packed?(k==slots?id:41):flags,
                     packed?flags:slot(i+1,size,0));
            }
            if (!packed) offer(&f,issued,id);
            count++;issued++;load+=slots;
        }
        step+=load;
        unsigned order[16];
        for (unsigned i=0;i<count;) {
            uint32_t n=1+choose(count-i),actual;
            OK(aq_take(f.q,OWNER,req+i,n,&actual));
            assert(n==actual);
            i+=n;
        }
        for (unsigned j=0;j<count;j++) {
            order[j]=j;
            Packet p=expected[j];
            assert(req[j].id==p.id && req[j].head==slot(p.first,size,packed));
            assert(req[j].count==p.slots && req[j].slots==p.slots);
            assert(req[j].readable==4*p.in && req[j].writable==p.bytes);
            uint32_t words[16];
            OK(aq_read(f.q,OWNER,req[j].ticket,0,words,p.in*4));
            for (unsigned i=0;i<p.in;i++) assert(words[i]==((p.first+i)^0x52ac148c));
            for (unsigned i=p.in;i<p.slots;i++) words[i-p.in]=(p.first+i)^0x471895bc;
            OK(aq_write(f.q,OWNER,req[j].ticket,0,words,p.bytes));
        }
        for (unsigned i=count;i>1;i--) {
            unsigned t=choose(i),v=order[t];
            order[t]=order[i-1];order[i-1]=v;
        }
        for (unsigned j=0;j<count;) {
            unsigned n=1+choose(count-j);
            AQDone d[16];
            for (unsigned k=0;k<n;k++) {
                unsigned pos=order[j+k];
                d[k]=(AQDone){req[pos].ticket,expected[pos].bytes,0};
            }
            unsigned delta=choose(size*2);
            if (packed) put32(f.driver,(AQ_DESC<<16)|offwrap(used+delta,size));
            else put16(f.driver+4+2*size,used+delta);
            uint32_t irq;
            OK(aq_complete(f.q,OWNER,d,n,&irq));
            unsigned old=used;
            for (unsigned k=0;k<n;k++) {
                Packet p=expected[order[j+k]];
                if (packed) {
                    uint8_t *v=f.ram+16*(used%size);
                    assert(get16(v+12)==p.id && get32(v+8)==p.bytes);
                    assert(get16(v+14)==((phase(used,size)?AQ_USED|AQ_AVAIL:0)|(p.bytes?AQ_WRITE:0)));
                    used+=p.slots;
                } else {
                    uint8_t *v=f.device+4+8*(used%size);
                    assert(get32(v)==p.id && get32(v+4)==p.bytes);
                    used++;
                }
                for (unsigned x=p.in;x<p.slots;x++)
                    assert(get32(f.payload+4*slot(p.first+x,size,packed))==((p.first+x)^0x471895bc));
            }
            assert(irq==(delta<used-old));
            interrupts+=irq;
            if (!packed) assert(get16(f.device+2)==(uint16_t)used);
            j+=n;
        }
        assert(used==(packed?step:issued));
    }
    AQStats stats;
    OK(aq_stats(f.q,OWNER,&stats));
    assert(!stats.active && !stats.slots && !stats.rejected);
    assert(stats.completed==issued && stats.interrupts==interrupts);
    OK(aq_close(f.q,OWNER));
    printf("random=%s batches=%u requests=%u descriptors=%u interrupts=%u\n",
           packed?"packed":"split",iterations,issued,step,interrupts);
}
int main(int argc,char **argv) {
    unsigned n=argc>1?(unsigned)atoi(argv[1]):32768;
    assert(n>0 && n<=1000000);
    test(0,n);test(1,n);
    return 0;
}
