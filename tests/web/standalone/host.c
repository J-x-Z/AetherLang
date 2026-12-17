// One-shot AW1 smoke host for trusted scalar modules. No WASI, JavaScript,
// simulation logic or guest filesystem imports.
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/resource.h>
#include "wasm_export.h"

static wasm_module_inst_t instance;
static wasm_exec_env_t exec_env;
static char error[512];

static void require(int condition,const char *action) {
    if(condition)return;
    const char *why=instance?wasm_runtime_get_exception(instance):NULL;
    fprintf(stderr,"%s failed: %s\n",action,why?why:error);
    exit(2);
}
static unsigned char *load(const char *path,uint32_t max,uint32_t *length) {
    FILE *f=fopen(path,"rb");
    require(f&&!fseek(f,0,SEEK_END),"open");
    long n=ftell(f);
    require(n>=0 && n<=max,"file length");
    rewind(f);
    unsigned char *p=malloc(n+1);
    require(p && fread(p,1,n,f)==(size_t)n && !fclose(f),"read");
    *length=(uint32_t)n;
    return p;
}
static void *view(uint32_t offset,uint32_t size) {
    require(offset && wasm_runtime_validate_app_addr(instance,offset,size),"Wasm span");
    return wasm_runtime_addr_app_to_native(instance,offset);
}
// Reconstruct the end pointer as a wasm32 offset, never a host pointer.
static double parse(wasm_exec_env_t env,uint32_t p,uint32_t end) {
    (void)env;
    require(wasm_runtime_validate_app_str_addr(instance,p),"decimal");
    char *start=view(p,1),*next;
    double value=strtod(start,&next);
    if(end){
        uint32_t addr=p+(uint32_t)(next-start);
        memcpy(view(end,4),&addr,4);
    }
    return value;
}
static double sine(wasm_exec_env_t env,double x){(void)env;return sin(x);}
static double cosine(wasm_exec_env_t env,double x){(void)env;return cos(x);}
static NativeSymbol imports[]={
    {"sin",sine,"(F)F",NULL},{"cos",cosine,"(F)F",NULL},{"strtod",parse,"(ii)F",NULL}
};
static uint32_t call(const char *name,uint32_t n,uint32_t args[]) {
    wasm_function_inst_t func=wasm_runtime_lookup_function(instance,name);
    require(func!=NULL,name);
    require(wasm_runtime_call_wasm(exec_env,func,n,args),name);
    return args[0];
}
#define AW(name,n,...) call(#name,n,(uint32_t[]){__VA_ARGS__})

int main(int argc,char **argv) {
    if(argc!=5){
        fprintf(stderr,"usage: aw1-host SCALAR.wasm INPUT OUTPUT OP\n");
        return 2;
    }
    char *end;
    unsigned long op=strtoul(argv[4],&end,10);
    require(*argv[4] && !*end && op<=UINT32_MAX,"opcode");
    uint32_t size,n;
    unsigned char *binary=load(argv[1],1024*1024,&size);
    unsigned char *input=load(argv[2],65536,&n);
    require(wasm_runtime_init(),"runtime");
    require(wasm_runtime_register_natives("env",imports,sizeof(imports)/sizeof(*imports)),"imports");
    wasm_module_t m=wasm_runtime_load(binary,size,error,sizeof(error));
    require(m!=NULL,"load");
    instance=wasm_runtime_instantiate(m,512*1024,0,error,sizeof(error));
    require(instance!=NULL,"instantiate");
    exec_env=wasm_runtime_create_exec_env(instance,512*1024);
    require(exec_env!=NULL,"execution environment");
    require(AW(aw_abi,0,0)==1 && !AW(aw_init,2,1,96*1024*1024),"AW1");
    require(!AW(aw_begin,4,1,n,0,65536),"begin");
    memcpy(view(AW(aw_input,1,1),n),input,n);
    struct timespec a,b;
    clock_gettime(CLOCK_MONOTONIC,&a);
    uint32_t code=AW(aw_execute,6,1,(uint32_t)op,42,0,0,0);
    clock_gettime(CLOCK_MONOTONIC,&b);
    const uint32_t count=AW(aw_written,1,1),saved=AW(aw_saved,1,1);
    require(count<=65536 && saved<=65536-count,"result");
    if(!code){
        FILE *f=fopen(argv[3],"wb");
        void *data=view(AW(aw_output,1,1),count+saved);
        require(f && fwrite(data,1,count+saved,f)==count+saved && !fclose(f),"write");
    }
    require(!AW(aw_release,1,1) && !AW(aw_live,0,0),"release");
    uint32_t peak=AW(aw_peak,0,0);
    require(!AW(aw_close,0,0),"close");
    struct rusage rss={0};getrusage(RUSAGE_SELF,&rss);
    uint64_t bytes=rss.ru_maxrss;
#ifndef __APPLE__
    bytes*=1024;
#endif
    printf("{\"code\":%u,\"output\":%u,\"saved\":%u,\"peak\":%u,\"rssBytes\":%llu,\"entryMs\":%.3f}\n",
        code,count,saved,peak,(unsigned long long)bytes,
        1000.0*(b.tv_sec-a.tv_sec)+(b.tv_nsec-a.tv_nsec)/1e6);
    wasm_runtime_destroy_exec_env(exec_env);
    wasm_runtime_deinstantiate(instance);
    wasm_runtime_unload(m);
    wasm_runtime_destroy();
    free(binary);free(input);
    return code!=0;
}
