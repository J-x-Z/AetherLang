/* An ordinary libwayland-client consumer. No Aether header or helper. */
#define _GNU_SOURCE
#include <wayland-client.h>
#include <assert.h>
#include <fcntl.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

enum { WIDTH=64, HEIGHT=32, SIZE=WIDTH*HEIGHT*4, FRAMES=64 };
struct state {
    struct wl_compositor *compositor;
    struct wl_shm *shm;
    unsigned released, frames, formats;
};

static void format(void *opaque,struct wl_shm *shm,uint32_t value) {
    struct state *s=opaque;
    assert(s->shm==shm && value==WL_SHM_FORMAT_XRGB8888);
    s->formats++;
}
static const struct wl_shm_listener formats={format};
static void global(void *opaque,struct wl_registry *reg,uint32_t name,const char *iface,uint32_t version) {
    struct state *s=opaque;
    if (!strcmp(iface,wl_compositor_interface.name)) {
        assert(version>=4);
        s->compositor=wl_registry_bind(reg,name,&wl_compositor_interface,4);
    } else if (!strcmp(iface,wl_shm_interface.name)) {
        s->shm=wl_registry_bind(reg,name,&wl_shm_interface,1);
        assert(!wl_shm_add_listener(s->shm,&formats,s));
    }
}
static void removed(void *opaque,struct wl_registry *reg,uint32_t name) {
    (void)opaque;(void)reg;(void)name;
    assert(0);
}
static const struct wl_registry_listener registry={global,removed};
static void released(void *opaque,struct wl_buffer *b) {
    struct state *s=opaque;(void)b;
    s->released++;
}
static void callback(void *opaque,struct wl_callback *cb,uint32_t time) {
    struct state *s=opaque;
    assert(time==++s->frames);
    wl_callback_destroy(cb);
}
static const struct wl_callback_listener frame_done={callback};
static const struct wl_buffer_listener freed={released};

int reference_client(int fd) {
    struct state s={0};
    struct wl_display *d=wl_display_connect_to_fd(fd);
    assert(d);
    struct wl_registry *reg=wl_display_get_registry(d);
    assert(!wl_registry_add_listener(reg,&registry,&s));
    assert(wl_display_roundtrip(d)>=0 && s.shm && s.compositor);
    struct wl_surface *w=wl_compositor_create_surface(s.compositor);
    int file=memfd_create("frame",MFD_CLOEXEC|MFD_ALLOW_SEALING);
    assert(file>=0 && !ftruncate(file,SIZE));
    assert(!fcntl(file,F_ADD_SEALS,F_SEAL_SHRINK|F_SEAL_GROW|F_SEAL_SEAL));
    uint32_t *image=mmap(NULL,SIZE,PROT_READ|PROT_WRITE,MAP_SHARED,file,0);
    assert(image!=MAP_FAILED);
    struct wl_shm_pool *pool=wl_shm_create_pool(s.shm,file,SIZE);
    struct wl_buffer *b=wl_shm_pool_create_buffer(pool,0,WIDTH,HEIGHT,4*WIDTH,WL_SHM_FORMAT_XRGB8888);
    assert(b && !wl_buffer_add_listener(b,&freed,&s));
    wl_shm_pool_destroy(pool); /* buffer and its backing must outlive the pool */
    close(file);
    for (unsigned i=1;i<=FRAMES;i++) {
        for (uint32_t k=0;k<WIDTH*HEIGHT;k++) image[k]=0xff000000u|(i<<16)|k;
        wl_surface_attach(w,b,0,0);
        wl_surface_damage_buffer(w,0,0,WIDTH,HEIGHT);
        struct wl_callback *cb=wl_surface_frame(w);
        assert(!wl_callback_add_listener(cb,&frame_done,&s));
        wl_surface_commit(w);
        while (s.released<i || s.frames<i) assert(wl_display_dispatch(d)>=0);
        assert(s.frames==i && s.released==i);
    }
    assert(s.formats==1 && !munmap(image,SIZE));
    wl_buffer_destroy(b);
    wl_surface_destroy(w);
    assert(wl_display_roundtrip(d)>=0);
    wl_shm_destroy(s.shm);
    wl_compositor_destroy(s.compositor);
    wl_registry_destroy(reg);
    assert(!wl_display_get_error(d));
    wl_display_disconnect(d);
    return 0;
}
