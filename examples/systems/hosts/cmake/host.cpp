#include "asys_blocks.h"
#include "asys_dx.h"
#include "asys_endpoint.h"
#include "asys_profile.h"
#include "asys_protocol.h"
#include "asys_queue.h"
#include "asys_vector.h"
#include "devices/timer/device.h"
#include <cstdint>
#include <cstdio>
#include <memory>

int main() {
    if (aq_abi()!=1 || asdev_abi()!=1 || asys_region_abi()!=1 || ap_abi()!=1 ||
        adx_abi()!=1 || avp_abi()!=1 || asys_blocks_abi()!=1 || asys_vector_abi()!=1) return 1;
    std::unique_ptr<AQSignal, decltype(&aq_signal_drop)> wake(aq_signal_new(), aq_signal_drop);
    if (!wake || aq_signal_raise(wake.get()) || aq_signal_wait(wake.get(),100)) return 2;

    AVDevice *ptr=nullptr;
    if (avd_timer_new(&ptr)) return 3;
    std::unique_ptr<AVDevice, decltype(&asdev_close)> timer(ptr,asdev_close);
    uint8_t data[8]={20};
    if (asdev_start(timer.get(),1) ||
        avd_timer_mmio(timer.get(),avd_timer_addr_deadline,8,1,data) ||
        asdev_advance(timer.get(),20) || asdev_pending(timer.get())!=AV_TIMER_BIT) return 4;
    alignas(64) uint8_t storage[256]={};
    std::unique_ptr<void, decltype(&ag_pool_destroy)> pool(
        ag_pool_new(storage,sizeof storage,sizeof storage,4,1),ag_pool_destroy);
    if (!pool) return 5;
    std::unique_ptr<void, decltype(&ag_pace_destroy)> pace(ag_pace_new(1,1),ag_pace_destroy);
    if (!pace || ag_pace_window(pace.get(),0,AG_PACE_BALANCED,1,2,0)) return 8;

    // Exercise failure paths without submitting work to a GPU or opening a socket.
    AGCmdPlan *plan=nullptr;
    if (asdev_gpu_take(nullptr,nullptr,0,0,0,nullptr,0,0,nullptr,&plan)!=AS_INVALID || plan) return 6;
    if (ap_transport_init(nullptr,AP_IN_PROCESS,nullptr,nullptr,nullptr)!=AP_INVALID) return 7;
    std::puts("timer=20 signal=1 pool=1");
}
