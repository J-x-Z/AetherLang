#ifndef AETHER_SYS_IR_H
#define AETHER_SYS_IR_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define ASYS_ABI 1u
enum { AS_OK=0, AS_INVALID=-1, AS_RANGE=-2, AS_ALIGN=-3, AS_PERMISSION=-4,
       AS_STALE=-5, AS_BUSY=-6, AS_NOMEM=-7, AS_LIMIT=-8, AS_SYNC=-9,
       AS_VERSION=-10, AS_STATE=-11, AS_EMPTY=-12, AS_FULL=-13, AS_FORMAT=-14 };
uint32_t asys_abi(void);
const char *asys_error(int32_t code);

enum { AS_LE=0, AS_BE=1 };
/* Field bit zero is the least significant bit of the decoded integer.
   Width is 1,2,4,8 bytes. align=1 permits packed data. */
typedef struct {
    uint64_t offset;
    uint32_t width, align, shift, bits, endian, is_signed;
} ASField;
int32_t asys_field_read(const ASField *, const uint8_t *, uint64_t size, uint64_t *value);
int32_t asys_field_write(const ASField *, uint8_t *, uint64_t size, uint64_t value);

enum { AS_PACKED=0, AS_CACHE_LINE=1, AS_HOST_PAGE=2, AS_GUEST_PAGE=4 };
#define AS_AUTO_OFFSET UINT64_MAX
typedef struct { uint64_t bytes, offset; uint32_t align, isolation; } ASPart;
typedef struct {
    uint64_t offset, bytes, charge, host_offset, host_bytes, guest_offset, guest_bytes;
} ASPlacement;
typedef struct {
    uint64_t used, padding, host_bytes, guest_bytes;
    uint32_t shared_lines, shared_host_pages;
} ASLayout;
/* Ordered, non-overlapping input. UINT64_MAX chooses the first legal offset.
   Output arrays and summary must be disjoint from inputs. On failure neither
   is changed. budget=0 requests sizing only (still validates overflow). */
int32_t asys_layout(const ASPart *, uint32_t count, uint32_t host_page,
                    uint32_t guest_page, uint32_t line, uint64_t budget,
                    ASPlacement *, ASLayout *);

enum { AS_PRIVATE=0, AS_SHARED=1, AS_MMIO=2, AS_DMA=3 };
enum { AS_LOAD=1, AS_STORE=2, AS_FILL=3, AS_ALOAD=4, AS_ASTORE=5, AS_ADD=6,
       AS_FENCE=7, AS_SIGNAL=8 };
enum { AS_RELAXED=0, AS_ACQUIRE=1, AS_RELEASE=2, AS_ACQ_REL=3, AS_SEQ_CST=4 };
enum { AS_READ=1, AS_WRITE=2, AS_READ_WRITE=3 };
typedef struct {
    uint8_t *data;
    uint64_t bytes;
    uint32_t space, rights;
} ASBinding;
typedef struct {
    uint64_t offset, value;
    uint32_t opcode, binding, width, order, result, reserved;
} ASOp;
/* Registers have 32 u64 slots. result selects a slot for load/fetch-add.
   Signal sets a bit in the caller's event mask. MMIO is a naturally aligned,
   native-endian volatile bus access. Atomic instructions operate on u32.
   Private RAM alone permits store elimination and adjacent fill coalescing.
   No input binding may alias commands, results or other control structures. */
typedef struct {
    uint64_t registers[32], events;
    uint32_t executed, discarded, coalesced, observed;
} ASResult;
int32_t asys_execute(const ASBinding *, uint32_t count, const ASOp *, uint32_t n,
                     uint32_t optimize, ASResult *);
#ifdef __cplusplus
}
#endif
#endif
