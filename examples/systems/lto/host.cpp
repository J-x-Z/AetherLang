// A capability known only after importing the Aether module selects the route.
// Keep the route outside the two timed regions.
#define BUILD_TAG 71017
#ifndef REFERENCE
#include <QueueKit.h>
struct Route { virtual uint32_t apply(uint32_t) const = 0; };
struct Current final : Route { uint32_t apply(uint32_t x) const override { return x; } };
struct Legacy final : Route { uint32_t apply(uint32_t x) const override { return ~x; } };
extern "C" __attribute__((noinline)) uint32_t aq_route(uint32_t x) {
    Current current;
    Legacy legacy;
    const Route *selected = &legacy;
    if (aq_version() == 1) selected = &current;
    return selected->apply(x);
}
#define ROUTE
#endif
#include "host.c"
