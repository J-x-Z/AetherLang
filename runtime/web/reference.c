// Native harness for the exact same AW1 application entry point. No JS,
// browser, device SDK or WebAssembly engine participates in this result.
#include "abi.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define PSAPI_VERSION 2
#include <windows.h>
#include <psapi.h>
static double milliseconds(void) {
    LARGE_INTEGER ticks, hz;
    if(!QueryPerformanceFrequency(&hz) || !QueryPerformanceCounter(&ticks))exit(2);
    return (double)ticks.QuadPart*1000.0/(double)hz.QuadPart;
}
#else
#include <sys/resource.h>

static double milliseconds(void) {
    struct timespec t;
    if(clock_gettime(CLOCK_MONOTONIC,&t))exit(2);
    return (double)t.tv_sec*1000.0+(double)t.tv_nsec/1e6;
}
#endif
static uint32_t number(const char *s) {
    char *end;
    unsigned long long value=strtoull(s,&end,10);
    if(!*s || *end || value>UINT32_MAX)exit(2);
    return (uint32_t)value;
}
static uint8_t *load(const char *path,uint32_t limit,uint32_t *n) {
    if(!strcmp(path,"-"))return NULL;
    FILE *f=fopen(path,"rb");
    if(!f || fseek(f,0,SEEK_END))exit(2);
    long size=ftell(f);
    if(size<0 || (unsigned long)size>limit)exit(2);
    *n=(uint32_t)size;
    rewind(f);
    uint8_t *bytes=calloc(*n+16,1);
    if(!bytes || fread(bytes,1,*n,f)!=*n || fclose(f))exit(2);
    return bytes;
}
static void save(const char *path,uint8_t *buf,uint32_t len){
    if(!strcmp(path,"-"))return;
    FILE *out=fopen(path,"wb");
    if(!out || fwrite(buf,1,len,out)!=len || fclose(out))exit(2);
}
int main(int argc,char **argv) {
    if(argc<5 || argc>13){
        fprintf(stderr,"usage: reference INPUT PRIOR OUTPUT CHECKPOINT [op seed tick first items capacity budget repeats]\n");
        return 2;
    }
    WebRequest r={.capacity=65536,.budget=268435456,.seed=42};
    uint32_t *args[]={&r.op,&r.seed,&r.tick,&r.first,&r.items,&r.capacity,&r.budget};
    for(int i=5;i<argc && i<12;i++)*args[i-5]=number(argv[i]);
    uint32_t repeats=argc==13?number(argv[12]):1;
    if(repeats==0 || repeats>256)return 2;
    if(r.budget>536870912 || r.capacity>r.budget || !r.capacity)return 2;
    r.input=load(argv[1],1048576,&r.length);
    r.prior=load(argv[2],r.budget,&r.previous);
    if((uint64_t)r.length+r.previous+r.capacity>r.budget)return 2;
    uint8_t *out=calloc(r.capacity,1);
    if(!out)return 2;
    r.output=out;
    // Use a local request like AW1. A callee cannot change the pointers
    // that the host publishes or frees. Time only the synchronous entry.
    int e=0;
    double elapsed[256];
    uint32_t i=0;
    for(;i<repeats && !e;i++){
        WebRequest local=r;
        if(i)memset(out,0,r.capacity);
        double start=milliseconds();
        e=aether_run(&local);
        elapsed[i]=milliseconds()-start;
        if(local.written>r.capacity || local.saved>r.capacity-local.written)e=AW_LIMIT;
        if(!e){r.written=local.written;r.saved=local.saved;}
    }
    if(!e){save(argv[3],out,r.written);save(argv[4],out+r.written,r.saved);}
    fprintf(stderr,"{\"code\":%d,\"written\":%u,\"saved\":%u",e,e?0:r.written,e?0:r.saved);
    if(repeats>1){
#ifdef _WIN32
        PROCESS_MEMORY_COUNTERS usage={0};
        if(!GetProcessMemoryInfo(GetCurrentProcess(),&usage,sizeof(usage)))exit(2);
        uint64_t rss=usage.PeakWorkingSetSize;
#else
        struct rusage usage={0};
        getrusage(RUSAGE_SELF,&usage);
        uint64_t rss=usage.ru_maxrss;
#ifdef __linux__
        rss*=1024;
#endif
#endif
        fprintf(stderr,",\"rssBytes\":%llu,\"entryMs\":[",(unsigned long long)rss);
        for(uint32_t j=0;j<i;j++)fprintf(stderr,"%s%.8f",j?",":"",elapsed[j]);
        fputc(']',stderr);
    }
    fputs("}\n",stderr);
    free(out);free(r.input);free(r.prior);
    return e!=0;
}
