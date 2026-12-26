#include "acommit.h"
#ifdef __cplusplus
#include "protocol.hpp"
#else
#include "protocol.h"
#endif
#include <assert.h>
#include <stdio.h>
#include <string.h>

static void validate(const char *path, int ok) {
    uint8_t data[ASC_MAX_BYTES + 64], out[ASC_MAX_BYTES + 64];
    FILE *file = fopen(path, "rb");
    assert(file);
    size_t n = fread(data+1, 1, sizeof data - 1, file);
    assert(feof(file) && !ferror(file) && fclose(file)==0);
    uint8_t *src = data + 1; /* deliberately unaligned */
    ASCCommit record, old;
    memset(&record, 0x55, sizeof record);
    old = record;
    int rc = asc_decode(src, (uint32_t)n, &record);
    ASCCommit staging;
    ASCChannel q={UINT64_C(0x876543210abcdef1),0};
    ASCReceipt receipt={11,12,13};
    if (!ok) {
        assert(rc < 0 && memcmp(&old, &record, sizeof old)==0);
        assert(asc_prepare(&q,src,(uint32_t)n,&staging,&receipt)==rc && !q.last);
        assert(receipt.session==11 && receipt.previous==12 && receipt.serial==13);
        return;
    }
    assert(rc==0 && record.serial && n==72+16*record.damage_count);
    q.session=record.session;
    assert(!asc_prepare(&q,src,(uint32_t)n,&staging,&receipt) && !q.last);
    assert(!memcmp(&staging,&record,n));
    ASCReceipt retry;
    assert(!asc_prepare(&q,src,(uint32_t)n,&staging,&retry) && !q.last);
    assert(!asc_finish(&q,&retry) && q.last==record.serial);
    assert(asc_finish(&q,&receipt)==ASC_ORDER);
    assert(asc_prepare(&q,src,(uint32_t)n,&staging,&retry)==ASC_ORDER);
    q.session=record.session^1;
    assert(asc_finish(&q,&receipt)==ASC_STALE && q.last==record.serial);
    ASCChannel ch = {record.session, 0};
    assert(!asc_check(&ch, &record) && !ch.last);
    assert(!asc_accept(&ch, &record) && ch.last==record.serial);
    assert(asc_accept(&ch, &record)==ASC_ORDER && ch.last==record.serial);
    ch.session ^= 1;
    assert(asc_accept(&ch, &record)==ASC_STALE && ch.last==record.serial);
    uint32_t written = 99;
    memset(out, 0xa5, sizeof out);
    assert(asc_encode(&record, out, (uint32_t)n-1, &written)==ASC_RANGE && written==99);
    for (size_t i=0; i<sizeof out; ++i) assert(out[i]==0xa5);
    assert(!asc_encode(&record, out+1, (uint32_t)n, &written));
    assert(out[0]==0xa5 && out[n+1]==0xa5 && written==n && !memcmp(out+1,src,n));
    for (size_t i=0; i<n; ++i) {
        old=record;
        assert(asc_decode(src,(uint32_t)i,&old)<0 && !memcmp(&old,&record,sizeof old));
        assert(asc_prepare(&ch,src,(uint32_t)i,&staging,&receipt)==ASC_FORMAT);
    }
    assert(!asc_encode(&record,(uint8_t *)&record,sizeof record,&written));
    assert(!asc_decode((uint8_t *)&record,written,&record));
    /* Compare host values against a second, generated APR1 codec. */
    APProfile p=ap_surface_profile();
    APMeta meta={0,0,0,0};
    APFrame frame;
    ap_surface_msg_commit msg, decoded;
    memcpy(&msg, &record, sizeof msg);
    const uint8_t *tail=src+72;
#ifdef __cplusplus
    assert(!ap_surface::commit_codec::encode(p,meta,msg,tail,(uint32_t)n-72,out,sizeof out,written));
    assert(!ap_surface::commit_codec::decode(p,out,written,decoded,frame));
#else
    assert(!ap_surface_encode_commit(&p,&meta,&msg,tail,(uint32_t)n-72,out,sizeof out,&written));
    assert(!ap_surface_decode_commit(&p,out,written,&decoded,&frame));
#endif
    assert(frame.fixed_bytes==72 && written==n+56 && frame.tail_bytes==n-72);
    assert(!memcmp(&decoded,&msg,sizeof msg) && !memcmp(src,out+56,n));
}

int main(int argc, char **argv) {
    assert(asc_abi()==ASC_ABI && sizeof(ASCCommit)==1096 && offsetof(ASCCommit,damage)==72);
    assert(argc>2);
    for (int i=1; i<argc; ++i) {
        const char *name=strrchr(argv[i],'/');
        validate(argv[i],!strncmp(name?name+1:argv[i],"valid-",6));
    }
    return 0;
}
