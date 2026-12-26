/* Optional one-consumer, auto-reset event. A coalesced signal survives the
 * interval between a last failed poll and entering the system wait. */
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include "asys_queue.h"
#include <stdlib.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
struct AQSignal { HANDLE event; };

AQSignal *aq_signal_new(void) {
    AQSignal *s = malloc(sizeof(*s));
    if (!s) return NULL;
    s->event = CreateEventW(NULL, FALSE, FALSE, NULL);
    if (!s->event) { free(s); return NULL; }
    return s;
}
int32_t aq_signal_raise(AQSignal *s) {
    if (!s) return AQ_INVALID;
    return SetEvent(s->event) ? AQ_OK : AQ_SYSTEM;
}
int32_t aq_signal_wait(AQSignal *s, uint32_t ms) {
    if (!s) return AQ_INVALID;
    DWORD result = WaitForSingleObject(s->event, ms);
    if (result == WAIT_OBJECT_0) return AQ_OK;
    return result == WAIT_TIMEOUT ? AQ_TIMEOUT : AQ_SYSTEM;
}
void aq_signal_drop(AQSignal *s) {
    if (s) { CloseHandle(s->event); free(s); }
}
#else
#include <errno.h>
#include <pthread.h>
#include <time.h>

struct AQSignal {
    pthread_mutex_t lock;
    pthread_cond_t cond;
    int pending;
};

AQSignal *aq_signal_new(void) {
    AQSignal *s = calloc(1, sizeof(*s));
    if (!s) return NULL;
    if (pthread_mutex_init(&s->lock, NULL)) { free(s); return NULL; }
    if (pthread_cond_init(&s->cond, NULL)) {
        pthread_mutex_destroy(&s->lock);
        free(s);
        return NULL;
    }
    return s;
}
int32_t aq_signal_raise(AQSignal *s) {
    if (!s) return AQ_INVALID;
    if (pthread_mutex_lock(&s->lock)) return AQ_SYSTEM;
    int rc = 0;
    if (!s->pending) {
        s->pending = 1;
        rc = pthread_cond_signal(&s->cond);
    }
    pthread_mutex_unlock(&s->lock);
    return rc ? AQ_SYSTEM : AQ_OK;
}
int32_t aq_signal_wait(AQSignal *s, uint32_t ms) {
    if (!s) return AQ_INVALID;
    struct timespec deadline;
    if (ms != UINT32_MAX) {
        if (clock_gettime(CLOCK_REALTIME, &deadline)) return AQ_SYSTEM;
        deadline.tv_sec += ms / 1000;
        deadline.tv_nsec += (long)(ms % 1000) * 1000000;
        if (deadline.tv_nsec >= 1000000000) {
            ++deadline.tv_sec;
            deadline.tv_nsec -= 1000000000;
        }
    }
    if (pthread_mutex_lock(&s->lock)) return AQ_SYSTEM;
    int rc = 0;
    while (!s->pending && rc == 0) {
        rc = ms == UINT32_MAX ? pthread_cond_wait(&s->cond, &s->lock)
                             : pthread_cond_timedwait(&s->cond, &s->lock, &deadline);
    }
    if (s->pending) { s->pending = 0; rc = 0; }
    pthread_mutex_unlock(&s->lock);
    if (rc == ETIMEDOUT) return AQ_TIMEOUT;
    return rc ? AQ_SYSTEM : AQ_OK;
}
void aq_signal_drop(AQSignal *s) {
    if (!s) return;
    pthread_cond_destroy(&s->cond);
    pthread_mutex_destroy(&s->lock);
    free(s);
}
#endif
