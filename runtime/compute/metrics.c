// Host observations for the Aether scheduler. Never include hostnames or IDs.
#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#define PSAPI_VERSION 2
#include <windows.h>
#include <psapi.h>
#include <stdint.h>
#include <stdio.h>
#if defined(__x86_64__) || defined(_M_X64)
#include <intrin.h>
#include <string.h>
#endif

uint64_t aether_clock_ns(void) {
    LARGE_INTEGER ticks, rate;
    if (!QueryPerformanceFrequency(&rate) || rate.QuadPart <= 0 ||
        !QueryPerformanceCounter(&ticks) || ticks.QuadPart < 0) return 0;
    uint64_t t = (uint64_t)ticks.QuadPart, hz = (uint64_t)rate.QuadPart;
    // Split whole seconds off before scaling to avoid overflow on long uptimes.
    return (t / hz) * UINT64_C(1000000000) + (t % hz) * UINT64_C(1000000000) / hz;
}

uint64_t aether_peak_rss(void) {
    PROCESS_MEMORY_COUNTERS counters = {0};
    counters.cb = sizeof(counters);
    return GetProcessMemoryInfo(GetCurrentProcess(), &counters, sizeof(counters))
        ? (uint64_t)counters.PeakWorkingSetSize : 0;
}

uint64_t aether_host_spare(void) {
    MEMORYSTATUSEX mem = {0};
    mem.dwLength = sizeof(mem);
    if (!GlobalMemoryStatusEx(&mem)) return 0;
    uint64_t bytes = mem.ullAvailPhys < mem.ullAvailPageFile
        ? mem.ullAvailPhys : mem.ullAvailPageFile;
    return bytes ? bytes : 1;
}

int aether_host_label(char *out, uint32_t capacity) {
    if (!out || !capacity) return -1;
    SYSTEM_INFO info;
    GetNativeSystemInfo(&info);
    char cpu[49] = {0};
#if defined(__x86_64__) || defined(_M_X64)
    int regs[4];
    __cpuid(regs, (int)0x80000000U);
    if ((uint32_t)regs[0] >= 0x80000004U) {
        for (int i = 0; i < 3; ++i) {
            __cpuid(regs, (int)(0x80000002U + i));
            memcpy(cpu + 16 * i, regs, 16);
        }
    }
#endif
    return snprintf(out, capacity, "Windows arch-%u %s (%lu cores)",
                    (unsigned)info.wProcessorArchitecture, cpu, info.dwNumberOfProcessors);
}
#else
#if defined(__APPLE__)
#define _DARWIN_C_SOURCE 1
#else
#define _POSIX_C_SOURCE 200809L
#endif
#include <sys/utsname.h>
#include <sys/resource.h>
#include <unistd.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#if defined(__APPLE__)
#include <sys/sysctl.h>
#include <mach/mach.h>
#endif

uint64_t aether_clock_ns(void) {
#if defined(__APPLE__)
    // Darwin's CLOCK_MONOTONIC can have microsecond granularity, longer
    // than an entire small CPU circuit or a cached dispatch decision.
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    struct timespec stamp;
    if (clock_gettime(CLOCK_MONOTONIC, &stamp)) return 0;
    return (uint64_t)stamp.tv_sec*UINT64_C(1000000000) + (uint64_t)stamp.tv_nsec;
#endif
}
uint64_t aether_peak_rss(void) {
    struct rusage usage;
    if (getrusage(RUSAGE_SELF,&usage) || usage.ru_maxrss<=0) return 0;
#if defined(__APPLE__)
    return (uint64_t)usage.ru_maxrss;
#else
    return (uint64_t)usage.ru_maxrss*1024;
#endif
}
uint64_t aether_host_spare(void) {
#if defined(__APPLE__)
    vm_statistics64_data_t vm;
    mach_msg_type_number_t count=HOST_VM_INFO64_COUNT;
    mach_port_t port=mach_host_self();
    int status=host_statistics64(port,HOST_VM_INFO64,(host_info64_t)&vm,&count);
    mach_port_deallocate(mach_task_self(),port);
    if (status!=KERN_SUCCESS) return 0;
    uint64_t pages=(uint64_t)vm.free_count+vm.inactive_count;
    return pages ? pages*vm_page_size : 1;
#elif defined(__linux__)
    FILE *f=fopen("/proc/meminfo","r");
    char line[256];
    unsigned long long kib=0;
    if (!f) return 0;
    while (fgets(line,sizeof(line),f)) {
        if (sscanf(line,"MemAvailable: %llu kB",&kib)==1) {fclose(f);return kib ? kib*1024 : 1;}
    }
    fclose(f);
    return 0;
#else
    return 0;
#endif
}
int aether_host_label(char *out, uint32_t capacity) {
    struct utsname os;
    if (!out || uname(&os)) return -1;
    char cpu[256]="";
#if defined(__APPLE__)
    size_t size=sizeof(cpu);
    if (sysctlbyname("machdep.cpu.brand_string",cpu,&size,NULL,0)) cpu[0]=0;
#elif defined(__linux__)
    FILE *f=fopen("/proc/cpuinfo","r");
    char line[512];
    if (f) {
        while (fgets(line,sizeof(line),f)) {
            if (sscanf(line,"model name : %255[^\n]",cpu)==1 ||
                sscanf(line,"Hardware : %255[^\n]",cpu)==1) break;
        }
        fclose(f);
    }
#endif
    return snprintf(out,capacity,"%s %s %s %s (%ld cores)",os.sysname,os.release,os.machine,cpu,
                    sysconf(_SC_NPROCESSORS_ONLN));
}
#endif

// Private scheduler adapter. Restrict the native path to an explicit host
// capability, decided before opening the file. Never retry a failed digest.
#if defined(__APPLE__) && !defined(AETHER_PORTABLE_PROFILE_HASH)
#include <CommonCrypto/CommonDigest.h>
#include <errno.h>

int aether_profile_hash_available(void) { return 1; }

// Borrow an open descriptor. Match artifact_io's bounded, streaming read,
// including short reads, EINTR retries and a one-byte lookahead at the limit.
int aether_profile_hash(int fd, uint64_t limit, unsigned char *out) {
    CC_SHA256_CTX hash;
    unsigned char buf[16384];
    if (!out || CC_SHA256_Init(&hash) != 1) return EIO;
    for (;;) {
        size_t size = limit < sizeof buf ? (size_t)limit + 1 : sizeof buf;
        ssize_t n = read(fd, buf, size);
        if (n < 0) {
            if (errno == EINTR) continue;
            return errno;
        }
        if (!n) return CC_SHA256_Final(out, &hash) == 1 ? 0 : EIO;
        if ((uint64_t)n > limit) return EFBIG;
        if (CC_SHA256_Update(&hash, buf, (CC_LONG)n) != 1) return EIO;
        limit -= (uint64_t)n;
    }
}
#else
int aether_profile_hash_available(void) { return 0; }
int aether_profile_hash(int fd, uint64_t limit, unsigned char *out) {
    (void)fd; (void)limit; (void)out;
    return -1;
}
#endif
