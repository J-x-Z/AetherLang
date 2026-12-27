// Run select_gpu against deterministic enumerators. Link the real provider
// and loader, but do not create an instance or change the host device list.
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

static uint32_t total, calls, gpu, no_compute, software;
static VkResult failure;

static VkResult enumerate(VkInstance instance, uint32_t *count, VkPhysicalDevice *out) {
    (void)instance;
    ++calls;
    if (failure != VK_SUCCESS) return failure;
    if (!out) {
        *count = total;
        return VK_SUCCESS;
    }
    uint32_t n = total < *count ? total : *count;
    for (uint32_t i = 0; i < n; ++i) out[i] = (VkPhysicalDevice)(uintptr_t)(i + 1);
    *count = n;
    return n < total ? VK_INCOMPLETE : VK_SUCCESS;
}

static void properties(VkPhysicalDevice device, VkPhysicalDeviceProperties *p) {
    memset(p, 0, sizeof(*p));
    p->vendorID = (uintptr_t)device == gpu ? 0x5143 : 0x1002;
    p->deviceID = (uintptr_t)device % 3;
    p->deviceType = (uintptr_t)device == software ? VK_PHYSICAL_DEVICE_TYPE_CPU
                                                 : VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU;
}

static void mock_families(VkPhysicalDevice device, uint32_t *count, VkQueueFamilyProperties *out) {
    if ((uintptr_t)device == no_compute) { *count = 0; return; }
    if (!out) { *count = 1; return; }
    assert(*count >= 1);
    out->queueFlags = VK_QUEUE_COMPUTE_BIT;
    out->queueCount = 1;
    *count = 1;
}

static void mock_features(VkPhysicalDevice gpu_handle, VkPhysicalDeviceFeatures *features) {
    (void)gpu_handle;
    memset(features, 0, sizeof(*features));
}
static uint64_t used;
static VKAPI_ATTR void VKAPI_CALL memory(VkPhysicalDevice handle, VkPhysicalDeviceMemoryProperties2 *p) {
    (void)handle;
    VkPhysicalDeviceMemoryBudgetPropertiesEXT *b = p->pNext;
    b->heapBudget[0] = 1024;
    b->heapUsage[0] = used;
    b->heapBudget[1] = 8192;
    b->heapUsage[1] = 128;
}
static const char *test_vendor = "5143", *test_device, *test_index, *test_heap;
static const char *mock_env(const char *name) {
    if (!strcmp(name, "AETHER_VK_VENDOR")) return test_vendor;
    if (!strcmp(name, "AETHER_VK_DEVICE")) return test_device;
    if (!strcmp(name, "AETHER_VK_INDEX")) return test_index;
    if (!strcmp(name, "AETHER_VK_HEAP")) return test_heap;
    return NULL;
}
#define getenv mock_env
#define vkGetPhysicalDeviceFeatures mock_features
#define vkEnumeratePhysicalDevices enumerate
#define vkGetPhysicalDeviceProperties properties
#define vkGetPhysicalDeviceQueueFamilyProperties mock_families
#include "../../../runtime/vulkan/provider.c"

int main(void) {
    Device d = {0};
    AetherGpuCaps info;
    d.memory.memoryTypeCount = 1;
    d.memory.memoryTypes[0].propertyFlags = mapped_flags;
    d.memory.memoryHeaps[0].size = 2048;
    caps(&d, &info);
    assert(info.available_bytes == 0 && info.heap_bytes == 2048);
    d.get_memory = memory;
    used = 512; caps(&d, &info); assert(info.available_bytes == 512);
    used = 1024; caps(&d, &info); assert(info.available_bytes == 1);
    used = 2048; caps(&d, &info); assert(info.available_bytes == 1);
    // A small local heap and a large coherent system heap, as on a hybrid laptop.
    d.props.deviceType = VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU;
    d.memory.memoryHeapCount = 2;
    d.memory.memoryHeaps[0].flags = VK_MEMORY_HEAP_DEVICE_LOCAL_BIT;
    d.memory.memoryHeaps[1].size = 16384;
    d.memory.memoryTypeCount = 3;
    d.memory.memoryTypes[0] = (VkMemoryType){mapped_flags, 1};
    d.memory.memoryTypes[1] = (VkMemoryType){mapped_flags | VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0};
    d.memory.memoryTypes[2] = (VkMemoryType){mapped_flags | VK_MEMORY_PROPERTY_HOST_CACHED_BIT, 1};
    assert(configure_heap(&d) == VK_SUCCESS);
    assert(memory_type(&d, 7, 0) == 1 && memory_type(&d, 7, 1) == 2);
    caps(&d, &info);
    assert(info.heap_bytes == 2048 && info.available_bytes == 1);
    test_heap = "shared";
    assert(configure_heap(&d) == VK_SUCCESS);
    caps(&d, &info);
    assert(info.heap_bytes == 16384 && info.available_bytes == 8064);
    assert(memory_type(&d, 7, 0) == 2 && memory_type(&d, 3, 0) == UINT32_MAX);
    d.memory.memoryTypes[2].heapIndex = 0;
    assert(configure_heap(&d) == VK_ERROR_FEATURE_NOT_PRESENT);
    d.memory.memoryTypes[2].heapIndex = 1;
#ifdef VK_AMD_device_coherent_memory
    d.memory.memoryTypes[2].propertyFlags |= VK_MEMORY_PROPERTY_DEVICE_COHERENT_BIT_AMD;
    assert(configure_heap(&d) == VK_ERROR_FEATURE_NOT_PRESENT);
    assert(memory_type(&d, 4, 0) == UINT32_MAX);
    d.memory.memoryTypes[2].propertyFlags &= ~VK_MEMORY_PROPERTY_DEVICE_COHERENT_BIT_AMD;
#endif
    d.props.deviceType = VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU;
    assert(configure_heap(&d) == VK_ERROR_FEATURE_NOT_PRESENT);
    test_heap = "shraed";
    assert(configure_heap(&d) == VK_ERROR_INITIALIZATION_FAILED);
    test_heap = NULL;
    assert(configure_heap(&d) == VK_SUCCESS);
    assert(memory_type(&d, 7, 0) == 1);
    // The default filter selects the second device. No card is hard-coded.
    total = gpu = 2;
    assert(select_gpu(&d) == VK_SUCCESS && (uintptr_t)d.gpu == gpu && calls == 1);
    d.gpu = NULL;
    calls = 0;
    total = gpu = 19;
    assert(select_gpu(&d) == VK_SUCCESS && (uintptr_t)d.gpu == gpu && calls > 1);
    d.gpu = NULL;
    no_compute = gpu;
    assert(select_gpu(&d) == VK_ERROR_FEATURE_NOT_PRESENT && !d.gpu);
    no_compute = 0;
    software = gpu;
    assert(select_gpu(&d) == VK_ERROR_FEATURE_NOT_PRESENT && !d.gpu);
    total = 1;
    assert(select_gpu(&d) == VK_ERROR_FEATURE_NOT_PRESENT && !d.gpu);
    total = 0;
    assert(select_gpu(&d) == VK_ERROR_FEATURE_NOT_PRESENT && !d.gpu);
    // Match an ordinal among multiple compute devices of the same model.
    // Handles 1 and 4 are excluded before counting. 7 and 10 remain.
    total = 12; gpu = 12; no_compute = 1; software = 4;
    test_vendor = "0X1002"; test_device = "0001"; test_index = "1";
    assert(select_gpu(&d) == VK_SUCCESS && (uintptr_t)d.gpu == 10);
    d.gpu = NULL;
    test_index = "2";
    assert(select_gpu(&d) == VK_ERROR_FEATURE_NOT_PRESENT && !d.gpu);
    test_index = "0";
    assert(select_gpu(&d) == VK_SUCCESS && (uintptr_t)d.gpu == 7);
    d.gpu = NULL;
    test_index = NULL; test_device = "0";
    assert(select_gpu(&d) == VK_SUCCESS && (uintptr_t)d.gpu == 3);
    d.gpu = NULL;
    test_device = "fffffffe";
    assert(select_gpu(&d) == VK_ERROR_FEATURE_NOT_PRESENT && !d.gpu);
    const char *invalid[] = {"-1", " 1", "100000000", "0x", "++2", "n/a"};
    for (size_t i = 0; i < sizeof invalid / sizeof invalid[0]; ++i) {
        test_device = invalid[i];
        assert(select_gpu(&d) == VK_ERROR_INITIALIZATION_FAILED && !d.gpu);
    }
    test_device = NULL; test_index = "4294967296";
    assert(select_gpu(&d) == VK_ERROR_INITIALIZATION_FAILED && !d.gpu);
    test_index = "0x1";
    assert(select_gpu(&d) == VK_ERROR_INITIALIZATION_FAILED && !d.gpu);
    test_index = NULL;
    failure = VK_ERROR_INITIALIZATION_FAILED;
    assert(select_gpu(&d) == failure && !d.gpu);
    return 0;
}
