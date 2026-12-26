#ifndef TESTS_SYSTEMS_QUEUE_FIXTURE_H
#define TESTS_SYSTEMS_QUEUE_FIXTURE_H
#include "asys_queue.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#ifdef NDEBUG
#error queue fixtures require active assertions
#endif
#define OWNER UINT64_C(0x100000002)
#define BASE UINT64_C(0x3fff000000)
#define OK(expr) assert((expr)==AQ_OK)
typedef struct {
    _Alignas(128) uint8_t ram[16384];
    uint8_t *driver, *device, *payload;
    AQConfig c;
    AQQueue *q;
} Fixture;

static inline void start(Fixture *f, uint32_t size, uint32_t format, uint32_t features, uint32_t slots) {
    memset(f, 0, sizeof(*f));
    AQLayout l;
    OK(aq_layout(format, size, features, &l));
    assert(l.payload_offset < sizeof(f->ram));
    f->driver = f->ram+l.driver_offset;
    f->device = f->ram+l.device_offset;
    f->payload = f->ram+l.payload_offset;
    f->c = (AQConfig){f->ram, BASE, sizeof(f->ram), BASE, BASE+l.driver_offset, BASE+l.device_offset,
                      BASE+l.payload_offset, sizeof(f->ram)-l.payload_offset, OWNER, size, format, features, slots};
    OK(aq_open(&f->c, &f->q));
}

static inline uint16_t get16(const void *p) {uint16_t v; memcpy(&v,p,2); return v;}
static inline uint32_t get32(const void *p) {uint32_t v; memcpy(&v,p,4); return v;}
static inline void put16(void *p, uint16_t v) { memcpy(p,&v,2); }
static inline void put32(void *p, uint32_t v) { memcpy(p,&v,4); }
static inline void wire(uint8_t *p, uint64_t gpa, uint32_t len, uint16_t lo, uint16_t hi) {
    memcpy(p,&gpa,8);
    put32(p+8,len); put16(p+12,lo); put16(p+14,hi);
}
static inline void offer(Fixture *f, uint16_t index, uint16_t head) {
    put16(f->driver+4+2*(index&(f->c.size-1)),head);
    put16(f->driver+2,index+1);
}
#endif
