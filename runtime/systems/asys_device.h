#ifndef AETHER_SYS_DEVICE_H
#define AETHER_SYS_DEVICE_H
#include "asys_ir.h"
#ifdef __cplusplus
extern "C" {
#endif
#define AV_ABI 1u
typedef struct AVDevice AVDevice;
enum { AV_RO=1, AV_WO=2, AV_RW=3, AV_W1C=4, AV_RC=5 };
enum { AV_STORAGE=0, AV_FEATURES, AV_ACCEPT, AV_STATUS, AV_IRQ, AV_TX, AV_RX, AV_NOW,
       AV_ALARM, AV_SAMPLE, AV_OFFSET, AV_LENGTH, AV_ID, AV_DONE, AV_RX_COUNT, AV_TX_SPACE };
enum { AV_CONFIG=1, AV_RUNNING=2, AV_SUSPENDED=3 };
enum { AV_RX_BIT=1, AV_DONE_BIT=2, AV_TIMER_BIT=4, AV_SAMPLE_BIT=8 };
typedef struct {
    uint64_t base, span, features, required, aperture;
    uint32_t version, vendor, device, class_code, revision, irq, depth, endian;
} AVSpec;
typedef struct { uint64_t initial, mask; uint32_t offset, width, access, role; } AVReg;
typedef struct { uint64_t value, offset, length, ticket; } AVMessage;
typedef int32_t (*AVCreate)(AVDevice **);
typedef int32_t (*AVDispatch)(AVDevice *, uint64_t, uint32_t, uint32_t, uint8_t *);
/* Serialize each device on one host dispatch domain. Descriptor and register
 * input is copied. No external storage or callback is retained. */
uint32_t asdev_abi(void);
int32_t asdev_new(const AVSpec *, const AVReg *, uint32_t count, AVDevice **);
int32_t asdev_close(AVDevice *);
int32_t asdev_caps(AVDevice *, AVSpec *, uint32_t *count, uint64_t *layout);
int32_t asdev_debug(AVDevice *, uint32_t index, AVReg *, uint64_t *value);
/* PCI identity view is little endian. MMIO uses a guest address and wire
 * bytes in the device's byte order. Exact natural register width required.
 * Selected is the checked entry for generated dispatchers. */
int32_t asdev_pci(AVDevice *, uint32_t offset, uint32_t width, uint8_t *out);
int32_t asdev_mmio(AVDevice *, uint64_t addr, uint32_t width, uint32_t write, uint8_t *);
int32_t asdev_selected(AVDevice *, uint64_t layout, uint32_t index, uint64_t addr,
                       uint32_t width, uint32_t write, uint8_t *);
int32_t asdev_reset(AVDevice *);
int32_t asdev_start(AVDevice *, uint64_t features);
int32_t asdev_suspend(AVDevice *);
int32_t asdev_resume(AVDevice *);
uint32_t asdev_pending(AVDevice *);
int32_t asdev_advance(AVDevice *, uint64_t ticks);
int32_t asdev_offer(AVDevice *, uint64_t value);
int32_t asdev_sample(AVDevice *, uint64_t value);
/* A successful take pins the head. Commit 0 releases without consuming.
 * Commit 1 returns a completion value. Validate and retain the backing
 * region separately until the last user, including the GPU, has retired. */
int32_t asdev_take(AVDevice *, AVMessage *);
int32_t asdev_finish(AVDevice *, uint64_t ticket, uint32_t commit, uint64_t value);
/* Exact-size AVD1. Suspend to save/restore. Restores leave the device
 * suspended. Only a matching layout and version are accepted. */
uint32_t asdev_snapshot_size(AVDevice *);
int32_t asdev_save(AVDevice *, uint8_t *, uint32_t size);
int32_t asdev_restore(AVDevice *, const uint8_t *, uint32_t size);
#ifdef __cplusplus
}
#endif
#endif
