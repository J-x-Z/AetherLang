#if !defined(_WIN32) && !defined(__APPLE__) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include "ac_host.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <unistd.h>
#endif
#if defined(__APPLE__)
#include <sys/sysctl.h>
#endif

#if defined(__aarch64__) || defined(_M_ARM64)
#define AC_ARM64 1
#define AC_ARCH "arm64"
#if defined(__linux__)
#include <sys/auxv.h>
#include <sys/prctl.h>
#include <asm/hwcap.h>
#endif
#elif defined(__x86_64__) || defined(_M_X64)
#define AC_X64 1
#define AC_ARCH "x86_64"
#if defined(_MSC_VER)
#include <intrin.h>
#else
#include <cpuid.h>
#endif
#else
#define AC_ARCH "unavailable"
#endif

#define BIT(i) (UINT32_C(1) << (i))
#define NS UINT64_C(1000000000)

#if defined(__APPLE__)
static uint64_t sys_number(const char *name) {
    uint64_t v = 0;
    size_t size = sizeof v;
    if (sysctlbyname(name, &v, &size, NULL, 0)) return 0;
    return (size == 4 || size == 8) ? v : 0;
}
#endif

#if defined(AC_X64)
static void cpuid(uint32_t leaf, uint32_t subleaf, uint32_t r[4]) {
#if defined(_MSC_VER)
    int data[4];
    __cpuidex(data, (int)leaf, (int)subleaf);
    memcpy(r, data, sizeof data);
#else
    __cpuid_count(leaf, subleaf, r[0], r[1], r[2], r[3]);
#endif
}

static uint32_t xcr0_low(void) {
#if defined(_MSC_VER)
    return (uint32_t)_xgetbv(0);
#else
    uint32_t lo, hi;
    __asm__ volatile("xgetbv" : "=a"(lo), "=d"(hi) : "c"(0));
    return lo;
#endif
}

/* x86-64 ABIs preserve XMM state. YMM and ZMM require OSXSAVE and XCR0. */
static uint32_t x86_bits(uint32_t c, uint32_t d, uint32_t b7, uint32_t d7,
                         uint32_t a71, uint32_t xcr) {
    uint32_t f = 0;
    if (d & BIT(26)) f |= AC_HOST_SSE2;
    if (c & BIT(19)) f |= AC_HOST_SSE41;
    if (b7 & BIT(3)) f |= AC_HOST_BMI;
    if (b7 & BIT(8)) f |= AC_HOST_BMI2;
    const uint32_t avx = BIT(26) | BIT(27) | BIT(28);
    if ((c & avx) != avx || (xcr & 6) != 6) return f;
    f |= AC_HOST_AVX;
    if (c & BIT(12)) f |= AC_HOST_FMA;
    if (c & BIT(29)) f |= AC_HOST_F16C;
    if (b7 & BIT(5)) f |= AC_HOST_AVX2;
    if ((xcr & 0xe6) == 0xe6 && (b7 & BIT(16))) {
        f |= AC_HOST_AVX512F;
        if (d7 & BIT(23)) f |= AC_HOST_FP16;
        if (a71 & BIT(5)) f |= AC_HOST_BF16;
    }
    return f;
}
#endif

uint32_t ac_host_features(void) {
    uint32_t f = 0;
#if defined(AC_X64)
    uint32_t top[4], one[4], seven[4] = {0}, sub[4] = {0};
    cpuid(0, 0, top);
    if (top[0] < 1) return 0;
    cpuid(1, 0, one);
    if (top[0] >= 7) {
        cpuid(7, 0, seven);
        if (seven[0] >= 1) cpuid(7, 1, sub);
    }
    const uint32_t xsave = BIT(26) | BIT(27);
    uint32_t xcr = (one[2] & xsave) == xsave ? xcr0_low() : 0;
    f = x86_bits(one[2], one[3], seven[1], seven[3], sub[0], xcr);
#elif defined(AC_ARM64) && defined(__APPLE__)
    if (sys_number("hw.optional.neon")) {
        f |= AC_HOST_ASIMD;
        if (sys_number("hw.optional.floatingpoint")) f |= AC_HOST_FMA;
        if (sys_number("hw.optional.arm.FEAT_FP16")) f |= AC_HOST_FP16;
        if (sys_number("hw.optional.arm.FEAT_DotProd")) f |= AC_HOST_DOTPROD;
        if (sys_number("hw.optional.arm.FEAT_BF16")) f |= AC_HOST_BF16;
    }
    if (sys_number("hw.optional.arm.FEAT_LSE") ||
        sys_number("hw.optional.armv8_1_atomics")) f |= AC_HOST_LSE;
#elif defined(AC_ARM64) && defined(__linux__)
    const unsigned long a = getauxval(AT_HWCAP), b = getauxval(AT_HWCAP2);
    (void)b;
    if (a & HWCAP_ASIMD) {
        f |= AC_HOST_ASIMD;
        if (a & HWCAP_FP) f |= AC_HOST_FMA;
#if defined(HWCAP_FPHP) && defined(HWCAP_ASIMDHP)
        if ((a & HWCAP_FPHP) && (a & HWCAP_ASIMDHP)) f |= AC_HOST_FP16;
#endif
#ifdef HWCAP_ASIMDDP
        if (a & HWCAP_ASIMDDP) f |= AC_HOST_DOTPROD;
#endif
#ifdef HWCAP2_BF16
        if (b & HWCAP2_BF16) f |= AC_HOST_BF16;
#endif
    }
#ifdef HWCAP_ATOMICS
    if (a & HWCAP_ATOMICS) f |= AC_HOST_LSE;
#endif
#ifdef HWCAP_SVE
    if (a & HWCAP_SVE) {
        f |= AC_HOST_SVE;
#ifdef HWCAP2_SVE2
        if (b & HWCAP2_SVE2) f |= AC_HOST_SVE2;
#endif
    }
#endif
#elif defined(AC_ARM64) && defined(_WIN32)
#ifdef PF_ARM_NEON_INSTRUCTIONS_AVAILABLE
    if (IsProcessorFeaturePresent(PF_ARM_NEON_INSTRUCTIONS_AVAILABLE))
        f |= AC_HOST_ASIMD | AC_HOST_FMA;
#endif
#ifdef PF_ARM_V81_ATOMIC_INSTRUCTIONS_AVAILABLE
    if (IsProcessorFeaturePresent(PF_ARM_V81_ATOMIC_INSTRUCTIONS_AVAILABLE))
        f |= AC_HOST_LSE;
#endif
#ifdef PF_ARM_V82_DP_INSTRUCTIONS_AVAILABLE
    if ((f & AC_HOST_ASIMD) && IsProcessorFeaturePresent(PF_ARM_V82_DP_INSTRUCTIONS_AVAILABLE))
        f |= AC_HOST_DOTPROD;
#endif
#endif
    return f;
}

void ac_host_invoke(ACKernel fn, const void *x, const void *y, void *out, uint64_t n) {
    if (fn) fn(x, y, out, n);
}

static uint64_t ticks(void) {
#if defined(_WIN32)
    LARGE_INTEGER v;
    if (!QueryPerformanceCounter(&v) || v.QuadPart < 0) return UINT64_MAX;
    return (uint64_t)v.QuadPart;
#else
    struct timespec ts;
#if defined(__APPLE__) && defined(CLOCK_UPTIME_RAW)
    const clockid_t clock_id = CLOCK_UPTIME_RAW;
#else
    const clockid_t clock_id = CLOCK_MONOTONIC;
#endif
    if (clock_gettime(clock_id, &ts) || ts.tv_sec < 0 ||
        (uint64_t)ts.tv_sec >= UINT64_MAX / NS) return UINT64_MAX;
    return (uint64_t)ts.tv_sec * NS + (uint64_t)ts.tv_nsec;
#endif
}

uint64_t ac_host_time(ACKernel fn, const void *x, const void *y, void *out,
                      uint64_t n, uint32_t reps) {
    if (!fn || !reps) return UINT64_MAX;
#if defined(_WIN32)
    LARGE_INTEGER hz;
    if (!QueryPerformanceFrequency(&hz) || hz.QuadPart <= 0 ||
        (uint64_t)hz.QuadPart > UINT64_MAX / NS) return UINT64_MAX;
    uint64_t freq = (uint64_t)hz.QuadPart;
#endif
    /* Keep repeated calls observable even if link-time optimization sees
     * an idempotent kernel and its caller together. */
    ACKernel volatile kernel = fn;
    uint64_t start = ticks();
    if (start == UINT64_MAX) return UINT64_MAX;
    do { kernel(x, y, out, n); } while (--reps);
    uint64_t stop = ticks();
    if (stop == UINT64_MAX || stop < start) return UINT64_MAX;
    uint64_t dt = stop - start;
#if defined(_WIN32)
    if (dt / freq >= UINT64_MAX / NS) return UINT64_MAX;
    dt = dt / freq * NS + dt % freq * NS / freq;
#endif
    return dt;
}

typedef struct {
    char data[AC_HOST_INFO_CAP];
    size_t len;
} Record;

static void append(Record *r, const char *s) {
    size_t n = strlen(s);
    if (n >= sizeof r->data - r->len) {
        r->len = sizeof r->data;
        return;
    }
    memcpy(r->data + r->len, s, n+1);
    r->len += n;
}

/* The OS and hypervisor may supply non-ASCII data. Keep the JSON valid even
 * for a brand string with an embedded quote or malformed UTF-8. */
static void quoted(Record *r, const char *s) {
    while (*s == ' ') ++s;
    size_t length = strlen(s);
    while (length && s[length-1] == ' ') --length;
    if (!length) {
        append(r, "\"unavailable\"");
        return;
    }
    append(r, "\"");
    for (size_t i = 0; i < length; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (c == '"' || c == '\\') append(r, "\\");
        char ch[2] = {c >= 32 && c <= 126 ? (char)c : '?', 0};
        append(r, ch);
    }
    append(r, "\"");
}

static void number(Record *r, const char *key, uint64_t value) {
    append(r, ",\"");
    append(r, key);
    append(r, "\":");
    if (!value) {
        append(r, "\"unavailable\"");
        return;
    }
    char digits[32];
    snprintf(digits, sizeof digits, "%" PRIu64, value);
    append(r, digits);
}

static void model_name(Record *r) {
    char brand[128] = {0};
#if defined(__APPLE__)
    size_t len = sizeof brand - 1;
    if (sysctlbyname("machdep.cpu.brand_string", brand, &len, NULL, 0)) brand[0] = 0;
#elif defined(AC_X64)
    uint32_t v[4];
    cpuid(UINT32_C(0x80000000), 0, v);
    if (v[0] >= UINT32_C(0x80000004)) {
        for (unsigned i = 0; i < 3; ++i) {
            cpuid(UINT32_C(0x80000002)+i, 0, v);
            memcpy(brand+16*i, v, 16);
        }
    }
#endif
    quoted(r, brand);
}

#if defined(__APPLE__)
static void levels(Record *r) {
    uint64_t count = sys_number("hw.nperflevels");
    if (!count || count > 4) return;
    append(r, ",\"perf_levels\":[");
    for (unsigned i = 0; i < count; ++i) {
        const char *const fields[] = {"physicalcpu", "l1icachesize", "l1dcachesize", "l2cachesize"};
        const char *const names[] = {"physical_cpus", "l1i_bytes", "l1d_bytes", "l2_bytes"};
        char key[64], name[32] = {0};
        size_t size = sizeof name - 1;
        snprintf(key, sizeof key, "hw.perflevel%u.name", i);
        if (sysctlbyname(key, name, &size, NULL, 0)) name[0] = 0;
        append(r, i ? ",{\"name\":" : "{\"name\":");
        quoted(r, name);
        for (unsigned j = 0; j < sizeof fields / sizeof fields[0]; ++j) {
            snprintf(key, sizeof key, "hw.perflevel%u.%s", i, fields[j]);
            number(r, names[j], sys_number(key));
        }
        append(r, "}");
    }
    append(r, "]");
}
#elif defined(__linux__)
static uint64_t positive_conf(int key) {
    long n = sysconf(key);
    return n > 0 ? (uint64_t)n : 0;
}
#endif

static void topology(Record *r, uint32_t f) {
    uint64_t logical = 0, physical = 0, line = 0, l1i = 0, l1d = 0, l2 = 0, l3 = 0, sve = 0;
    (void)f;
#if defined(__APPLE__)
    logical = sys_number("hw.logicalcpu");
    physical = sys_number("hw.physicalcpu");
    line = sys_number("hw.cachelinesize");
    l1i = sys_number("hw.l1icachesize");
    l1d = sys_number("hw.l1dcachesize");
    l2 = sys_number("hw.l2cachesize");
    l3 = sys_number("hw.l3cachesize");
    levels(r);
#elif defined(__linux__)
    logical = positive_conf(_SC_NPROCESSORS_ONLN);
#ifdef _SC_LEVEL1_DCACHE_LINESIZE
    line = positive_conf(_SC_LEVEL1_DCACHE_LINESIZE);
#endif
#ifdef _SC_LEVEL1_DCACHE_SIZE
    l1d = positive_conf(_SC_LEVEL1_DCACHE_SIZE);
#endif
#ifdef _SC_LEVEL1_ICACHE_SIZE
    l1i = positive_conf(_SC_LEVEL1_ICACHE_SIZE);
#endif
#ifdef _SC_LEVEL2_CACHE_SIZE
    l2 = positive_conf(_SC_LEVEL2_CACHE_SIZE);
#endif
#ifdef _SC_LEVEL3_CACHE_SIZE
    l3 = positive_conf(_SC_LEVEL3_CACHE_SIZE);
#endif
#if defined(AC_ARM64) && defined(PR_SVE_GET_VL) && defined(PR_SVE_VL_LEN_MASK)
    if (f & AC_HOST_SVE) {
        int vl = prctl(PR_SVE_GET_VL, 0UL, 0UL, 0UL, 0UL);
        if (vl >= 0) sve = 8u * (unsigned)(vl & PR_SVE_VL_LEN_MASK);
    }
#endif
#elif defined(_WIN32)
    SYSTEM_INFO info;
    GetSystemInfo(&info);
    logical = info.dwNumberOfProcessors;
#endif
    number(r, "sve_bits", sve);
    number(r, "logical_cpus", logical);
    number(r, "physical_cpus", physical);
    number(r, "cache_line_bytes", line);
    number(r, "l1i_bytes", l1i);
    number(r, "l1d_bytes", l1d);
    number(r, "l2_bytes", l2);
    number(r, "l3_bytes", l3);
}

int32_t ac_host_info(char *buf, uint32_t cap) {
    static const char *const names[] = {"asimd", "sse2", "avx2", "avx512f",
        "fma", "fp16", "sve", "sve2", "dotprod", "bf16", "lse", "bmi",
        "bmi2", "f16c", "avx", "sse4.1"};
    if (!buf || !cap) return -1;
    Record r = {{0}, 0};
    uint32_t f = ac_host_features();
    char initial[120];
    snprintf(initial, sizeof initial,
             "{\"architecture\":\"" AC_ARCH "\",\"feature_bits\":%" PRIu32 ",\"cpu_model\":", f);
    append(&r, initial);
    model_name(&r);
    append(&r, ",\"features\":[");
    int comma = 0;
    for (unsigned i = 0; i < sizeof names / sizeof names[0]; ++i) {
        if (f & BIT(i)) {
            if (comma) append(&r, ",");
            quoted(&r, names[i]);
            comma = 1;
        }
    }
    append(&r, "]");
    number(&r, "simd_bits", (f & AC_HOST_AVX512F) ? 512 : (f & AC_HOST_AVX) ? 256 :
           (f & (AC_HOST_SSE2 | AC_HOST_ASIMD)) ? 128 : 0);
    topology(&r, f);
    append(&r, "}");
    if (r.len >= sizeof r.data || r.len >= cap) return -2;
    memcpy(buf, r.data, r.len+1);
    return (int32_t)r.len;
}
