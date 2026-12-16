// Clang device-only support for the checked Aether workgroup dialect.
// No host launch stubs or vendor runtime libraries are linked into PTX.
#ifndef AETHER_DEVICE_CUDA_H
#define AETHER_DEVICE_CUDA_H
typedef unsigned int uint;
typedef unsigned int atomic_uint;
struct AdMeta { atomic_uint fault; uint n[7]; };
static_assert(sizeof(AdMeta) == 32, "ADK1 bounds ABI");
#define memory_order_relaxed __ATOMIC_RELAXED
#define atomic_store_explicit __atomic_store_n
#define atomic_fetch_add_explicit __atomic_fetch_add
#define atomic_exchange_explicit __atomic_exchange_n
#define atomic_load_explicit __atomic_load_n
template<class T> __attribute__((device)) inline T min(T a,T b) {return a < b ? a : b;}
template<class T> __attribute__((device)) inline T max(T a,T b) {return a > b ? a : b;}
#endif
