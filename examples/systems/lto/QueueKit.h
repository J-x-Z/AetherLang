#ifndef AETHER_QUEUE_KIT_H
#define AETHER_QUEUE_KIT_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* ABI 1. Arrays are host memory, naturally aligned, live for the call.
   n counts elements except in copy/fill, where it counts bytes.
   Do not overlap input and output ranges. All integer arithmetic wraps. */
uint32_t aq_version(void);
uint32_t aq_step(uint32_t word, uint32_t op);
void aq_transform(uint32_t *words, uint32_t n, uint32_t salt);
void aq_fused(const float *src, float *dst, float k, uint32_t n);
void aq_separate(const float *src, float *dst, float k, uint32_t n);
void aq_convert(const uint32_t *src, float *dst, uint32_t n);
/* Atomically return the previous value (acquire/release). */
uint32_t aq_reserve(uint32_t *counter, uint32_t n);
void *aq_copy(void *dst, const void *src, size_t bytes);
void *aq_fill(void *dst, int byte, size_t bytes);
/* Sum one word every 64 bytes. Prefetch distance is in words, zero disables. */
uint32_t aq_sample(const uint32_t *words, uint32_t n, uint32_t distance);
#ifdef __cplusplus
}
#endif
#endif
