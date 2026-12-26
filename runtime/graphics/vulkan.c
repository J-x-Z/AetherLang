// Compute-only Vulkan adapter for trusted devicec graphics shaders.
// The host serializes access to the context and its queue. Slots recycle
// descriptors, command buffers, mappings and fences across frame handles.
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif
#include "gfx_vulkan.h"
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <time.h>
#endif

enum { CONTEXT = 1, BUFFER, PIPELINE, FRAME };
enum { RECORDING, SUBMITTED, RETIRED };
typedef struct { uint32_t kind, refs; } Object;
typedef struct {
    VkBuffer buffer;
    VkDeviceMemory memory;
    void *map;
    uint64_t bytes;
} Storage;
typedef struct { uint32_t fault, count[7]; } Metadata;
_Static_assert(sizeof(Metadata) == 32, "devicec AdMeta");
typedef struct { ag_vk_view views[3]; } Use;

typedef struct {
    VkDescriptorPool pool;
    VkDescriptorSet *sets;
    VkCommandBuffer command;
    VkFence fence;
    VkQueryPool queries;
    Storage control;
    Use *uses;
    ag_vk_pipeline **pipelines;
    ag_vk_pipeline *bound;
    uint32_t pipeline_count, pipeline_capacity, barrier_start, busy;
} Slot;

struct ag_vk_context {
    Object object;
    ag_vk_host host;
    ag_vk_caps caps;
    ag_vk_stats stats;
    VkPhysicalDeviceMemoryProperties memory;
    VkDescriptorSetLayout descriptors;
    VkPipelineLayout layout;
    VkPipelineCache cache;
    VkCommandPool commands;
    ag_vk_buffer *buffers;
    Slot *slots;
    uint64_t stride, meta_offset;
    double timestamp_period;
    VkResult last;
    int lost;
};
struct ag_vk_buffer {
    Object object;
    ag_vk_context *ctx;
    ag_vk_buffer *next;
    Storage storage;
    uint32_t uses;
};
struct ag_vk_pipeline {
    Object object;
    ag_vk_context *ctx;
    VkPipeline pipeline;
    uint64_t recorded_in; /* one bit per context slot */
};
struct ag_vk_frame {
    Object object;
    ag_vk_context *ctx;
    Slot *slot;
    uint32_t state;
    uint64_t start;
    ag_vk_timing timing;
};

static uint64_t now_ns(void) {
#ifdef _WIN32
    LARGE_INTEGER frequency, value;
    QueryPerformanceFrequency(&frequency);
    QueryPerformanceCounter(&value);
    return (uint64_t)((double)value.QuadPart * 1e9 / frequency.QuadPart);
#else
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000u + t.tv_nsec;
#endif
}

uint32_t ag_vk_abi(void) { return AG_VK_ABI; }
const char *ag_vk_strerror(int32_t status) {
    switch (status) {
        case AG_VK_OK: return "completed";
        case AG_VK_PENDING: return "pending";
        case AG_VK_BUSY: return "resource busy";
        case AG_VK_ARGUMENT: return "invalid argument or context";
        case AG_VK_DEVICE: return "Vulkan device or queue unavailable";
        case AG_VK_MEMORY: return "allocation failed";
        case AG_VK_COMPILE: return "Vulkan pipeline creation failed";
        case AG_VK_BOUNDS: return "invalid range";
        case AG_VK_ALIAS: return "overlapping bindings";
        case AG_VK_STATE: return "invalid frame state";
        case AG_VK_GPU: return "Vulkan command failed";
        case AG_VK_FAULT: return "devicec kernel fault";
        case AG_VK_UNSUPPORTED: return "unsupported resource or configuration";
        case AG_VK_ALIGNMENT: return "unaligned storage buffer view";
        default: return "unknown Vulkan status";
    }
}

static int32_t fail(ag_vk_context *c, VkResult result, int32_t status) {
    c->last = result;
    if (result == VK_ERROR_DEVICE_LOST) c->lost = 1;
    if (result == VK_ERROR_OUT_OF_DEVICE_MEMORY || result == VK_ERROR_OUT_OF_HOST_MEMORY)
        return AG_VK_MEMORY;
    if (result == VK_ERROR_FEATURE_NOT_PRESENT) return AG_VK_UNSUPPORTED;
    return status;
}
int32_t ag_vk_last_result(ag_vk_context *c) {
    return c ? (int32_t)c->last : (int32_t)VK_ERROR_INITIALIZATION_FAILED;
}
#define TRY(operation) do { VkResult r_ = (operation); if (r_ != VK_SUCCESS) return r_; } while (0)

static int has_extension(VkPhysicalDevice physical, const char *name) {
    uint32_t count = 0;
    VkResult status = physical ? vkEnumerateDeviceExtensionProperties(physical, NULL, &count, NULL)
                               : vkEnumerateInstanceExtensionProperties(NULL, &count, NULL);
    if (status != VK_SUCCESS || !count) return 0;
    VkExtensionProperties *props = calloc(count, sizeof *props);
    if (!props) return 0;
    status = physical ? vkEnumerateDeviceExtensionProperties(physical, NULL, &count, props)
                      : vkEnumerateInstanceExtensionProperties(NULL, &count, props);
    int found = 0;
    if (status == VK_SUCCESS)
        for (uint32_t i = 0; i < count; ++i)
            if (!strcmp(name, props[i].extensionName)) { found = 1; break; }
    free(props);
    return found;
}

static VkResult configure_gpu(ag_vk_context *c, VkPhysicalDevice physical, int borrowed) {
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(physical, &props);
    VkPhysicalDeviceLimits *limits = &props.limits;
    if ((!borrowed && props.deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU) ||
        limits->maxComputeWorkGroupInvocations < 64 || limits->maxComputeWorkGroupSize[0] < 64 ||
        limits->maxPerStageDescriptorStorageBuffers < 5 || limits->maxDescriptorSetStorageBuffers < 5)
        return VK_ERROR_FEATURE_NOT_PRESENT;
    uint32_t count = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &count, NULL);
    if (!count) return VK_ERROR_FEATURE_NOT_PRESENT;
    VkQueueFamilyProperties *families = calloc(count, sizeof *families);
    if (!families) return VK_ERROR_OUT_OF_HOST_MEMORY;
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &count, families);
    uint32_t family = borrowed ? c->host.family : 0;
    while (family < count &&
           (!families[family].queueCount || !(families[family].queueFlags & VK_QUEUE_COMPUTE_BIT))) {
        if (borrowed) { family = count; break; }
        ++family;
    }
    if (family >= count) {
        free(families);
        return VK_ERROR_FEATURE_NOT_PRESENT;
    }
    c->caps.timestamp_bits = families[family].timestampValidBits;
    free(families);
    c->host.physical = physical;
    c->host.family = family;
    c->caps.alignment_bytes = limits->minStorageBufferOffsetAlignment;
    if (c->caps.alignment_bytes < 4) c->caps.alignment_bytes = 4;
    c->caps.max_range_bytes = limits->maxStorageBufferRange;
    c->caps.max_groups_x = limits->maxComputeWorkGroupCount[0];
    c->caps.max_groups_y = limits->maxComputeWorkGroupCount[1];
    c->caps.vendor = props.vendorID;
    c->caps.device = props.deviceID;
    c->caps.driver = props.driverVersion;
    c->caps.api = props.apiVersion;
    memcpy(c->caps.name, props.deviceName, sizeof c->caps.name);
    c->timestamp_period = limits->timestampPeriod;
    if (!(c->timestamp_period > 0) || c->caps.timestamp_bits > 64) c->caps.timestamp_bits = 0;
    vkGetPhysicalDeviceMemoryProperties(physical, &c->memory);
    return VK_SUCCESS;
}

static VkResult create_host(ag_vk_context *c) {
    VkApplicationInfo app = {.sType=VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName="Aether Graphics", .apiVersion=VK_API_VERSION_1_0};
    const char *extensions[2];
    VkInstanceCreateInfo instance = {.sType=VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
        .pApplicationInfo=&app, .ppEnabledExtensionNames=extensions};
    if (has_extension(VK_NULL_HANDLE, VK_KHR_GET_PHYSICAL_DEVICE_PROPERTIES_2_EXTENSION_NAME))
        extensions[instance.enabledExtensionCount++] = VK_KHR_GET_PHYSICAL_DEVICE_PROPERTIES_2_EXTENSION_NAME;
#ifdef VK_KHR_portability_enumeration
    if (has_extension(VK_NULL_HANDLE, VK_KHR_PORTABILITY_ENUMERATION_EXTENSION_NAME)) {
        extensions[instance.enabledExtensionCount++] = VK_KHR_PORTABILITY_ENUMERATION_EXTENSION_NAME;
        instance.flags |= VK_INSTANCE_CREATE_ENUMERATE_PORTABILITY_BIT_KHR;
    }
#endif
    TRY(vkCreateInstance(&instance, NULL, &c->host.instance));
    uint32_t count = 0;
    TRY(vkEnumeratePhysicalDevices(c->host.instance, &count, NULL));
    if (!count) return VK_ERROR_FEATURE_NOT_PRESENT;
    VkPhysicalDevice *devices = calloc(count, sizeof *devices);
    if (!devices) return VK_ERROR_OUT_OF_HOST_MEMORY;
    VkResult status = vkEnumeratePhysicalDevices(c->host.instance, &count, devices);
    if (status == VK_SUCCESS) {
        status = VK_ERROR_FEATURE_NOT_PRESENT;
        for (uint32_t i = 0; i < count && status == VK_ERROR_FEATURE_NOT_PRESENT; ++i)
            status = configure_gpu(c, devices[i], 0);
    }
    free(devices);
    if (status != VK_SUCCESS) return status;
    const float priority = 1.0f;
    VkDeviceQueueCreateInfo queue = {.sType=VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex=c->host.family, .queueCount=1, .pQueuePriorities=&priority};
    VkDeviceCreateInfo device = {.sType=VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount=1, .pQueueCreateInfos=&queue};
    const char *subset = "VK_KHR_portability_subset";
    if (has_extension(c->host.physical, subset)) {
        device.enabledExtensionCount = 1;
        device.ppEnabledExtensionNames = &subset;
    }
    TRY(vkCreateDevice(c->host.physical, &device, NULL, &c->host.device));
    vkGetDeviceQueue(c->host.device, c->host.family, 0, &c->host.queue);
    return c->host.queue ? VK_SUCCESS : VK_ERROR_INITIALIZATION_FAILED;
}

static void free_storage(VkDevice d, Storage *s) {
    if (s->memory && s->map) vkUnmapMemory(d, s->memory);
    vkDestroyBuffer(d, s->buffer, NULL);
    vkFreeMemory(d, s->memory, NULL);
}
static VkResult create_storage(ag_vk_context *c, uint64_t bytes, Storage *s) {
    VkDevice d = c->host.device;
    VkBufferCreateInfo info = {.sType=VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size=bytes,
        .usage=VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, .sharingMode=VK_SHARING_MODE_EXCLUSIVE};
    TRY(vkCreateBuffer(d, &info, NULL, &s->buffer));
    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(d, s->buffer, &req);
    const VkMemoryPropertyFlags need = VK_MEMORY_PROPERTY_HOST_COHERENT_BIT | VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT;
    uint32_t type = UINT32_MAX;
    for (uint32_t i = 0; i < c->memory.memoryTypeCount; ++i) {
        VkMemoryPropertyFlags flags = c->memory.memoryTypes[i].propertyFlags;
        if (!(req.memoryTypeBits & (1u << i)) || (flags & need) != need) continue;
        type = i;
        if (flags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) break;
    }
    if (type == UINT32_MAX) return VK_ERROR_FEATURE_NOT_PRESENT;
    VkMemoryAllocateInfo alloc = {.sType=VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize=req.size, .memoryTypeIndex=type};
    TRY(vkAllocateMemory(d, &alloc, NULL, &s->memory));
    TRY(vkBindBufferMemory(d, s->buffer, s->memory, 0));
    TRY(vkMapMemory(d, s->memory, 0, bytes, 0, &s->map));
    s->bytes = bytes;
    return VK_SUCCESS;
}

static void destroy_slot(ag_vk_context *c, Slot *s) {
    VkDevice d = c->host.device;
    if (s->command) vkFreeCommandBuffers(d, c->commands, 1, &s->command);
    vkDestroyQueryPool(d, s->queries, NULL);
    vkDestroyFence(d, s->fence, NULL);
    vkDestroyDescriptorPool(d, s->pool, NULL);
    free_storage(d, &s->control);
    free(s->sets);
    free(s->uses);
    free(s->pipelines);
    memset(s, 0, sizeof *s);
}

static VkResult create_slot(ag_vk_context *c, Slot *s) {
    VkDevice d = c->host.device;
    uint32_t capacity = c->caps.max_dispatches;
    s->sets = calloc(capacity, sizeof *s->sets);
    s->uses = calloc(capacity, sizeof *s->uses);
    s->pipeline_capacity = capacity;
    s->pipelines = calloc(capacity, sizeof *s->pipelines);
    if (!s->sets || !s->uses || !s->pipelines) return VK_ERROR_OUT_OF_HOST_MEMORY;
    VkCommandBufferAllocateInfo cmd = {.sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool=c->commands, .level=VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount=1};
    TRY(vkAllocateCommandBuffers(d, &cmd, &s->command));
    VkFenceCreateInfo fence = {.sType=VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    TRY(vkCreateFence(d, &fence, NULL, &s->fence));
    if (c->caps.timestamp_bits) {
        VkQueryPoolCreateInfo queries = {.sType=VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
            .queryType=VK_QUERY_TYPE_TIMESTAMP, .queryCount=2};
        TRY(vkCreateQueryPool(d, &queries, NULL, &s->queries));
    }
    VkDescriptorPoolSize size = {.type=VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount=capacity*5};
    VkDescriptorPoolCreateInfo pool = {.sType=VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .maxSets=capacity, .poolSizeCount=1, .pPoolSizes=&size};
    TRY(vkCreateDescriptorPool(d, &pool, NULL, &s->pool));
    VkDescriptorSetLayout layouts[AG_VK_MAX_DISPATCHES];
    for (uint32_t i = 0; i < capacity; ++i) layouts[i] = c->descriptors;
    VkDescriptorSetAllocateInfo sets = {.sType=VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool=s->pool, .descriptorSetCount=capacity, .pSetLayouts=layouts};
    TRY(vkAllocateDescriptorSets(d, &sets, s->sets));
    TRY(create_storage(c, c->stride*capacity, &s->control));
    c->stats.control_bytes += s->control.bytes;
    return VK_SUCCESS;
}

static void destroy_context(ag_vk_context *c) {
    VkDevice d = c->host.device;
    if (d) {
        if (c->slots) {
            for (uint32_t i = 0; i < c->caps.max_frames; ++i)
                if (c->slots[i].command) destroy_slot(c, c->slots+i);
        }
        vkDestroyCommandPool(d, c->commands, NULL);
        vkDestroyPipelineCache(d, c->cache, NULL);
        vkDestroyPipelineLayout(d, c->layout, NULL);
        vkDestroyDescriptorSetLayout(d, c->descriptors, NULL);
        if (!c->caps.borrowed) vkDestroyDevice(d, NULL);
    }
    if (!c->caps.borrowed && c->host.instance) vkDestroyInstance(c->host.instance, NULL);
    free(c->slots);
    free(c);
}

static VkResult setup(ag_vk_context *c, const ag_vk_host *host) {
    if (host) {
        c->host = *host;
        c->caps.borrowed = 1;
        TRY(configure_gpu(c, host->physical, 1));
    } else {
        TRY(create_host(c));
    }
    VkDevice d = c->host.device;
    uint64_t mask = c->caps.alignment_bytes - 1;
    c->meta_offset = (AG_VK_PARAMS * sizeof(uint32_t) + mask) & ~mask;
    c->stride = c->meta_offset + ((sizeof(Metadata) + mask) & ~mask);
    VkCommandPoolCreateInfo commands = {.sType=VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .flags=VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex=c->host.family};
    TRY(vkCreateCommandPool(d, &commands, NULL, &c->commands));
    VkDescriptorSetLayoutBinding bindings[5];
    for (uint32_t i = 0; i < 5; ++i) {
        bindings[i] = (VkDescriptorSetLayoutBinding){.binding=i, .descriptorCount=1,
            .descriptorType=VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .stageFlags=VK_SHADER_STAGE_COMPUTE_BIT};
    }
    VkDescriptorSetLayoutCreateInfo descriptors = {.sType=VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount=5, .pBindings=bindings};
    TRY(vkCreateDescriptorSetLayout(d, &descriptors, NULL, &c->descriptors));
    VkPipelineLayoutCreateInfo layout = {.sType=VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount=1, .pSetLayouts=&c->descriptors};
    TRY(vkCreatePipelineLayout(d, &layout, NULL, &c->layout));
    VkPipelineCacheCreateInfo cache = {.sType=VK_STRUCTURE_TYPE_PIPELINE_CACHE_CREATE_INFO};
    TRY(vkCreatePipelineCache(d, &cache, NULL, &c->cache));
    return VK_SUCCESS;
}

int32_t ag_vk_open(const ag_vk_host *host, uint32_t max_frames,
                   uint32_t max_dispatches, ag_vk_context **out) {
    if (!out) return AG_VK_ARGUMENT;
    *out = NULL;
    if (!max_frames || max_frames > 64 || !max_dispatches || max_dispatches > AG_VK_MAX_DISPATCHES ||
        (host && (!host->instance || !host->physical || !host->device || !host->queue)))
        return AG_VK_ARGUMENT;
    ag_vk_context *c = calloc(1, sizeof *c);
    if (!c) return AG_VK_MEMORY;
    c->object = (Object){CONTEXT, 1};
    c->caps.max_frames = max_frames;
    c->caps.max_dispatches = max_dispatches;
    c->slots = calloc(max_frames, sizeof *c->slots);
    if (!c->slots) { free(c); return AG_VK_MEMORY; }
    VkResult result = setup(c, host);
    if (result != VK_SUCCESS) {
        int32_t status = fail(c, result, AG_VK_DEVICE);
        destroy_context(c);
        return status;
    }
    *out = c;
    return AG_VK_OK;
}
int32_t ag_vk_get_host(ag_vk_context *c, ag_vk_host *out) {
    if (!c || !out) return AG_VK_ARGUMENT;
    *out = c->host;
    return AG_VK_OK;
}
int32_t ag_vk_get_caps(ag_vk_context *c, ag_vk_caps *out) {
    if (!c || !out) return AG_VK_ARGUMENT;
    *out = c->caps;
    return AG_VK_OK;
}
int32_t ag_vk_get_stats(ag_vk_context *c, ag_vk_stats *out) {
    if (!c || !out) return AG_VK_ARGUMENT;
    *out = c->stats;
    return AG_VK_OK;
}

static int overlaps(uint64_t a, uint64_t n, uint64_t b, uint64_t m) {
    return a <= b ? b-a < n : a-b < m;
}

static int32_t add_buffer(ag_vk_context *c, VkBuffer native, uint64_t bytes, void *map, ag_vk_buffer **out) {
    if (!out) return AG_VK_ARGUMENT;
    *out = NULL;
    if (!c || !bytes || bytes % 4 || ((uintptr_t)map % 4)) return AG_VK_ARGUMENT;
    if (bytes > SIZE_MAX || bytes > ((uint64_t)UINT32_MAX + 1)*4) return AG_VK_BOUNDS;
    if (c->lost) return AG_VK_DEVICE;
    if (native) {
        for (ag_vk_buffer *b = c->buffers; b; b = b->next) {
            if (b->storage.buffer == native) {
                if (b->storage.bytes != bytes || b->storage.map != map) return AG_VK_ALIAS;
                ++b->object.refs;
                ++c->stats.imports;
                *out = b;
                return AG_VK_OK;
            }
            if (map && b->storage.map && overlaps((uintptr_t)map, bytes,
                (uintptr_t)b->storage.map, b->storage.bytes)) return AG_VK_ALIAS;
        }
    }
    ag_vk_buffer *buffer = calloc(1, sizeof *buffer);
    if (!buffer) return AG_VK_MEMORY;
    if (native) {
        buffer->storage = (Storage){native, VK_NULL_HANDLE, map, bytes};
        ++c->stats.imports;
    } else {
        VkResult result = create_storage(c, bytes, &buffer->storage);
        if (result != VK_SUCCESS) {
            free_storage(c->host.device, &buffer->storage);
            free(buffer);
            return fail(c, result, AG_VK_MEMORY);
        }
        ++c->stats.allocations;
    }
    buffer->object = (Object){BUFFER, 1};
    buffer->ctx = c;
    ++c->object.refs;
    buffer->next = c->buffers;
    c->buffers = buffer;
    c->stats.live_bytes += bytes;
    if (c->stats.peak_bytes < c->stats.live_bytes) c->stats.peak_bytes = c->stats.live_bytes;
    *out = buffer;
    return AG_VK_OK;
}
int32_t ag_vk_alloc(ag_vk_context *c, uint64_t bytes, ag_vk_buffer **out) {
    return add_buffer(c, VK_NULL_HANDLE, bytes, NULL, out);
}
int32_t ag_vk_import(ag_vk_context *c, VkBuffer buffer, uint64_t bytes, void *map, ag_vk_buffer **out) {
    if (!buffer) {
        if (out) *out = NULL;
        return AG_VK_ARGUMENT;
    }
    return add_buffer(c, buffer, bytes, map, out);
}
VkBuffer ag_vk_native(ag_vk_buffer *b) { return b ? b->storage.buffer : VK_NULL_HANDLE; }
void *ag_vk_contents(ag_vk_buffer *b) { return b && !b->uses ? b->storage.map : NULL; }
uint64_t ag_vk_length(ag_vk_buffer *b) { return b ? b->storage.bytes : 0; }

static int32_t copy_range(ag_vk_buffer *b, uint64_t offset, void *memory, uint64_t bytes, int write) {
    if (!b || !memory || !bytes) return AG_VK_ARGUMENT;
    if (!b->storage.map) return AG_VK_UNSUPPORTED;
    if (offset > b->storage.bytes || bytes > b->storage.bytes-offset) return AG_VK_BOUNDS;
    if (b->uses) return AG_VK_BUSY;
    uint8_t *start = (uint8_t *)b->storage.map + offset;
    ag_vk_stats *stats = &b->ctx->stats;
    if (write) {
        memmove(start, memory, bytes);
        ++stats->writes;
        stats->write_bytes += bytes;
    } else {
        memmove(memory, start, bytes);
        ++stats->reads;
        stats->read_bytes += bytes;
    }
    return AG_VK_OK;
}
int32_t ag_vk_read(ag_vk_buffer *b, uint64_t offset, void *dst, uint64_t bytes) {
    return copy_range(b, offset, dst, bytes, 0);
}
int32_t ag_vk_write(ag_vk_buffer *b, uint64_t offset, const void *src, uint64_t bytes) {
    return copy_range(b, offset, (void *)src, bytes, 1);
}

int32_t ag_vk_specialize(ag_vk_context *c, const void *spv, uint64_t bytes,
                         const uint32_t *values, uint32_t count, ag_vk_pipeline **out) {
    if (!out) return AG_VK_ARGUMENT;
    *out = NULL;
    if (!c || !spv || bytes < 20 || bytes > 16u*1024u*1024u || bytes % 4 ||
        count > AG_VK_MAX_CONSTANTS || (count && !values)) return AG_VK_ARGUMENT;
    if (c->lost) return AG_VK_DEVICE;
    uint32_t magic;
    memcpy(&magic, spv, sizeof magic);
    if (magic != 0x07230203u) return AG_VK_ARGUMENT;
    ag_vk_pipeline *k = calloc(1, sizeof *k);
    if (!k) return AG_VK_MEMORY;
    uint32_t *aligned = NULL;
    if ((uintptr_t)spv % sizeof(uint32_t)) {
        aligned = malloc(bytes);
        if (!aligned) { free(k); return AG_VK_MEMORY; }
        memcpy(aligned, spv, bytes);
        spv = aligned;
    }
    VkShaderModuleCreateInfo source = {.sType=VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize=(size_t)bytes, .pCode=spv};
    VkShaderModule module = VK_NULL_HANDLE;
    VkDevice d = c->host.device;
    VkResult result = vkCreateShaderModule(d, &source, NULL, &module);
    free(aligned);
    if (result != VK_SUCCESS) {
        free(k);
        return fail(c, result, AG_VK_COMPILE);
    }
    VkSpecializationMapEntry entries[AG_VK_MAX_CONSTANTS];
    for (uint32_t i = 0; i < count; ++i)
        entries[i] = (VkSpecializationMapEntry){i, i*4, sizeof(uint32_t)};
    VkSpecializationInfo spec = {.mapEntryCount=count, .pMapEntries=entries,
        .dataSize=count*sizeof(uint32_t), .pData=values};
    VkComputePipelineCreateInfo pipeline = {.sType=VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .layout=c->layout, .stage={.sType=VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
        .stage=VK_SHADER_STAGE_COMPUTE_BIT, .module=module, .pName="main",
        .pSpecializationInfo=count ? &spec : NULL}};
    result = vkCreateComputePipelines(d, c->cache, 1, &pipeline, NULL, &k->pipeline);
    vkDestroyShaderModule(d, module, NULL);
    if (result != VK_SUCCESS) {
        vkDestroyPipeline(d, k->pipeline, NULL);
        free(k);
        return fail(c, result, AG_VK_COMPILE);
    }
    ++c->stats.pipeline_builds;
    k->object = (Object){PIPELINE, 1};
    k->ctx = c;
    ++c->object.refs;
    *out = k;
    return AG_VK_OK;
}
int32_t ag_vk_prepare(ag_vk_context *c, const void *spv, uint64_t bytes, ag_vk_pipeline **out) {
    return ag_vk_specialize(c, spv, bytes, NULL, 0, out);
}

static void memory_barrier(VkCommandBuffer cmd, VkPipelineStageFlags before,
                           VkPipelineStageFlags after, VkAccessFlags from, VkAccessFlags to) {
    VkMemoryBarrier barrier = {.sType=VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask=from, .dstAccessMask=to};
    vkCmdPipelineBarrier(cmd, before, after, 0, 1, &barrier, 0, NULL, 0, NULL);
}
static VkResult start_recording(ag_vk_context *c, Slot *slot) {
    TRY(vkResetCommandBuffer(slot->command, 0));
    TRY(vkResetFences(c->host.device, 1, &slot->fence));
    VkCommandBufferBeginInfo begin = {.sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags=VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
    TRY(vkBeginCommandBuffer(slot->command, &begin));
    if (slot->queries) {
        vkCmdResetQueryPool(slot->command, slot->queries, 0, 2);
        vkCmdWriteTimestamp(slot->command, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, slot->queries, 0);
    }
    // Include prior queue submissions as well as coherent host writes.
    memory_barrier(slot->command, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT | VK_PIPELINE_STAGE_HOST_BIT,
        VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_MEMORY_WRITE_BIT | VK_ACCESS_HOST_WRITE_BIT,
        VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT);
    return VK_SUCCESS;
}

int32_t ag_vk_begin(ag_vk_context *c, ag_vk_frame **out) {
    if (!out) return AG_VK_ARGUMENT;
    *out = NULL;
    if (!c) return AG_VK_ARGUMENT;
    if (c->lost) return AG_VK_DEVICE;
    if (c->stats.in_flight >= c->caps.max_frames) {
        ++c->stats.backpressure;
        return AG_VK_BUSY;
    }
    Slot *slot = c->slots;
    while (slot->busy) ++slot;
    if (!slot->command) {
        VkResult created = create_slot(c, slot);
        if (created != VK_SUCCESS) {
            destroy_slot(c, slot);
            return fail(c, created, AG_VK_MEMORY);
        }
    }
    ag_vk_frame *f = calloc(1, sizeof *f);
    if (!f) return AG_VK_MEMORY;
    VkResult result = start_recording(c, slot);
    if (result != VK_SUCCESS) {
        free(f);
        return fail(c, result, AG_VK_GPU);
    }
    f->object = (Object){FRAME, 1};
    f->ctx = c;
    f->slot = slot;
    f->state = RECORDING;
    slot->busy = 1;
    ++c->object.refs;
    ++c->stats.in_flight;
    if (c->stats.peak_frames < c->stats.in_flight) c->stats.peak_frames = c->stats.in_flight;
    *out = f;
    return AG_VK_OK;
}

// Context access is serialized and max_frames is limited to 64. A bitmap
// avoids scanning a growing list for every bind in a long command stream.
static uint64_t slot_bit(const ag_vk_frame *f) {
    return UINT64_C(1) << (f->slot - f->ctx->slots);
}

static int32_t bind_pipeline(ag_vk_frame *f, ag_vk_pipeline *k, int force) {
    if (!f || !k || k->ctx != f->ctx) return AG_VK_ARGUMENT;
    if (f->state != RECORDING) return AG_VK_STATE;
    Slot *slot = f->slot;
    if (!force && slot->bound == k) {
        ++f->timing.elided_pipeline_binds;
        return AG_VK_OK;
    }
    // Keep every distinct recorded pipeline alive even if the host evicts
    // its own handle before vkQueueSubmit.
    uint64_t bit = slot_bit(f);
    if (!(k->recorded_in & bit)) {
        if (slot->pipeline_count == slot->pipeline_capacity) {
            if (slot->pipeline_capacity >= AG_VK_MAX_BOUND_PIPELINES) return AG_VK_BOUNDS;
            uint32_t next = slot->pipeline_capacity * 2;
            if (next > AG_VK_MAX_BOUND_PIPELINES) next = AG_VK_MAX_BOUND_PIPELINES;
            ag_vk_pipeline **grown = realloc(slot->pipelines, next * sizeof *grown);
            if (!grown) return AG_VK_MEMORY;
            slot->pipelines = grown;
            slot->pipeline_capacity = next;
        }
        slot->pipelines[slot->pipeline_count++] = k;
        k->recorded_in |= bit;
        ++k->object.refs;
    }
    vkCmdBindPipeline(slot->command, VK_PIPELINE_BIND_POINT_COMPUTE, k->pipeline);
    slot->bound = k;
    ++f->timing.pipeline_binds;
    return AG_VK_OK;
}
int32_t ag_vk_bind(ag_vk_frame *f, ag_vk_pipeline *k) { return bind_pipeline(f, k, 0); }
int32_t ag_vk_bind_force(ag_vk_frame *f, ag_vk_pipeline *k) { return bind_pipeline(f, k, 1); }

int32_t ag_vk_barrier(ag_vk_frame *f) {
    if (!f) return AG_VK_ARGUMENT;
    if (f->state != RECORDING) return AG_VK_STATE;
    memory_barrier(f->slot->command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
        VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT,
        VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT);
    f->slot->barrier_start = f->timing.dispatches;
    ++f->timing.barriers;
    return AG_VK_OK;
}

static int32_t validate(ag_vk_context *c, ag_vk_view v) {
    if (!v.buffer || v.buffer->ctx != c) return AG_VK_ARGUMENT;
    if (!v.count || (uint64_t)v.offset + v.count > v.buffer->storage.bytes/4 ||
        (uint64_t)v.count*4 > c->caps.max_range_bytes) return AG_VK_BOUNDS;
    if ((uint64_t)v.offset*4 % c->caps.alignment_bytes) return AG_VK_ALIGNMENT;
    return AG_VK_OK;
}

static int same_range(ag_vk_view a, ag_vk_view b) {
    return a.buffer == b.buffer && overlaps(a.offset, a.count, b.offset, b.count);
}
static int conflicts(const Use *prior, const Use *next) {
    for (unsigned i = 0; i < 3; ++i)
        if (same_range(prior->views[2], next->views[i]) ||
            (i != 2 && same_range(prior->views[i], next->views[2]))) return 1;
    return 0;
}

// devicec reconstructs the linear group as x + numGroupsX*y. Powers of two
// bound excess tail work and keep IDs within u32 even for UINT32_MAX pixels.
static int32_t grid(const ag_vk_caps *caps, uint32_t pixels, uint32_t *x, uint32_t *y) {
    uint32_t groups = (pixels-1)/64 + 1;
    uint32_t limit = caps->max_groups_x < 65535 ? caps->max_groups_x : 65535;
    *x = groups;
    *y = 1;
    while (*x > limit) {
        if (*y > caps->max_groups_y/2) return AG_VK_BOUNDS;
        *y *= 2;
        *x = (groups-1)/ *y + 1;
    }
    return AG_VK_OK;
}

int32_t ag_vk_dispatch(ag_vk_frame *f, ag_vk_pipeline *k, const uint32_t params[AG_VK_PARAMS],
                       ag_vk_view src, ag_vk_view base, ag_vk_view out, uint32_t pixels) {
    if (!f || !params || !pixels) return AG_VK_ARGUMENT;
    if (f->state != RECORDING || (!k && !f->slot->bound)) return AG_VK_STATE;
    ag_vk_context *c = f->ctx;
    Slot *slot = f->slot;
    uint32_t index = f->timing.dispatches;
    if (index >= c->caps.max_dispatches) return AG_VK_BOUNDS;
    Use use = {{src, base, out}};
    for (unsigned i = 0; i < 3; ++i) {
        int32_t status = validate(c, use.views[i]);
        if (status) return status;
    }
    if (same_range(src, out) || same_range(base, out)) return AG_VK_ALIAS;
    uint32_t x, y;
    int32_t status = grid(&c->caps, pixels, &x, &y);
    if (status) return status;
    if (k && (status = ag_vk_bind(f, k))) return status;
    for (uint32_t i = slot->barrier_start; i < index; ++i) {
        if (conflicts(slot->uses+i, &use)) {
            ag_vk_barrier(f);
            ++f->timing.automatic_barriers;
            break;
        }
    }

    // Never update the descriptors or parameters for a prior dispatch in
    // place. Vulkan may read them as late as command execution.
    slot->uses[index] = use;
    const uint64_t start = index * c->stride;
    uint8_t *control = (uint8_t *)slot->control.map + start;
    const Metadata metadata = {0, {AG_VK_PARAMS, src.count, base.count, out.count}};
    memcpy(control, params, AG_VK_PARAMS*sizeof *params);
    memcpy(control + c->meta_offset, &metadata, sizeof metadata);
    VkDescriptorBufferInfo descriptors[5];
    descriptors[0] = (VkDescriptorBufferInfo){slot->control.buffer, start, AG_VK_PARAMS*sizeof *params};
    descriptors[4] = (VkDescriptorBufferInfo){slot->control.buffer, start + c->meta_offset, sizeof metadata};
    for (unsigned i = 0; i < 3; ++i) {
        ag_vk_view v = use.views[i];
        ++v.buffer->object.refs;
        ++v.buffer->uses;
        descriptors[i+1] = (VkDescriptorBufferInfo){v.buffer->storage.buffer,
            (uint64_t)v.offset*4, (uint64_t)v.count*4};
    }
    VkWriteDescriptorSet writes[5];
    VkDescriptorSet set = slot->sets[index];
    for (unsigned i = 0; i < 5; ++i)
        writes[i] = (VkWriteDescriptorSet){.sType=VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
            .dstSet=set, .dstBinding=i, .descriptorCount=1,
            .descriptorType=VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo=descriptors+i};
    vkUpdateDescriptorSets(c->host.device, 5, writes, 0, NULL);
    vkCmdBindDescriptorSets(slot->command, VK_PIPELINE_BIND_POINT_COMPUTE, c->layout,
                            0, 1, &set, 0, NULL);
    vkCmdDispatch(slot->command, x, y, 1);
    ++f->timing.dispatches;
    ++f->timing.descriptor_binds;
    f->timing.groups_x = x;
    f->timing.groups_y = y;
    f->timing.parameter_bytes += AG_VK_PARAMS*sizeof *params;
    f->timing.metadata_bytes += sizeof metadata;
    return AG_VK_OK;
}

static void retire(ag_vk_frame *f) {
    Slot *slot = f->slot;
    for (uint32_t i = 0; i < f->timing.dispatches; ++i) {
        for (unsigned j = 0; j < 3; ++j) {
            ag_vk_buffer *b = slot->uses[i].views[j].buffer;
            --b->uses;
            ag_vk_release(b);
        }
    }
    uint64_t bit = slot_bit(f);
    for (uint32_t i = 0; i < slot->pipeline_count; ++i) {
        ag_vk_pipeline *k = slot->pipelines[i];
        k->recorded_in &= ~bit;
        ag_vk_release(k);
    }
    slot->pipeline_count = 0;
    slot->bound = NULL;
    slot->barrier_start = 0;
    slot->busy = 0;
    --f->ctx->stats.in_flight;
    f->slot = NULL;
    f->state = RETIRED;
}

int32_t ag_vk_submit(ag_vk_frame *f) {
    if (!f) return AG_VK_ARGUMENT;
    if (f->state != RECORDING || !f->timing.dispatches) return AG_VK_STATE;
    ag_vk_context *c = f->ctx;
    Slot *slot = f->slot;
    memory_barrier(slot->command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
        VK_PIPELINE_STAGE_HOST_BIT, VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_HOST_READ_BIT);
    if (slot->queries) vkCmdWriteTimestamp(slot->command, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, slot->queries, 1);
    VkResult result = vkEndCommandBuffer(slot->command);
    if (result == VK_SUCCESS) {
        VkSubmitInfo submit = {.sType=VK_STRUCTURE_TYPE_SUBMIT_INFO,
            .commandBufferCount=1, .pCommandBuffers=&slot->command};
        f->start = now_ns();
        result = vkQueueSubmit(c->host.queue, 1, &submit, slot->fence);
    }
    if (result != VK_SUCCESS) {
        f->timing.status = fail(c, result, AG_VK_GPU);
        f->timing.native_error = result;
        ++c->stats.failures;
        retire(f);
        return f->timing.status;
    }
    f->state = SUBMITTED;
    ++c->stats.submissions;
    c->stats.dispatches += f->timing.dispatches;
    c->stats.pipeline_binds += f->timing.pipeline_binds;
    c->stats.elided_pipeline_binds += f->timing.elided_pipeline_binds;
    c->stats.descriptor_binds += f->timing.descriptor_binds;
    c->stats.barriers += f->timing.barriers;
    c->stats.automatic_barriers += f->timing.automatic_barriers;
    c->stats.parameter_bytes += f->timing.parameter_bytes;
    c->stats.metadata_bytes += f->timing.metadata_bytes;
    return AG_VK_OK;
}

static uint64_t gpu_time(const ag_vk_frame *f) {
    if (!f->slot->queries) return 0;
    uint64_t ticks[2];
    const ag_vk_context *c = f->ctx;
    if (vkGetQueryPoolResults(c->host.device, f->slot->queries, 0, 2, sizeof ticks,
            ticks, sizeof(uint64_t), VK_QUERY_RESULT_64_BIT) != VK_SUCCESS) return 0;
    uint64_t mask = UINT64_MAX >> (64-c->caps.timestamp_bits);
    double ns = (double)((ticks[1]-ticks[0]) & mask) * c->timestamp_period;
    return ns > 0 && ns < (double)UINT64_MAX ? (uint64_t)ns : 0;
}

static int32_t finish(ag_vk_frame *f, ag_vk_timing *out, int wait) {
    if (!f) return AG_VK_ARGUMENT;
    if (f->state == RECORDING) return AG_VK_STATE;
    if (f->state == SUBMITTED) {
        ag_vk_context *c = f->ctx;
        Slot *slot = f->slot;
        VkResult result = wait ? vkWaitForFences(c->host.device, 1, &slot->fence, VK_TRUE, UINT64_MAX)
                               : vkGetFenceStatus(c->host.device, slot->fence);
        if (result == VK_NOT_READY || result == VK_TIMEOUT) return AG_VK_PENDING;
        f->timing.elapsed_ns = now_ns() - f->start;
        if (result != VK_SUCCESS) {
            // Errors other than device loss need not mean the fence is retired.
            // A poll never blocks. A blocking teardown drains the queue on error.
            if (result != VK_ERROR_DEVICE_LOST) {
                if (!wait) return fail(c, result, AG_VK_GPU);
                VkResult idle = vkQueueWaitIdle(c->host.queue);
                if (idle != VK_SUCCESS && idle != VK_ERROR_DEVICE_LOST)
                    return fail(c, idle, AG_VK_GPU);
                if (idle == VK_ERROR_DEVICE_LOST) result = idle;
            }
            f->timing.native_error = result;
            f->timing.status = fail(c, result, AG_VK_GPU);
        } else {
            f->timing.gpu_ns = gpu_time(f);
            c->stats.gpu_ns += f->timing.gpu_ns;
            const uint8_t *data = slot->control.map;
            for (uint32_t i = 0; i < f->timing.dispatches; ++i) {
                uint32_t fault;
                memcpy(&fault, data + i*c->stride + c->meta_offset, sizeof fault);
                if (fault && !f->timing.fault) {
                    f->timing.fault = fault;
                    f->timing.fault_dispatch = i+1;
                    f->timing.status = AG_VK_FAULT;
                }
            }
        }
        ++c->stats.completions;
        if (f->timing.status) ++c->stats.failures;
        retire(f);
    }
    if (out) *out = f->timing;
    return f->timing.status;
}

int32_t ag_vk_poll(ag_vk_frame *f, ag_vk_timing *out) { return finish(f, out, 0); }
int32_t ag_vk_wait(ag_vk_frame *f, ag_vk_timing *out) { return finish(f, out, 1); }

void ag_vk_release(void *handle) {
    Object *obj = handle;
    if (!obj || --obj->refs) return;
    ag_vk_context *c;
    switch (obj->kind) {
        case CONTEXT:
            destroy_context(handle);
            return;
        case BUFFER: {
            ag_vk_buffer *b = handle;
            c = b->ctx;
            ag_vk_buffer **link = &c->buffers;
            while (*link != b) link = &(*link)->next;
            *link = b->next;
            c->stats.live_bytes -= b->storage.bytes;
            if (b->storage.memory) free_storage(c->host.device, &b->storage);
            break;
        }
        case PIPELINE: {
            ag_vk_pipeline *k = handle;
            c = k->ctx;
            vkDestroyPipeline(c->host.device, k->pipeline, NULL);
            break;
        }
        case FRAME: {
            ag_vk_frame *f = handle;
            c = f->ctx;
            if (f->state == SUBMITTED) {
                ag_vk_wait(f, NULL);
                // If the driver cannot confirm completion, retain the resources
                // rather than freeing storage that the GPU may still access.
                if (f->state == SUBMITTED) { c->lost = 1; return; }
            }
            if (f->state == RECORDING) {
                vkResetCommandBuffer(f->slot->command, 0);
                retire(f);
            }
            break;
        }
        default: return;
    }
    free(handle);
    ag_vk_release(c);
}
