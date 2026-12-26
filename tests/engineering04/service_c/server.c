/* Single-client loopback timing oracle. One worker plus one socket thread.
 * Understands only the benchmark's canonical infer line and stop command. */
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <math.h>
#include <netinet/in.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#include "model.h"

static double weights[13];
static struct batch job;
static pthread_mutex_t gate=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed=PTHREAD_COND_INITIALIZER;
static int pending;

static void *worker(void *unused) {
    (void)unused;
    pthread_mutex_lock(&gate);
    for (;;) {
        while (pending==0) pthread_cond_wait(&changed,&gate);
        if (pending<0) break;
        pthread_mutex_unlock(&gate);
        infer(weights,&job);
        pthread_mutex_lock(&gate);
        pending=0;
        pthread_cond_signal(&changed);
    }
    pthread_mutex_unlock(&gate);
    return NULL;
}

static int parse(char *s) {
    static const char prefix[]="{\"op\":\"infer\",\"x\":[";
    if (strncmp(s,prefix,sizeof(prefix)-1)!=0) return 0;
    s+=sizeof(prefix)-1;
    job.count=0;
    for (;;) {
        if (job.count==16 || *s!='[') return 0;
        for (int col=0;col<2;++col) {
            ++s;
            char *end;
            double v=strtod(s,&end);
            if (s==end || !isfinite(v) || fabs(v)>1e6 || *end!=(col ? ']' : ',')) return 0;
            job.x[2*job.count+col]=v;
            s=end;
        }
        ++job.count;
        if (*++s!=',') return !strcmp(s,"]}\n");
        ++s;
    }
}
static int transmit(int peer,const char *s) {
    size_t left=strlen(s);
    while (left) {
        ssize_t n=send(peer,s,left,0);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) return 0;
        left-=(size_t)n;
        s+=n;
    }
    return 1;
}
static int handle(int peer,int id) {
    char buf[4096];
    size_t used=0;
    while (used<2048) {
        ssize_t n=recv(peer,buf+used,2048-used,0);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) return -1;
        used+=(size_t)n;
        if (buf[used-1]=='\n') break;
    }
    buf[used]=0;
    if (memchr(buf,0,used)) return -1;
    if (!strcmp(buf,"{\"op\":\"stop\"}\n")) return transmit(peer,"{\"status\":\"draining\"}\n") ? 0 : -1;
    if (!parse(buf)) return -1;
    pthread_mutex_lock(&gate);
    pending=1;
    pthread_cond_signal(&changed);
    pthread_mutex_unlock(&gate);
    snprintf(buf,sizeof(buf),"{\"status\":\"queued\",\"epoch\":1000000000000000,\"id\":%d,\"slot\":0,\"version\":1}\n",id);
    if (!transmit(peer,buf)) return -1;
    pthread_mutex_lock(&gate);
    while (pending) pthread_cond_wait(&changed,&gate);
    pthread_mutex_unlock(&gate);
    int offset=snprintf(buf,sizeof(buf),"{\"status\":\"ok\",\"id\":%d,\"version\":1,\"width\":3,\"completed\":%d,\"p\":[",id,job.count);
    for (int i=0;i<job.count*4;++i) {
        double v=i<job.count ? job.p[i] : job.z[i-job.count];
        const char *sep=i==0 ? "" : i==job.count ? "],\"z\":[" : ",";
        if (offset<0 || (size_t)offset>=sizeof(buf)) return -1;
        int n=snprintf(buf+offset,sizeof(buf)-(size_t)offset,"%s%.17g",sep,v);
        if (n<=0 || (size_t)n>=sizeof(buf)-(size_t)offset) return -1;
        offset+=n;
    }
    if ((size_t)offset+4>sizeof(buf)) return -1;
    memcpy(buf+offset,"]}\n",4);
    return transmit(peer,buf) ? 1 : -1;
}

int main(int argc,char **argv) {
    if (argc!=2) return 2;
    FILE *f=fopen(argv[1],"rb");
    if (!f) return 2;
    size_t count=fread(weights,sizeof(double),13,f);
    int tail=fgetc(f);
    if (fclose(f) || count!=13 || tail!=EOF) return 2;
    signal(SIGPIPE,SIG_IGN);
    int fd=socket(AF_INET,SOCK_STREAM,0);
    struct sockaddr_in addr={0};
    addr.sin_family=AF_INET;
    if (inet_pton(AF_INET,"127.0.0.1",&addr.sin_addr)!=1) return 3;
    socklen_t len=sizeof(addr);
    if (fd<0 || bind(fd,(struct sockaddr *)&addr,len) || listen(fd,16) ||
        getsockname(fd,(struct sockaddr *)&addr,&len)) return 3;
    pthread_t thread;
    if (pthread_create(&thread,NULL,worker,NULL)) return 4;
    printf("{\"host\":\"127.0.0.1\",\"port\":%u,\"workers\":1}\n",(unsigned)ntohs(addr.sin_port));
    fflush(stdout);
    int id=0;
    for (;;) {
        int peer=accept(fd,NULL,NULL);
        if (peer<0) return 5;
        struct timeval timeout={2,0};
        if (setsockopt(peer,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof(timeout)) ||
            setsockopt(peer,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof(timeout))) return 6;
        int status=handle(peer,id+1);
        close(peer);
        if (status<0) return 7;
        if (!status) break;
        ++id;
    }
    close(fd);
    pthread_mutex_lock(&gate);
    pending=-1;
    pthread_cond_signal(&changed);
    pthread_mutex_unlock(&gate);
    if (pthread_join(thread,NULL)) return 8;
    printf("{\"completed\":%d}\n",id);
    return 0;
}
