#ifndef AETHER_TRANSPORT_INTERNAL_H
#define AETHER_TRANSPORT_INTERNAL_H
#include "atransport.h"

typedef struct {
    ATransportDesc desc;
    uint64_t completed, serial;
    uint32_t borrowed, revoked;
} ATLease;
typedef struct ATEntry ATEntry;
enum { AT_NONE=0, AT_MAPPING, AT_FILE, AT_SURFACE };
struct ATEntry {
    ATLease lease;
    uint8_t *base;
    uint32_t type, anonymous;
    int fd;
    uint64_t device, inode;
    void *user;
    ATransportRetire retire;
    int32_t (*lock)(ATEntry *,uint32_t rights);
    int32_t (*unlock)(ATEntry *);
};
struct ATransport {
    ATransportStats stats;
    ATransportOffer offers[11];
    ATransportChannel channels[11];
    uint64_t epoch;
    uint32_t slots, sending;
    ATEntry table[];
};

int32_t atr_internal_desc(const ATransportDesc *);
int32_t atr_internal_check(const ATLease *,uint32_t,uint32_t);
int32_t atr_internal_validate(const ATLease *,const ATransportView *,const uint8_t *,uint64_t);
int32_t atr_internal_signal(ATLease *,uint64_t);
int32_t atr_internal_pending(const ATLease *);
int32_t atr_internal_compile(const ATransportOffer *,const ATransportOffer *,
    const ATransportRequest *,const ATransportRoute *,uint32_t,const ATransportOffer *,ATransportPlan *);
uint64_t atr_internal_now(void);
int32_t atr_internal_admit(ATransport *,const ATransportDesc *,ATEntry **);
void atr_internal_install(ATransport *,ATEntry *,const ATransportDesc *,unsigned type,int imported);
int32_t atr_internal_export(ATransport *,ATransportRef,unsigned type,ATEntry **);
void atr_internal_copy_stats(ATransport *,uint64_t copies,uint64_t bytes);
int32_t atr_internal_view(ATransport *,const ATransportView *,uint32_t rights,ATEntry **);
#endif
