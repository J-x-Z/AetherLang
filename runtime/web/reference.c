// Native harness for the exact same AW1 application entry point. No JS,
// browser, device SDK or WebAssembly engine participates in this result.
#include "abi.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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
    if(argc<5 || argc>12){
        fprintf(stderr,"usage: reference INPUT PRIOR OUTPUT CHECKPOINT [op seed tick first items capacity budget]\n");
        return 2;
    }
    WebRequest r={.capacity=65536,.budget=268435456,.seed=42};
    uint32_t *args[]={&r.op,&r.seed,&r.tick,&r.first,&r.items,&r.capacity,&r.budget};
    for(int i=5;i<argc;i++)*args[i-5]=number(argv[i]);
    if(r.budget>536870912 || r.capacity>r.budget || !r.capacity)return 2;
    r.input=load(argv[1],1048576,&r.length);
    r.prior=load(argv[2],r.budget,&r.previous);
    if((uint64_t)r.length+r.previous+r.capacity>r.budget)return 2;
    uint8_t *out=calloc(r.capacity,1);
    if(!out)return 2;
    r.output=out;
    uint32_t capacity=r.capacity;
    int e=aether_run(&r);
    if(r.written>capacity || r.saved>capacity-r.written)e=AW_LIMIT;
    if(!e){save(argv[3],out,r.written);save(argv[4],out+r.written,r.saved);}
    fprintf(stderr,"{\"code\":%d,\"written\":%u,\"saved\":%u}\n",e,r.written,r.saved);
    free(out);free(r.input);free(r.prior);
    return e!=0;
}
