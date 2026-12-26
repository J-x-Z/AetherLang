/* Native libwayland-server globals and its built-in POSIX SHM pool. */
#include <wayland-server.h>
#include <assert.h>
static unsigned closed;
static void disconnect(struct wl_listener *l,void *data) {
    (void)l;(void)data;
    closed=1;
}
int reference_server(int fd) {
    struct wl_display *display=wl_display_create();
    assert(display && !wl_display_init_shm(display));
    struct wl_client *client=wl_client_create(display,fd);
    struct wl_listener l={.notify=disconnect};
    assert(client);
    wl_client_add_destroy_listener(client,&l);
    struct wl_event_loop *loop=wl_display_get_event_loop(display);
    for (unsigned i=0; i<100 && !closed; ++i) {
        assert(!wl_event_loop_dispatch(loop,500));
        wl_display_flush_clients(display);
    }
    assert(closed);
    wl_display_destroy(display);
    return 0;
}
