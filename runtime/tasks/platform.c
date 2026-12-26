/* Socket, clock and thread ABI only. The Aether reactor owns admission,
 * framing, timers, dispatch, models, cleanup and cancellation policy. */
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#endif
#endif
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
typedef SOCKET endpoint;
typedef WSAPOLLFD poll_item;
typedef HANDLE thread_id;
#define BAD_SOCKET INVALID_SOCKET
#define socket_close closesocket
#define socket_poll WSAPoll
#define net_would_block(e) ((e)==WSAEWOULDBLOCK || (e)==WSAEINTR)
#define net_error() WSAGetLastError()
#else
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
typedef int endpoint;
typedef struct pollfd poll_item;
typedef pthread_t thread_id;
#define BAD_SOCKET (-1)
#define socket_close close
#define socket_poll poll
#define net_would_block(e) ((e)==EAGAIN || (e)==EWOULDBLOCK || (e)==EINTR)
#define net_error() errno
#endif
#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0
#endif
#define MAX_PEERS 128
#define MAX_THREADS 32

#ifdef _WIN32
static volatile LONG stopping;
static BOOL WINAPI stop_signal(DWORD kind) {
    if (kind!=CTRL_C_EVENT && kind!=CTRL_BREAK_EVENT) return FALSE;
    InterlockedExchange(&stopping,1);
    return TRUE;
}
int32_t at_watch_signals(void) {return SetConsoleCtrlHandler(stop_signal,TRUE)?0:-1;}
uint32_t at_stop_requested(void) {return (uint32_t)InterlockedCompareExchange(&stopping,0,0);}
#else
static volatile sig_atomic_t stopping;
static void stop_signal(int sig) {(void)sig;stopping=1;}
int32_t at_watch_signals(void) {
    struct sigaction action;
    memset(&action,0,sizeof(action));
    action.sa_handler=stop_signal;
    sigemptyset(&action.sa_mask);
    return sigaction(SIGINT,&action,NULL) || sigaction(SIGTERM,&action,NULL) ? -1 : 0;
}
uint32_t at_stop_requested(void) {return stopping!=0;}
#endif

uint64_t at_millis(void) {
#ifdef _WIN32
    return (uint64_t)GetTickCount64();
#else
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC,&ts)) abort();
    return (uint64_t)ts.tv_sec*1000+(uint64_t)ts.tv_nsec/1000000;
#endif
}

/* Fresh process namespace for local task IDs. This value is public and
 * is never used as a credential or as a cryptographic key. */
uint64_t at_namespace(void) {
#ifdef _WIN32
    LARGE_INTEGER t;
    if (!QueryPerformanceCounter(&t)) return 0;
    uint64_t ticks=(uint64_t)t.QuadPart, pid=GetCurrentProcessId();
#else
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC,&ts)) return 0;
    uint64_t ticks=(uint64_t)ts.tv_sec*1000000000+(uint64_t)ts.tv_nsec, pid=(uint64_t)getpid();
#endif
    return ((ticks^(pid*UINT64_C(11400714819323198485))) & ((UINT64_C(1)<<52)-1))+1;
}

static int nonblocking(endpoint s) {
#ifdef _WIN32
    u_long yes = 1;
    return ioctlsocket(s,FIONBIO,&yes)==0 && SetHandleInformation((HANDLE)s,HANDLE_FLAG_INHERIT,0);
#else
    int flags=fcntl(s,F_GETFL);
    if (flags<0 || fcntl(s,F_SETFL,flags|O_NONBLOCK) || fcntl(s,F_SETFD,FD_CLOEXEC)) return 0;
#ifdef SO_NOSIGPIPE
    int enable=1;
    if (setsockopt(s,SOL_SOCKET,SO_NOSIGPIPE,&enable,sizeof(enable))) return 0;
#endif
    return 1;
#endif
}

struct net {
    endpoint listener,peers[MAX_PEERS];
    uint32_t port,limit;
#ifndef _WIN32
    int notify[2];
#endif
};

void at_net_close(void *ctx) {
    struct net *n=ctx;
    if (!n) return;
    for (uint32_t j=0;j<n->limit;j++) if (n->peers[j]!=BAD_SOCKET) socket_close(n->peers[j]);
    if (n->listener!=BAD_SOCKET) socket_close(n->listener);
#ifdef _WIN32
    WSACleanup();
#else
    if (n->notify[0]>=0) close(n->notify[0]);
    if (n->notify[1]>=0) close(n->notify[1]);
#endif
    free(n);
}

static struct net *net_new(uint32_t limit) {
    if (!limit || limit>MAX_PEERS) return NULL;
    struct net *n=calloc(1,sizeof(*n));
    if (!n) return NULL;
    n->limit=limit;
    for (uint32_t j=0;j<limit;j++) n->peers[j]=BAD_SOCKET;
    n->listener=BAD_SOCKET;
#ifdef _WIN32
    WSADATA data;
    if (WSAStartup(MAKEWORD(2,2),&data)) {free(n);return NULL;}
#else
    n->notify[0]=n->notify[1]=-1;
    if (pipe(n->notify)) {at_net_close(n);return NULL;}
    for (int j=0;j<2;j++) {
        if (fcntl(n->notify[j],F_SETFL,O_NONBLOCK) || fcntl(n->notify[j],F_SETFD,FD_CLOEXEC)) {
            at_net_close(n);
            return NULL;
        }
    }
#endif
    return n;
}

static struct sockaddr_in local_addr(uint32_t port) {
    struct sockaddr_in addr;
    memset(&addr,0,sizeof(addr));
    addr.sin_family=AF_INET;
    addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    addr.sin_port=htons((uint16_t)port);
    return addr;
}
void *at_net_open(uint32_t port,uint32_t limit) {
    if (port>65535) return NULL;
    struct net *n=net_new(limit);
    if (!n) return NULL;
    n->listener=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
    if (n->listener==BAD_SOCKET || !nonblocking(n->listener)) goto fail;
    int one=1;
#ifdef _WIN32
    if (setsockopt(n->listener,SOL_SOCKET,SO_EXCLUSIVEADDRUSE,(const char *)&one,sizeof(one))) goto fail;
    int size=sizeof(struct sockaddr_in);
#else
    if (setsockopt(n->listener,SOL_SOCKET,SO_REUSEADDR,&one,sizeof(one))) goto fail;
    socklen_t size=sizeof(struct sockaddr_in);
#endif
    struct sockaddr_in addr=local_addr(port);
    if (bind(n->listener,(struct sockaddr *)&addr,sizeof(addr)) || listen(n->listener,(int)limit)
        || getsockname(n->listener,(struct sockaddr *)&addr,&size)) goto fail;
    n->port=ntohs(addr.sin_port);
    return n;
fail:
    at_net_close(n);
    return NULL;
}
/* Connection completion is signalled by writability OR error. The caller
 * remains responsible for its deadline, polling and closing the handle. */
void *at_net_dial(uint32_t port) {
    if (!port || port>65535) return NULL;
    struct net *n=net_new(1);
    if (!n) return NULL;
    n->port=port;
    endpoint fd=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
    n->peers[0]=fd;
    if (fd==BAD_SOCKET || !nonblocking(fd)) {at_net_close(n);return NULL;}
    struct sockaddr_in addr=local_addr(port);
    if (connect(fd,(struct sockaddr *)&addr,sizeof(addr))) {
        int e=net_error();
#ifdef _WIN32
        if (e==WSAEWOULDBLOCK || e==WSAEINPROGRESS) return n;
#else
        if (e==EINPROGRESS || e==EINTR) return n;
#endif
        at_net_close(n);
        return NULL;
    }
    return n;
}

int32_t at_dial_status(void *ctx) {
    struct net *n=ctx;
    if (!n || n->listener!=BAD_SOCKET || n->peers[0]==BAD_SOCKET) return -1;
    int error=0;
#ifdef _WIN32
    int length=sizeof(error);
#else
    socklen_t length=sizeof(error);
#endif
    return getsockopt(n->peers[0],SOL_SOCKET,SO_ERROR,(char *)&error,&length) || error ? -1 : 0;
}

uint32_t at_port(void *ctx) {return ((struct net *)ctx)->port;}
int32_t at_accept(void *ctx,uint32_t i) {
    struct net *n=ctx;
    if (i>=n->limit || n->listener==BAD_SOCKET || n->peers[i]!=BAD_SOCKET) return -1;
    endpoint fd=accept(n->listener,NULL,NULL);
    if (fd==BAD_SOCKET) {
        int e=net_error();
        return net_would_block(e)?0:-1;
    }
    if (!nonblocking(fd)) {socket_close(fd);return -1;}
    n->peers[i]=fd;
    return 1;
}
void at_disconnect(void *ctx,uint32_t i) {
    struct net *n=ctx;
    if (i<n->limit && n->peers[i]!=BAD_SOCKET) {
        socket_close(n->peers[i]);
        n->peers[i]=BAD_SOCKET;
    }
}
int32_t at_transfer(void *ctx,uint32_t i,uint8_t *buf,uint32_t size,uint32_t write_side) {
    struct net *n=ctx;
    if (!buf || !size || size>INT_MAX || i>=n->limit || n->peers[i]==BAD_SOCKET) return -1;
    endpoint fd=n->peers[i];
    int done=write_side?(int)send(fd,(const char *)buf,(int)size,MSG_NOSIGNAL)
                       :(int)recv(fd,(char *)buf,(int)size,0);
    if (done>=0) return done;
    int e=net_error();
    return net_would_block(e)?-2:-1;
}
void at_wake(void *ctx) {
#ifndef _WIN32
    struct net *n=ctx;
    uint8_t v=1;
    while (write(n->notify[1],&v,1)<0 && errno==EINTR) {}
#else
    (void)ctx;  /* bounded WSAPoll timeout */
#endif
}
/* want[] carries read/write interest on entry and flags 1/2/4 on return.
 * Errors and hangups are always visible. No descriptors leave this module. */
int32_t at_poll(void *ctx,uint8_t *want,uint32_t size,uint32_t admit,int32_t wait_ms) {
    struct net *n=ctx;
    if (!want || size!=n->limit || wait_ms<0 || wait_ms>60000) return -1;
    poll_item fds[MAX_PEERS+2];
    int indices[MAX_PEERS+2],count=0;
    if (admit) {
        if (n->listener==BAD_SOCKET) return -1;
        indices[count]=-1;
        fds[count++]=(poll_item){n->listener,POLLIN,0};
    }
#ifndef _WIN32
    indices[count]=-2;
    fds[count++]=(poll_item){n->notify[0],POLLIN,0};
#endif
    for (uint32_t j=0;j<size;j++) {
        if (n->peers[j]!=BAD_SOCKET && want[j]) {
            indices[count]=(int)j;
            fds[count++]=(poll_item){n->peers[j],(short)((want[j]&1?POLLIN:0)|(want[j]&2?POLLOUT:0)),0};
        }
        want[j]=0;
    }
#ifdef _WIN32
    if (!count) {Sleep((DWORD)wait_ms);return 0;}
#endif
    int ready=socket_poll(fds,(unsigned int)count,wait_ms);
    if (ready<0) {
        int e=net_error();
        return net_would_block(e)?0:-1;
    }
    int incoming=0;
    for (int j=0;j<count;j++) {
        short r=fds[j].revents;
        if (!r) continue;
        int i=indices[j];
        if (i==-1) {
            if (r&(POLLERR|POLLNVAL|POLLHUP)) return -1;
            incoming=1;
        }
#ifndef _WIN32
        else if (i==-2) {
            uint8_t buf[128];
            while (read(n->notify[0],buf,sizeof(buf))>0) {}
        }
#endif
        else if (i>=0) want[i]=(uint8_t)((r&POLLIN?1:0)|(r&POLLOUT?2:0)|(r&(POLLERR|POLLNVAL|POLLHUP)?4:0));
    }
    return incoming;
}


#ifndef AETHER_TASK_NET_ONLY
struct worker_arg {void *app;uint32_t id;};
struct group {
    uint32_t launched;
    thread_id workers[MAX_THREADS];
    struct worker_arg args[MAX_THREADS];
#ifdef _WIN32
    CRITICAL_SECTION mutex;
    CONDITION_VARIABLE changed;
#else
    pthread_mutex_t mutex;
    pthread_cond_t changed;
#endif
};
extern void aether_task_worker(void *,uint32_t);

#ifdef _WIN32
static DWORD WINAPI entry(LPVOID arg) {
#else
static void *entry(void *arg) {
#endif
    struct worker_arg *w=arg;
    aether_task_worker(w->app,w->id);
    return 0;
}
void *at_group_new(void) {
    struct group *g=calloc(1,sizeof(*g));
    if (!g) return NULL;
#ifdef _WIN32
    InitializeCriticalSection(&g->mutex);
    InitializeConditionVariable(&g->changed);
#else
    if (pthread_mutex_init(&g->mutex,NULL)) {free(g);return NULL;}
    if (pthread_cond_init(&g->changed,NULL)) {pthread_mutex_destroy(&g->mutex);free(g);return NULL;}
#endif
    return g;
}
int32_t at_launch(void *ctx,void *app,uint32_t count) {
    struct group *g=ctx;
    if (!g || !app || !count || count>MAX_THREADS || g->launched) return -1;
    while (g->launched<count) {
        uint32_t i=g->launched;
        g->args[i]=(struct worker_arg){app,i};
#ifdef _WIN32
        g->workers[i]=CreateThread(NULL,0,entry,&g->args[i],0,NULL);
        if (!g->workers[i]) return -1;
#else
        if (pthread_create(&g->workers[i],NULL,entry,&g->args[i])) return -1;
#endif
        g->launched++;
    }
    return 0;
}
void at_lock(void *ctx) {
    struct group *g=ctx;
#ifdef _WIN32
    EnterCriticalSection(&g->mutex);
#else
    if (pthread_mutex_lock(&g->mutex)) abort();
#endif
}
void at_unlock(void *ctx) {
    struct group *g=ctx;
#ifdef _WIN32
    LeaveCriticalSection(&g->mutex);
#else
    if (pthread_mutex_unlock(&g->mutex)) abort();
#endif
}
void at_wait(void *ctx) {
    struct group *g=ctx;
#ifdef _WIN32
    if (!SleepConditionVariableCS(&g->changed,&g->mutex,INFINITE)) abort();
#else
    if (pthread_cond_wait(&g->changed,&g->mutex)) abort();
#endif
}
void at_notify(void *ctx) {
    struct group *g=ctx;
#ifdef _WIN32
    WakeAllConditionVariable(&g->changed);
#else
    if (pthread_cond_broadcast(&g->changed)) abort();
#endif
}
/* The owner first signals shutdown under the mutex. Join every worker,
 * including those created before a partial launch failure, before teardown. */
void at_join_free(void *ctx) {
    struct group *g=ctx;
    if (!g) return;
    for (uint32_t i=0;i<g->launched;i++) {
#ifdef _WIN32
        if (WaitForSingleObject(g->workers[i],INFINITE)!=WAIT_OBJECT_0) abort();
        CloseHandle(g->workers[i]);
#else
        if (pthread_join(g->workers[i],NULL)) abort();
#endif
    }
#ifdef _WIN32
    DeleteCriticalSection(&g->mutex);
#else
    pthread_cond_destroy(&g->changed);
    pthread_mutex_destroy(&g->mutex);
#endif
    free(g);
}
#endif
