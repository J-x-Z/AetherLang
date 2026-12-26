#include "protocol.hpp"
#include <cassert>

int main() {
    using namespace awp_wayland;
    auto client=open(AW_CLIENT,16);
    auto server=open(AW_SERVER,16);
    assert(client && server);
    AWRef display{};
    assert(!aw_lookup(client.get(),1,&display));
    uint8_t wire[128];
    AWOutput out{};
    out.data=wire;
    out.capacity=sizeof wire;
    assert(!awp_wayland_wl_display_request_sync(client.get(),&display,&out,2));
    AWEvent e{};
    assert(!aw_decode(server.get(),wire,out.size,out.fds,out.fd_count,&e));
    assert(static_cast<Message>(e.index)==Message::id_wl_display_request_sync);
    assert(e.args[0].value==2);
    Handlers h{};
    h.on_wl_display_request_sync=[](void *,const AWEvent *event) -> int32_t {
        return event->sender.id==1 ? 0 : AW_OBJECT;
    };
    assert(!awp_wayland_dispatch(&h,&e));
}
