// C11 host caller, callee and independent predictions. Padding is not data.
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { uint8_t tag; int32_t delta; double weight; } Sample;
typedef struct { uint16_t channel; Sample sample; int64_t sequence; uint8_t last; } Packet;
extern size_t probe_layout(int32_t index);
extern Packet probe_packet(Packet input, int32_t swap);

static const struct { const char *name; size_t value; } layout[] = {
    {"sizeof(Sample)", sizeof(Sample)}, {"alignof(Sample)", _Alignof(Sample)},
    {"Sample.tag", offsetof(Sample, tag)}, {"Sample.delta", offsetof(Sample, delta)},
    {"Sample.weight", offsetof(Sample, weight)},
    {"sizeof(Packet)", sizeof(Packet)}, {"alignof(Packet)", _Alignof(Packet)},
    {"Packet.channel", offsetof(Packet, channel)}, {"Packet.sample", offsetof(Packet, sample)},
    {"Packet.sequence", offsetof(Packet, sequence)}, {"Packet.last", offsetof(Packet, last)}
};

static int32_t events[4];
static size_t count;

int32_t record_event(int32_t code) {
    if (count < 4) events[count] = code;
    ++count;
    return code;
}

Sample adjust(Sample value) {
    record_event(3);
    value.tag += 2;
    value.delta = (int32_t)(2LL * value.delta + 3);
    value.weight *= 2;
    return value;
}

static uint64_t bits(double d) {
    uint64_t u;
    _Static_assert(sizeof d == sizeof u, "requires binary64");
    memcpy(&u, &d, sizeof u);
    return u;
}

typedef struct { const char *field; uint64_t expected, observed; } Mismatch;

static Mismatch compare(int n, int swap) {
    Packet in = {513, {207, n, n * 0.25}, INT64_C(5000000000), 193};
    count = 0;
    Packet out = probe_packet(in, swap);
    // Derive the expected fields directly from n. Do not call adjust or
    // compare object representations that may contain indeterminate padding.
#define CHECK(field, want, got) do { \
    uint64_t a = (uint64_t)(want), b = (uint64_t)(got); \
    if (a != b) return (Mismatch){field, a, b}; \
} while (0)
    CHECK("channel", 513, out.channel);
    CHECK("tag", 209, out.sample.tag);
    CHECK("delta", n + 3, out.sample.delta);
    CHECK("weight.bits", bits(n * 0.5 + 0.25), bits(out.sample.weight));
    CHECK("sequence", n < 0 ? INT64_C(4999999999) : INT64_C(5000000001), out.sequence);
    CHECK("last", 193, out.last);
    CHECK("events.length", n < 0 ? 4 : 3, count);
    CHECK("events[0]", 1, events[0]);
    CHECK("events[1]", 2, events[1]);
    CHECK("events[2]", 3, events[2]);
    if (n < 0) CHECK("events[3]", 4, events[3]);
#undef CHECK
    return (Mismatch){0};
}

enum { EXHAUSTIVE, COUNTEREXAMPLE, INSUFFICIENT };
static int check(const char *mode, int lo, int hi, int budget) {
    int swap = strcmp(mode, "swap") == 0;
    int checked = 0;
    Mismatch diff = {0};
    size_t index;
    for (index = 0; index < sizeof layout / sizeof *layout; ++index) {
        size_t observed = probe_layout((int32_t)index);
        if (observed != layout[index].value) {
            diff = (Mismatch){layout[index].name, layout[index].value, observed};
            break; // Incompatible layouts make the by-value call unsafe.
        }
    }
    int n = lo;
    while (!diff.field && n <= hi && checked < budget) {
        diff = compare(n, swap);
        ++checked;
        if (!diff.field) ++n;
    }
    int status = diff.field ? COUNTEREXAMPLE : n <= hi ? INSUFFICIENT : EXHAUSTIVE;
    printf("{\"schema\":\"aether.equiv/1\",\"object\":\"compiler\","
           "\"compiler\":\"" COMPILER "\",\"backend\":\"" BACKEND "\",\"opt\":\"" OPT "\","
           "\"case\":\"%s\",\"domain\":{\"delta_min\":%d,\"delta_max\":%d,\"swap\":%d},"
           "\"assumptions\":\"host C ABI, binary64, fixed Packet(n), padding excluded\","
           "\"reference\":\"independent C11 oracle\","
           "\"method\":\"C layout, bidirectional by-value FFI, exact fields and ordered calls\","
           "\"abs_tol\":0,\"rel_tol\":0,\"seed\":null,"
           "\"scope\":{\"layout_matches\":%zu,\"checked\":%d,\"budget\":%d},"
           "\"status\":\"%s\",\"counterexample\":",
           mode, lo, hi, swap, index, checked, budget,
           status == EXHAUSTIVE ? "exhaustive" : diff.field ? "counterexample" : "insufficient");
    if (diff.field) {
        printf("{\"n\":%d,\"observable\":\"%s\",\"expected\":\"0x%llx\","
               "\"observed\":\"0x%llx\",\"replay\":\"./" COMPILER "-" BACKEND "-" OPT " %s %d\"",
               n, diff.field, (unsigned long long)diff.expected,
               (unsigned long long)diff.observed, mode, n);
        if (strncmp(diff.field, "events", 6) == 0) {
            printf(",\"return_equal\":true,\"expected_events\":%s,\"observed_events\":[",
                   n < 0 ? "[1,2,3,4]" : "[1,2,3]");
            for (size_t i = 0; i < count && i < 4; ++i) printf("%s%d", i ? "," : "", (int)events[i]);
            printf("],\"event_count\":%zu", count);
        }
        printf("}");
    } else {
        printf("null");
    }
    if (status == INSUFFICIENT) printf(",\"reason\":\"input budget exhausted\",\"first_unchecked\":%d", n);
    puts("}");
    if (status == COUNTEREXAMPLE && swap &&
        (strcmp(diff.field, "events[0]") || n != 0 || count != 3 ||
         events[0] != 2 || events[1] != 1 || events[2] != 3)) return 3;
    return status;
}

int main(int argc, char **argv) {
    if (argc == 3) {
        char *end;
        long n = strtol(argv[2], &end, 10);
        if (end == argv[2] || *end || n < -8 || n > 9 ||
            (strcmp(argv[1], "same") && strcmp(argv[1], "swap") && strcmp(argv[1], "budget"))) return 3;
        return check(argv[1], (int)n, (int)n, 1);
    }
    if (argc != 1) return 3;
    int positive = check("same", -8, 8, 17);
    int negative = check("swap", 0, 0, 1);
    int boundary = check("budget", -8, 9, 17);
    return positive != EXHAUSTIVE || negative != COUNTEREXAMPLE || boundary != INSUFFICIENT;
}
