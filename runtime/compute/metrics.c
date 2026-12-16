// Small POSIX host observations for the Aether scheduler. No device
// selection or workload logic lives here. Never publish hostnames or IDs.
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
