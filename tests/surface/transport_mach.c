/* A private inherited port rendezvous between two independently started
 * processes. No global IOSurface IDs or bootstrap service names. */
#include "atransport.h"
#include <CoreFoundation/CoreFoundation.h>
#include <IOSurface/IOSurface.h>
#include <mach/mach.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
#include <stdio.h>
#include <assert.h>
#include <string.h>
#include <inttypes.h>
extern char **environ;
#ifdef NDEBUG
#error Enable assertions
#endif
static const ATransportDesc resource={{0x1ffffffff,9},65536,0,ATR_IOSURFACE,ATR_READ|ATR_WRITE,5,0};
static void produce(ATransport *c) {
    mach_port_array_t ports=NULL;
    mach_msg_type_number_t n=0;
    assert(!mach_ports_lookup(mach_task_self(),&ports,&n) && n && MACH_PORT_VALID(ports[0]));
    int32_t sizes[]={256,64,4,1024,65536};
    const void *keys[]={kIOSurfaceWidth,kIOSurfaceHeight,kIOSurfaceBytesPerElement,
                        kIOSurfaceBytesPerRow,kIOSurfaceAllocSize};
    CFNumberRef nums[5];
    for (int i=0;i<5;i++) nums[i]=CFNumberCreate(NULL,kCFNumberSInt32Type,&sizes[i]);
    CFDictionaryRef dict=CFDictionaryCreate(NULL,keys,(const void **)nums,5,
                                            &kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks);
    IOSurfaceRef s=IOSurfaceCreate(dict);
    CFRelease(dict);
    for (int i=0;i<5;i++) CFRelease(nums[i]);
    assert(s);
    ATransportDesc d=resource;
    d.rights|=ATR_EXPORT;
    ATransportDesc oversized=d;
    oversized.bytes=IOSurfaceGetAllocSize(s)+1;
    assert(atr_import_surface(c,&oversized,s)==ATR_BOUNDS);
    assert(!atr_import_surface(c,&d,s));
    ATransportDesc alias=d;
    alias.ref.id++;
    assert(atr_import_surface(c,&alias,s)==ATR_ALIAS);
    CFRelease(s);
    ATransportView v;
    assert(!atr_acquire(c,d.ref,5,ATR_WRITE,&v));
    for (unsigned j=0;j<v.bytes;j++) v.data[j]=(uint8_t)(j*23);
    assert(atr_send_surface(c,ports[0],d.ref,100)==ATR_BUSY);
    assert(!atr_release(c,&v,5,0));
    for (int i=0;i<2;i++) assert(!atr_send_surface(c,ports[0],d.ref,5000));
    for (unsigned i=0;i<n;i++) if (MACH_PORT_VALID(ports[i])) mach_port_deallocate(mach_task_self(),ports[i]);
    vm_deallocate(mach_task_self(),(vm_address_t)ports,n*sizeof *ports);
    uint8_t ack;
    assert(read(STDIN_FILENO,&ack,1)==1 && ack==1);
    assert(!atr_acquire(c,d.ref,5,ATR_READ,&v) && v.data[4096]==99 && v.data[65535]==88);
    assert(!atr_release(c,&v,5,0) && !atr_revoke(c,d.ref));
}

int main(int argc,char **argv) {
    alarm(20);
    ATransport *c=NULL;
    assert(!atr_open(2,&c));
    if (argc==2) {produce(c);assert(!atr_close(c));return 0;}
    mach_port_t receive=MACH_PORT_NULL;
    assert(!mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&receive));
    assert(!mach_port_insert_right(mach_task_self(),receive,receive,MACH_MSG_TYPE_MAKE_SEND));
    assert(atr_receive_surface(c,receive,&resource,0)==ATR_AGAIN);
    int ack[2];
    assert(!pipe(ack));
    posix_spawn_file_actions_t actions;
    assert(!posix_spawn_file_actions_init(&actions));
    assert(!posix_spawn_file_actions_adddup2(&actions,ack[0],STDIN_FILENO));
    assert(!posix_spawn_file_actions_addclose(&actions,ack[1]));
    char *args[]={argv[0],"child",NULL};
    pid_t pid;
    assert(!mach_ports_register(mach_task_self(),&receive,1));
    assert(!posix_spawn(&pid,argv[0],&actions,NULL,args,environ));
    assert(!mach_ports_register(mach_task_self(),NULL,0));
    posix_spawn_file_actions_destroy(&actions);
    close(ack[0]);
    ATransportDesc stale=resource;
    stale.ref.generation--;
    assert(atr_receive_surface(c,receive,&stale,5000)==ATR_STALE);
    assert(!atr_receive_surface(c,receive,&resource,5000));
    ATransportView v;
    assert(!atr_acquire(c,resource.ref,5,ATR_READ|ATR_WRITE,&v));
    for (unsigned j=0;j<v.bytes;j++) assert(v.data[j]==(uint8_t)(j*23));
    v.data[4096]=99;v.data[65535]=88;
    assert(!atr_release(c,&v,5,0));
    uint8_t done=1;
    assert(write(ack[1],&done,1)==1);
    close(ack[1]);
    int status;
    assert(waitpid(pid,&status,0)==pid && WIFEXITED(status) && !WEXITSTATUS(status));
    assert(!atr_acquire(c,resource.ref,5,ATR_READ,&v) && v.data[4096]==99 && v.data[65535]==88);
    assert(atr_revoke(c,resource.ref)==ATR_DEFERRED);
    assert(!atr_release(c,&v,5,0));
    ATransportStats stats;
    assert(!atr_stats(c,&stats) && stats.reclaimed==1 && !stats.pinned && !stats.mapped_bytes);
    assert(stats.waits==5 && stats.received==1 && !stats.copies && !atr_close(c));
    assert(!mach_port_deallocate(mach_task_self(),receive));
    assert(!mach_port_mod_refs(mach_task_self(),receive,MACH_PORT_RIGHT_RECEIVE,-1));
    printf("{\"mach_iosurface\":true,\"bytes\":65536,\"copies\":0,\"waits\":%" PRIu64
           ",\"wait_ns\":%" PRIu64 "}\n",stats.waits,stats.wait_ns);
}
