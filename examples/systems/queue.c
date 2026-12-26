/* One split request and one packed request. The driver fixture and the device
 * run serially here. Concurrent drivers must release-publish the head. */
#include "asys_queue.h"
#include <stdio.h>
#include <string.h>

static void descriptor(unsigned char *p, uint64_t guest, uint16_t a, uint16_t b) {
    uint32_t bytes = 4;
    memcpy(p, &guest, 8);
    memcpy(p+8, &bytes, 4);
    memcpy(p+12, &a, 2);
    memcpy(p+14, &b, 2);
}

static int example(uint32_t format) {
    _Alignas(128) unsigned char ram[1024] = {0};
    const uint64_t base = 0x100000000ull, owner = 7;
    AQLayout layout;
    if (aq_layout(format, 4, AQ_EVENT_IDX, &layout)) return 1;
    AQConfig c = {ram, base, sizeof(ram), base, base+layout.driver_offset,
                  base+layout.device_offset, base+layout.payload_offset,
                  sizeof(ram)-layout.payload_offset, owner, 4, format, AQ_EVENT_IDX, 0};
    AQQueue *queue;
    if (aq_open(&c, &queue)) return 2;
    uint32_t value = 41;
    memcpy(ram+layout.payload_offset, &value, 4);
    if (format == AQ_SPLIT) {
        descriptor(ram, c.payload, AQ_NEXT, 1);
        descriptor(ram+16, c.payload+4, AQ_WRITE, 0);
        ram[layout.driver_offset+2] = 1; /* avail.idx, ring[0] is zero */
    } else {
        descriptor(ram+16, c.payload+4, 87, AQ_AVAIL | AQ_WRITE);
        descriptor(ram, c.payload, 0, AQ_AVAIL | AQ_NEXT);
    }
    AQRequest r;
    uint32_t count, irq;
    if (aq_take(queue, owner, &r, 1, &count) || count != 1 ||
        aq_read(queue, owner, r.ticket, 0, &value, 4)) return 3;
    ++value;
    AQDone done = {r.ticket, 4, 0};
    if (aq_write(queue, owner, r.ticket, 0, &value, 4) ||
        aq_complete(queue, owner, &done, 1, &irq) || aq_close(queue, owner)) return 4;
    memcpy(&value, ram+layout.payload_offset+4, 4);
    printf("%s id=%u result=%u interrupt=%u\n",
           format == AQ_SPLIT ? "split" : "packed", r.id, value, irq);
    return value != 42 || irq != 1;
}

int main(void) {
    return aq_abi() != 1 || example(AQ_SPLIT) || example(AQ_PACKED);
}
