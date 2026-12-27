// Vulkan device adapter for the Aether compute provider ABI. No window system.
#define AETHER_GPU_BUILD_PROVIDER
#include "../compute/provider.h"
#include <vulkan/vulkan.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const uint32_t gemm_spv[] =
#include "gemm_spv.h"
;

typedef struct {
    VkDescriptorSetLayout bindings;
    VkPipelineLayout layout;
    VkPipeline pipeline;
    uint32_t count;
} Pipeline;

typedef struct {
    VkInstance instance;
    VkPhysicalDevice gpu;
    VkPhysicalDeviceProperties props;
    VkPhysicalDeviceMemoryProperties memory;
    VkDevice device;
    PFN_vkGetPhysicalDeviceMemoryProperties2KHR get_memory;
    uint32_t family, timestamp_bits;
    // Zero keeps the ordinary compute policy. A nonzero value pins a
    // host-cached system heap (index + 1) for this integrated device.
    uint32_t shared_heap;
    int profiling;
    VkQueue queue;
    VkCommandPool commands;
    Pipeline gemm;
} Device;

typedef struct {
    Device *owner;
    VkBuffer buffer;
    VkDeviceMemory memory;
    VkDeviceSize bytes;
    VkMemoryPropertyFlags flags;
    void *mapped;
} Buffer;

typedef struct {
    VkDescriptorPool descriptors;
    VkCommandBuffer command;
    VkFence fence;
    Buffer *readback;
    VkQueryPool timestamps;
} Event;

uint64_t aether_gpu_metrics_v1(void *device, void *event, uint64_t *queue_ns) {
    Device *d=device;
    (void)queue_ns;
    if (!event) {
        d->profiling=d->timestamp_bits && d->timestamp_bits<=64 && d->props.limits.timestampPeriod>0;
        return ((uint64_t)d->props.apiVersion<<32)|d->props.driverVersion;
    }
    Event *e=event;
    uint64_t values[2];
    if (!e->timestamps || vkGetQueryPoolResults(d->device,e->timestamps,0,2,sizeof(values),values,
            sizeof(uint64_t),VK_QUERY_RESULT_64_BIT)!=VK_SUCCESS) return 0;
    uint64_t mask=UINT64_MAX>>(64-d->timestamp_bits);
    double ns=(double)((values[1]-values[0])&mask)*d->props.limits.timestampPeriod;
    return ns>0 && ns<(double)UINT64_MAX ? (uint64_t)ns : 0;
}

#define CHECK(call) do { result = (call); if (result != VK_SUCCESS) goto fail; } while (0)

static void destroy_pipeline(Device *d, Pipeline *p) {
    vkDestroyPipeline(d->device, p->pipeline, NULL);
    vkDestroyPipelineLayout(d->device, p->layout, NULL);
    vkDestroyDescriptorSetLayout(d->device, p->bindings, NULL);
}

static void close_device(void *ctx) {
    Device *d = ctx;
    if (d->device) {
        destroy_pipeline(d,&d->gemm);
        vkDestroyCommandPool(d->device, d->commands, NULL);
        vkDestroyDevice(d->device, NULL);
    }
    if (d->instance) vkDestroyInstance(d->instance, NULL);
    free(d);
}

static int has_extension(VkPhysicalDevice device, const char *name) {
    uint32_t count = 0;
    VkResult result = device ? vkEnumerateDeviceExtensionProperties(device, NULL, &count, NULL)
                             : vkEnumerateInstanceExtensionProperties(NULL, &count, NULL);
    if (result != VK_SUCCESS || !count) return 0;
    VkExtensionProperties *names = calloc(count, sizeof(*names));
    if (!names) return 0;
    result = device ? vkEnumerateDeviceExtensionProperties(device, NULL, &count, names)
                    : vkEnumerateInstanceExtensionProperties(NULL, &count, names);
    int found = 0;
    if (result == VK_SUCCESS)
        for (uint32_t i = 0; i < count; ++i)
            if (strcmp(names[i].extensionName, name) == 0) found = 1;
    free(names);
    return found;
}

// Parse PCI identifiers and ordinals without strtoul's signed input or
// platform-dependent unsigned-long overflow. Empty values mean no filter.
static int parse_selector(const char *s, uint32_t base, uint32_t *out) {
    *out = 0;
    if (!s || !*s) return 1;
    if (base == 16 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) s += 2;
    if (!*s) return 0;
    for (; *s; ++s) {
        uint32_t digit;
        if (*s >= '0' && *s <= '9') digit = *s - '0';
        else if (*s >= 'a' && *s <= 'f') digit = *s - 'a' + 10;
        else if (*s >= 'A' && *s <= 'F') digit = *s - 'A' + 10;
        else return 0;
        if (digit >= base || *out > (UINT32_MAX - digit) / base) return 0;
        *out = *out * base + digit;
    }
    return 1;
}

static VkResult select_gpu(Device *d) {
    // A multi-GPU host can explicitly select e.g. 10de or 5143. Never select
    // a software CPU device for this provider.
    uint32_t vendor, model, ordinal;
    const char *filter = getenv("AETHER_VK_VENDOR");
    const char *device_id = getenv("AETHER_VK_DEVICE");
    if (!parse_selector(filter, 16, &vendor) || (filter && *filter && !vendor) ||
        !parse_selector(device_id, 16, &model) ||
        !parse_selector(getenv("AETHER_VK_INDEX"), 10, &ordinal)) {
        return VK_ERROR_INITIALIZATION_FAILED;
    }
    // Some loaders repeat expensive driver discovery even for a count-only
    // call. Ask for handles directly. Never choose from a truncated list.
    VkPhysicalDevice local[8], *devices = local;
    uint32_t count = sizeof(local) / sizeof(local[0]);
    VkResult result = vkEnumeratePhysicalDevices(d->instance, &count, devices);
    if (result == VK_INCOMPLETE) {
        result = vkEnumeratePhysicalDevices(d->instance, &count, NULL);
        if (result != VK_SUCCESS) return result;
        if (!count) return VK_ERROR_FEATURE_NOT_PRESENT;
        devices = calloc(count, sizeof(*devices));
        if (!devices) return VK_ERROR_OUT_OF_HOST_MEMORY;
        result = vkEnumeratePhysicalDevices(d->instance, &count, devices);
    }
    if (result == VK_SUCCESS) {
        for (uint32_t i = 0; i < count && !d->gpu; ++i) {
            VkPhysicalDeviceProperties props;
            vkGetPhysicalDeviceProperties(devices[i], &props);
            if (props.deviceType != VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU && props.deviceType != VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU) continue;
            if (vendor && props.vendorID != vendor) continue;
            if (device_id && *device_id && props.deviceID != model) continue;
            uint32_t families = 0;
            vkGetPhysicalDeviceQueueFamilyProperties(devices[i], &families, NULL);
            if (!families) continue;
            VkQueueFamilyProperties *queues = calloc(families, sizeof(*queues));
            if (!queues) { result = VK_ERROR_OUT_OF_HOST_MEMORY; break; }
            vkGetPhysicalDeviceQueueFamilyProperties(devices[i], &families, queues);
            for (uint32_t q = 0; q < families; ++q) {
                if (queues[q].queueCount && (queues[q].queueFlags & VK_QUEUE_COMPUTE_BIT)) {
                    // Count physical devices after filtering, never queues.
                    if (ordinal) { --ordinal; break; }
                    d->gpu = devices[i]; d->family = q; d->props = props;
                    d->timestamp_bits=queues[q].timestampValidBits;
                    break;
                }
            }
            free(queues);
        }
    }
    if (devices != local) free(devices);
    if (result == VK_SUCCESS && !d->gpu) return VK_ERROR_FEATURE_NOT_PRESENT;
    return result;
}

static VkResult make_pipeline(Device *d, Pipeline *p, const uint32_t *data,
                              size_t bytes, uint32_t count, int is_gemm) {
    if (!count || count > 8 || count > d->props.limits.maxPerStageDescriptorStorageBuffers ||
        count > d->props.limits.maxDescriptorSetStorageBuffers) return VK_ERROR_FEATURE_NOT_PRESENT;
    p->count=count;
    VkResult result;
    VkShaderModule shader = VK_NULL_HANDLE;
    VkDescriptorSetLayoutBinding slots[8] = {0};
    for (uint32_t i = 0; i < count; ++i) {
        slots[i].binding = i; slots[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
        slots[i].descriptorCount = 1; slots[i].stageFlags = VK_SHADER_STAGE_COMPUTE_BIT;
    }
    VkDescriptorSetLayoutCreateInfo bindings = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = count, .pBindings = slots};
    CHECK(vkCreateDescriptorSetLayout(d->device, &bindings, NULL, &p->bindings));
    VkPushConstantRange push = {.stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .size = 12 * sizeof(uint32_t)};
    VkPipelineLayoutCreateInfo layout = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = 1, .pSetLayouts = &p->bindings, .pushConstantRangeCount = is_gemm ? 1 : 0, .pPushConstantRanges = &push};
    CHECK(vkCreatePipelineLayout(d->device, &layout, NULL, &p->layout));
    VkShaderModuleCreateInfo module = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = bytes, .pCode = data};
    CHECK(vkCreateShaderModule(d->device, &module, NULL, &shader));
    VkComputePipelineCreateInfo pipeline = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
            .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = shader, .pName = "main"}, .layout = p->layout};
    CHECK(vkCreateComputePipelines(d->device, VK_NULL_HANDLE, 1, &pipeline, NULL, &p->pipeline));
    vkDestroyShaderModule(d->device, shader, NULL);
    return VK_SUCCESS;
fail:
    if (shader) vkDestroyShaderModule(d->device,shader,NULL);
    return result;
}

static const VkMemoryPropertyFlags mapped_flags = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;

static VkResult configure_heap(Device *d) {
    const char *mode = getenv("AETHER_VK_HEAP");
    d->shared_heap = 0;
    if (!mode || !*mode) return VK_SUCCESS;
    if (strcmp(mode, "shared")) return VK_ERROR_INITIALIZATION_FAILED;
    if (d->props.deviceType != VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU) return VK_ERROR_FEATURE_NOT_PRESENT;
    // Only ordinary cached, coherent system RAM qualifies. Do not select
    // special extension types or silently use a discrete card's staging heap.
    for (uint32_t i = 0; i < d->memory.memoryTypeCount; ++i) {
        VkMemoryType t = d->memory.memoryTypes[i];
        if (t.propertyFlags == (mapped_flags | VK_MEMORY_PROPERTY_HOST_CACHED_BIT) &&
            !(d->memory.memoryHeaps[t.heapIndex].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT)) {
            d->shared_heap = t.heapIndex + 1;
            return VK_SUCCESS;
        }
    }
    return VK_ERROR_FEATURE_NOT_PRESENT;
}

// Query and allocation use the same ranking. Never cross a pinned heap
// boundary even if a particular buffer's memoryTypeBits excludes it.
static uint32_t memory_type(const Device *d, uint32_t mask, int readback) {
    uint32_t best = UINT32_MAX;
    for (uint32_t i = 0; i < d->memory.memoryTypeCount; ++i) {
        VkMemoryType t = d->memory.memoryTypes[i];
        VkMemoryPropertyFlags flags = t.propertyFlags;
        if (!(mask & (1u << i)) || (flags & mapped_flags) != mapped_flags) continue;
        if (d->shared_heap) {
            if (t.heapIndex + 1 == d->shared_heap && flags == (mapped_flags | VK_MEMORY_PROPERTY_HOST_CACHED_BIT))
                return i;
            continue;
        }
#ifdef VK_AMD_device_coherent_memory
        // deviceCoherentMemory is not enabled when creating this device.
        if (flags & VK_MEMORY_PROPERTY_DEVICE_COHERENT_BIT_AMD) continue;
#endif
        if (readback && !(flags & VK_MEMORY_PROPERTY_HOST_CACHED_BIT)) continue;
        if (best == UINT32_MAX) best = i;
        int local = (flags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) != 0;
        if (local != readback) return i;
    }
    return best;
}

static void *open_device(int32_t *code, int64_t *native) {
    *code = AETHER_GPU_ALLOCATION; *native = 0;
    Device *d = calloc(1, sizeof(*d));
    if (!d) return NULL;
    *code = AETHER_GPU_DEVICE;
    VkResult result;
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName = "Aether Compute", .apiVersion = VK_API_VERSION_1_0};
    VkInstanceCreateInfo instance = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
    const char *extensions[2];
    if (has_extension(VK_NULL_HANDLE, VK_KHR_GET_PHYSICAL_DEVICE_PROPERTIES_2_EXTENSION_NAME))
        extensions[instance.enabledExtensionCount++] = VK_KHR_GET_PHYSICAL_DEVICE_PROPERTIES_2_EXTENSION_NAME;
#ifdef VK_KHR_portability_enumeration
    if (has_extension(VK_NULL_HANDLE, VK_KHR_PORTABILITY_ENUMERATION_EXTENSION_NAME)) {
        instance.flags = VK_INSTANCE_CREATE_ENUMERATE_PORTABILITY_BIT_KHR;
        extensions[instance.enabledExtensionCount++] = VK_KHR_PORTABILITY_ENUMERATION_EXTENSION_NAME;
    }
#endif
    instance.ppEnabledExtensionNames = extensions;
    CHECK(vkCreateInstance(&instance, NULL, &d->instance));
    CHECK(select_gpu(d));
    if (has_extension(d->gpu, VK_EXT_MEMORY_BUDGET_EXTENSION_NAME))
        d->get_memory = (PFN_vkGetPhysicalDeviceMemoryProperties2KHR)
            vkGetInstanceProcAddr(d->instance, "vkGetPhysicalDeviceMemoryProperties2KHR");
    vkGetPhysicalDeviceMemoryProperties(d->gpu, &d->memory);
    CHECK(configure_heap(d));
    const float priority = 1.0f;
    VkDeviceQueueCreateInfo queue = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = d->family, .queueCount = 1, .pQueuePriorities = &priority};
    VkDeviceCreateInfo device = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &queue};
    const char *subset = "VK_KHR_portability_subset";
    if (has_extension(d->gpu, subset)) {
        device.enabledExtensionCount = 1; device.ppEnabledExtensionNames = &subset;
    }
    CHECK(vkCreateDevice(d->gpu, &device, NULL, &d->device));
    vkGetDeviceQueue(d->device, d->family, 0, &d->queue);
    VkCommandPoolCreateInfo pool = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .flags = VK_COMMAND_POOL_CREATE_TRANSIENT_BIT, .queueFamilyIndex = d->family};
    CHECK(vkCreateCommandPool(d->device, &pool, NULL, &d->commands));
    CHECK(make_pipeline(d,&d->gemm,gemm_spv,sizeof(gemm_spv),3,1));
    *code = 0; return d;
fail:
    *native = result;
    close_device(d);
    return NULL;
}

static void caps(void *ctx, AetherGpuCaps *caps) {
    Device *d = ctx;
    VkPhysicalDeviceFeatures features;
    vkGetPhysicalDeviceFeatures(d->gpu, &features);
    *caps = (AetherGpuCaps){.device_id = ((uint64_t)d->props.vendorID << 32) | d->props.deviceID,
        .max_buffer_bytes = d->props.limits.maxStorageBufferRange, .vendor_id = d->props.vendorID,
        .fp64 = features.shaderFloat64, .queue_family = d->family,
        .unified_memory = d->props.deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU};
    snprintf(caps->name, sizeof(caps->name), "%s", d->props.deviceName);
    VkPhysicalDeviceMemoryBudgetPropertiesEXT budget = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT};
    if (d->get_memory) {
        VkPhysicalDeviceMemoryProperties2KHR info = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2_KHR, .pNext = &budget};
        d->get_memory(d->gpu, &info);
    }
    // Describe the coherent mapped heap the allocation policy prefers.
    uint32_t type = memory_type(d, UINT32_MAX, 0);
    if (type != UINT32_MAX) {
        uint32_t h = d->memory.memoryTypes[type].heapIndex;
        caps->heap_bytes = d->memory.memoryHeaps[h].size;
        // ABI zero means unknown. A known exhausted heap must stop allocation.
        if (d->get_memory) caps->available_bytes = budget.heapBudget[h] > budget.heapUsage[h]
            ? budget.heapBudget[h]-budget.heapUsage[h] : 1;
    }
}

static void free_buffer(void *ctx, void *handle) {
    Device *d = ctx; Buffer *b = handle;
    if (!b) return;
    if (b->mapped) vkUnmapMemory(d->device, b->memory);
    vkDestroyBuffer(d->device, b->buffer, NULL);
    vkFreeMemory(d->device, b->memory, NULL);
    free(b);
}

static Buffer *allocate_buffer(Device *d, uint64_t bytes, uint64_t remaining, int readback,
                               uint64_t *charge, int32_t *code, int64_t *native) {
    *charge = 0; *native = 0;
    if (!bytes || bytes > d->props.limits.maxStorageBufferRange) { *code = AETHER_GPU_BOUNDS; return NULL; }
    *code = AETHER_GPU_ALLOCATION;
    Buffer *b = calloc(1, sizeof(*b));
    if (!b) return NULL;
    VkResult result;
    VkBufferCreateInfo create = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = bytes,
        .usage = readback ? VK_BUFFER_USAGE_TRANSFER_DST_BIT :
            (VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT),
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    CHECK(vkCreateBuffer(d->device, &create, NULL, &b->buffer));
    VkMemoryRequirements requirements;
    vkGetBufferMemoryRequirements(d->device, b->buffer, &requirements);
    if (requirements.size > remaining) { *code = AETHER_GPU_BUDGET; free_buffer(d,b); return NULL; }
    uint32_t type = memory_type(d, requirements.memoryTypeBits, readback);
    if (type == UINT32_MAX) { result = VK_ERROR_FEATURE_NOT_PRESENT; goto fail; }
    VkMemoryAllocateInfo allocation = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = requirements.size, .memoryTypeIndex = type};
    CHECK(vkAllocateMemory(d->device, &allocation, NULL, &b->memory));
    CHECK(vkBindBufferMemory(d->device, b->buffer, b->memory, 0));
    CHECK(vkMapMemory(d->device, b->memory, 0, requirements.size, 0, &b->mapped));
    b->flags = d->memory.memoryTypes[type].propertyFlags;
    b->owner = d; b->bytes = bytes; *charge = requirements.size; *code = 0;
    return b;
fail:
    *native = result; free_buffer(d,b); return NULL;
}

static void *buffer_new(void *ctx, uint64_t bytes, uint64_t remaining,
                        uint64_t *charge, int32_t *code, int64_t *native) {
    return allocate_buffer(ctx, bytes, remaining, 0, charge, code, native);
}

static void *buffer_contents(void *ctx, void *buffer) {
    (void)ctx; return ((Buffer *)buffer)->mapped;
}

static void free_event(void *ctx, void *handle) {
    Device *d = ctx; Event *e = handle;
    if (!e) return;
    vkDestroyFence(d->device, e->fence, NULL);
    if (e->command) vkFreeCommandBuffers(d->device, d->commands, 1, &e->command);
    if (e->timestamps) vkDestroyQueryPool(d->device,e->timestamps,NULL);
    vkDestroyDescriptorPool(d->device, e->descriptors, NULL);
    free_buffer(d, e->readback);
    free(e);
}

static VkResult begin_event(Device *d, Event *e) {
    VkResult result;
    VkFenceCreateInfo fence = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    CHECK(vkCreateFence(d->device, &fence, NULL, &e->fence));
    VkCommandBufferAllocateInfo allocate = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = d->commands, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
    CHECK(vkAllocateCommandBuffers(d->device, &allocate, &e->command));
    VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
    CHECK(vkBeginCommandBuffer(e->command, &begin));
    return VK_SUCCESS;
fail:
    return result;
}

static VkResult submit_event(Device *d, Event *e) {
    VkResult result;
    CHECK(vkEndCommandBuffer(e->command));
    VkSubmitInfo submit_info = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = 1, .pCommandBuffers = &e->command};
    CHECK(vkQueueSubmit(d->queue, 1, &submit_info, e->fence));
    return VK_SUCCESS;
fail:
    return result;
}

// Reading a mapped PCIe BAR directly can cost more than all the gates combined.
// Never redirect a compute allocation to system RAM. Instead, a single bounded
// copy has its own event, dependent memory barriers and budgeted destination.
static void *stage_read(void *ctx, void *buffer, uint64_t offset, uint64_t bytes,
                        uint64_t remaining, void **mapped, uint64_t *charge,
                        int32_t *code, int64_t *native) {
    Device *d = ctx;
    Buffer *src = buffer;
    *mapped = NULL; *charge = 0; *native = 0; *code = 0;
    if (!d || !src || src->owner != d || !bytes || (offset | bytes) % 4 ||
        offset > src->bytes || bytes > src->bytes - offset) {
        *code = AETHER_GPU_BOUNDS;
        return NULL;
    }
    if (d->props.deviceType != VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU ||
        !(src->flags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) ||
        (src->flags & VK_MEMORY_PROPERTY_HOST_CACHED_BIT) || bytes > remaining)
        return NULL;

    Event *e = calloc(1, sizeof(*e));
    if (!e) { *code = AETHER_GPU_ALLOCATION; return NULL; }
    e->readback = allocate_buffer(d, bytes, remaining, 1, charge, code, native);
    if (!e->readback) {
        free(e);
        // Alignment can push the copy above the remaining budget. The original
        // coherent mapping is still valid, and nothing has been submitted.
        if (*code == AETHER_GPU_BUDGET || *native == VK_ERROR_FEATURE_NOT_PRESENT) {
            *code = 0; *native = 0;
        }
        return NULL;
    }
    VkResult result;
    CHECK(begin_event(d,e));
    VkMemoryBarrier before = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_HOST_WRITE_BIT | VK_ACCESS_SHADER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT};
    vkCmdPipelineBarrier(e->command, VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                         VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 1, &before, 0, NULL, 0, NULL);
    VkBufferCopy region = {.srcOffset = offset, .dstOffset = 0, .size = bytes};
    vkCmdCopyBuffer(e->command,src->buffer,e->readback->buffer,1,&region);
    VkMemoryBarrier after = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT};
    vkCmdPipelineBarrier(e->command, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &after, 0, NULL, 0, NULL);
    CHECK(submit_event(d,e));
    *mapped = e->readback->mapped;
    return e;
fail:
    free_event(d,e);
    *charge = 0; *native = result; *code = AETHER_GPU_EXECUTION;
    return NULL;
}

static int covers(const Buffer *b, uint64_t rows, uint64_t cols, uint64_t offset, uint64_t rs, uint64_t cs) {
    const uint64_t elements = b->bytes / sizeof(float);
    if (!rows || !cols) return offset <= elements;
    if (offset >= elements) return 0;
    uint64_t room = elements - 1 - offset;
    if (rows > 1 && rs > room / (rows - 1)) return 0;
    room -= (rows - 1) * rs;
    return cols == 1 || cs <= room / (cols - 1);
}

static void *dispatch(Device *d, Pipeline *pipeline, Buffer **buffers, const uint32_t *words,
                      uint32_t groups_x, uint32_t groups_y, uint32_t rounds, int32_t *code, int64_t *native) {
    *code = AETHER_GPU_ALLOCATION;
    Event *e = calloc(1, sizeof(*e));
    if (!e) return NULL;
    VkResult result;
    VkDescriptorPoolSize size = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, pipeline->count};
    VkDescriptorPoolCreateInfo pool = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &size};
    CHECK(vkCreateDescriptorPool(d->device, &pool, NULL, &e->descriptors));
    VkDescriptorSetAllocateInfo set_info = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = e->descriptors, .descriptorSetCount = 1, .pSetLayouts = &pipeline->bindings};
    VkDescriptorSet set;
    CHECK(vkAllocateDescriptorSets(d->device, &set_info, &set));
    VkDescriptorBufferInfo info[8];
    VkWriteDescriptorSet writes[8];
    for (uint32_t i = 0; i < pipeline->count; ++i) {
        info[i] = (VkDescriptorBufferInfo){buffers[i]->buffer, 0, buffers[i]->bytes};
        writes[i] = (VkWriteDescriptorSet){.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
            .dstSet = set, .dstBinding = i, .descriptorCount = 1,
            .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &info[i]};
    }
    vkUpdateDescriptorSets(d->device, pipeline->count, writes, 0, NULL);
    *code = AETHER_GPU_EXECUTION;
    CHECK(begin_event(d,e));
    VkMemoryBarrier input = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_HOST_WRITE_BIT | VK_ACCESS_SHADER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT};
    vkCmdPipelineBarrier(e->command, VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                         VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &input, 0, NULL, 0, NULL);
    vkCmdBindPipeline(e->command, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline->pipeline);
    vkCmdBindDescriptorSets(e->command, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline->layout, 0, 1, &set, 0, NULL);
    if (words) vkCmdPushConstants(e->command, pipeline->layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, 48, words);
    VkMemoryBarrier between = {.sType=VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask=VK_ACCESS_SHADER_WRITE_BIT,
        .dstAccessMask=VK_ACCESS_SHADER_READ_BIT|VK_ACCESS_SHADER_WRITE_BIT};
    if (d->profiling) {
        VkQueryPoolCreateInfo query = {.sType=VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
            .queryType=VK_QUERY_TYPE_TIMESTAMP,.queryCount=2};
        CHECK(vkCreateQueryPool(d->device,&query,NULL,&e->timestamps));
        vkCmdResetQueryPool(e->command,e->timestamps,0,2);
        vkCmdWriteTimestamp(e->command,VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,e->timestamps,0);
    }
    for (uint32_t r=0; r<rounds; ++r) {
        if (r) vkCmdPipelineBarrier(e->command,VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
            VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,0,1,&between,0,NULL,0,NULL);
        vkCmdDispatch(e->command,groups_x,groups_y,1);
    }
    if (e->timestamps) vkCmdWriteTimestamp(e->command,VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT,e->timestamps,1);
    VkMemoryBarrier output = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT};
    vkCmdPipelineBarrier(e->command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
                         0, 1, &output, 0, NULL, 0, NULL);
    CHECK(submit_event(d,e));
    *code = 0;
    return e;
fail:
    *native = result; free_event(d,e); return NULL;
}

static void *submit(void *ctx, void *a, void *b, void *c, const AetherGemm *p,
                    uint64_t remaining, uint64_t *charge, int32_t *code, int64_t *native) {
    Device *d = ctx;
    (void)remaining; *charge = 0; *native = 0; // Parameters use push constants.
    uint64_t wide[12]; uint32_t words[12];
    _Static_assert(sizeof(wide) == sizeof(*p), "GEMM parameter ABI");
    memcpy(wide, p, sizeof(wide));
    for (size_t i = 0; i < 12; ++i) {
        if (wide[i] > UINT32_MAX) { *code = AETHER_GPU_OVERFLOW; return NULL; }
        words[i] = (uint32_t)wide[i];
    }
    uint64_t groups_x = (p->n + 7)/8, groups_y = (p->m + 7)/8;
    if (!groups_x || !groups_y || groups_x > d->props.limits.maxComputeWorkGroupCount[0] ||
        groups_y > d->props.limits.maxComputeWorkGroupCount[1] || c == a || c == b ||
        !covers(a,p->m,p->k,p->ao,p->ar,p->ac) || !covers(b,p->k,p->n,p->bo,p->br,p->bc) ||
        !covers(c,p->m,p->n,p->co,p->cr,p->cc)) { *code = AETHER_GPU_BOUNDS; return NULL; }
    Buffer *buffers[]={a,b,c};
    return dispatch(d,&d->gemm,buffers,words,(uint32_t)groups_x,(uint32_t)groups_y,1,code,native);
}

static int32_t event_state(VkResult result, int64_t *native) {
    if (result == VK_SUCCESS) return AETHER_GPU_COMPLETE;
    if (result == VK_NOT_READY || result == VK_TIMEOUT) return AETHER_GPU_PENDING;
    *native = result;
    return AETHER_GPU_FAILED;
}

static int32_t status(void *ctx, void *event, int64_t *native) {
    Device *d = ctx; Event *e = event;
    return event_state(vkGetFenceStatus(d->device, e->fence), native);
}

static int32_t wait_event(void *ctx, void *event, int64_t *native) {
    Device *d = ctx; Event *e = event;
    VkResult result;
    do { result = vkWaitForFences(d->device, 1, &e->fence, VK_TRUE, UINT64_MAX); } while (result == VK_TIMEOUT);
    return event_state(result, native);
}

const AetherGpuProviderV1 *aether_gpu_provider_v1(void) {
    static const AetherGpuProviderV1 provider = {
        .version=AETHER_GPU_ABI_V1, .struct_bytes=sizeof(AetherGpuProviderV1), .backend=AETHER_GPU_VULKAN,
        .open=open_device, .close=close_device, .caps=caps, .buffer_new=buffer_new,
        .buffer_contents=buffer_contents, .buffer_free=free_buffer, .submit_gemm=submit,
        .event_status=status, .event_wait=wait_event, .event_free=free_event,
    };
    return &provider;
}

static void *compile_program(void *ctx,const void *data,uint64_t bytes,uint32_t count,
                             int32_t *code,int64_t *native) {
    Device *d=ctx;
    *code=AETHER_GPU_ARGUMENT; *native=0;
    if (bytes<20 || bytes%4 || (uintptr_t)data%4 || *(const uint32_t *)data!=0x07230203) return NULL;
    if (d->props.limits.maxComputeWorkGroupSize[0]<64 || d->props.limits.maxComputeWorkGroupInvocations<64)
        return NULL;
    Pipeline *p=calloc(1,sizeof(*p));
    if (!p) { *code=AETHER_GPU_ALLOCATION; return NULL; }
    VkResult result=make_pipeline(d,p,data,(size_t)bytes,count,0);
    if (result!=VK_SUCCESS) {
        *code=AETHER_GPU_DEVICE; *native=result;
        destroy_pipeline(d,p); free(p); return NULL;
    }
    *code=0;
    return p;
}
static void release_program(void *ctx,void *program) {
    destroy_pipeline(ctx,program);
    free(program);
}
static void *dispatch_program(void *ctx,void *program,void *const *args,uint32_t count,
                              uint32_t groups,uint32_t rounds,int32_t *code,int64_t *native) {
    Device *d=ctx;
    Pipeline *p=program;
    *code=AETHER_GPU_ARGUMENT; *native=0;
    if (count!=p->count || groups>d->props.limits.maxComputeWorkGroupCount[0]) return NULL;
    Buffer *buffers[8];
    for (uint32_t i=0;i<count;i++) {
        buffers[i]=args[i];
        if (buffers[i]->owner!=d || buffers[i]->bytes%4) return NULL;
    }
    if (buffers[count-1]->bytes!=32) return NULL;
    uint32_t *meta=buffers[count-1]->mapped;
    memset(meta,0,32);
    for (uint32_t i=0;i<count-1;i++) meta[i+1]=(uint32_t)(buffers[i]->bytes/4);
    return dispatch(d,p,buffers,NULL,groups,1,rounds,code,native);
}
const AetherDeviceV1 *aether_device_v1(void) {
    static const AetherDeviceV1 api={
        .version=1,.struct_bytes=sizeof(AetherDeviceV1),
        .compile=compile_program,.release=release_program,.dispatch=dispatch_program,.stage_read=stage_read
    };
    return &api;
}
