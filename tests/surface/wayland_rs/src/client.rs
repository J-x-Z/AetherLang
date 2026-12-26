use super::*;
use std::collections::HashSet;
use std::os::fd::AsFd;
use std::time::Instant;
use wayland_client::protocol::{
    wl_buffer, wl_callback, wl_compositor, wl_registry, wl_shm, wl_shm_pool, wl_surface,
};
use wayland_client::{Connection, Dispatch, Proxy, QueueHandle, WEnum};

#[derive(Default)]
struct State {
    shm: Option<u32>,
    compositor: Option<u32>,
    formats: u32,
    frames: u32,
    releases: u32,
}
impl Dispatch<wl_registry::WlRegistry, ()> for State {
    fn event(
        s: &mut Self,
        _: &wl_registry::WlRegistry,
        e: wl_registry::Event,
        _: &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        match e {
            wl_registry::Event::Global { name, interface, version } => match interface.as_str() {
                "wl_compositor" => {
                    assert_eq!(version, 5);
                    assert!(s.compositor.replace(name).is_none());
                }
                "wl_shm" => {
                    assert_eq!(version, 1);
                    assert!(s.shm.replace(name).is_none());
                }
                _ => panic!("unexpected global"),
            },
            _ => panic!("unexpected registry event"),
        }
    }
}
impl Dispatch<wl_shm::WlShm, ()> for State {
    fn event(
        s: &mut Self,
        _: &wl_shm::WlShm,
        e: wl_shm::Event,
        _: &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        assert!(matches!(e, wl_shm::Event::Format { format: WEnum::Value(wl_shm::Format::Xrgb8888) }));
        s.formats += 1;
    }
}
impl Dispatch<wl_buffer::WlBuffer, u32> for State {
    fn event(
        s: &mut Self,
        _: &wl_buffer::WlBuffer,
        e: wl_buffer::Event,
        n: &u32,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        assert!(matches!(e, wl_buffer::Event::Release));
        s.releases += 1;
        assert_eq!(s.releases, *n);
    }
}
impl Dispatch<wl_callback::WlCallback, u32> for State {
    fn event(
        s: &mut Self,
        _: &wl_callback::WlCallback,
        e: wl_callback::Event,
        n: &u32,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        assert!(matches!(e, wl_callback::Event::Done{callback_data} if callback_data==*n));
        s.frames += 1;
        assert_eq!(s.frames, *n);
    }
}
wayland_client::delegate_noop!(State: wl_compositor::WlCompositor);
wayland_client::delegate_noop!(State: wl_surface::WlSurface);
wayland_client::delegate_noop!(State: wl_shm_pool::WlShmPool);

pub fn run(socket: UnixStream, frames: u32, samples: u32) {
    let conn = Connection::from_socket(socket).unwrap();
    let mut queue = conn.new_event_queue::<State>();
    let q = queue.handle();
    let registry = conn.display().get_registry(&q, ());
    let mut state = State::default();
    queue.roundtrip(&mut state).unwrap();
    let compositor = registry.bind::<wl_compositor::WlCompositor, _, _>(state.compositor.unwrap(), 4, &q, ());
    let shm = registry.bind::<wl_shm::WlShm, _, _>(state.shm.unwrap(), 1, &q, ());
    queue.roundtrip(&mut state).unwrap();
    assert_eq!(state.formats, 1);
    let surface = compositor.create_surface(&q, ());
    assert_eq!(surface.version(), 4);
    let mut ids = HashSet::new();
    let mut frame_times = Vec::new();
    for serial in 1..=frames {
        let name = format!("shm-{}", std::process::id());
        let f = File::options().read(true).write(true).create_new(true).open(&name).unwrap();
        std::fs::remove_file(name).unwrap();
        f.write_all_at(&image(serial), 0).unwrap();
        let pool = shm.create_pool(f.as_fd(), SIZE as i32, &q, ());
        drop(f);
        let buffer = pool.create_buffer(0, W, H, W * 4, wl_shm::Format::Xrgb8888, &q, serial);
        let pool_id = pool.id().protocol_id();
        pool.destroy();
        assert!(!pool.is_alive());
        surface.attach(Some(&buffer), 0, 0);
        surface.damage_buffer(0, 0, W, H);
        let callback = surface.frame(&q, serial);
        surface.commit();
        let start = Instant::now();
        queue.roundtrip(&mut state).unwrap();
        frame_times.push(start.elapsed().as_nanos());
        assert_eq!((state.frames, state.releases), (serial, serial));
        assert!(!callback.is_alive() && buffer.is_alive());
        ids.insert(pool_id);
        buffer.destroy();
        assert!(!buffer.is_alive());
        queue.roundtrip(&mut state).unwrap();
    }
    surface.destroy();
    queue.roundtrip(&mut state).unwrap();
    assert!(!surface.is_alive());
    let mut sync_times = Vec::new();
    for i in 0..(16 + samples) {
        let start = Instant::now();
        queue.roundtrip(&mut state).unwrap();
        let elapsed = start.elapsed().as_nanos();
        if i >= 16 {
            sync_times.push(elapsed);
        }
    }
    println!(
        "{{\"frames\":{},\"released\":{},\"pool_ids\":{},\"frame_flush_ns\":{:?},\"sync_ns\":{:?}}}",
        state.frames,
        state.releases,
        ids.len(),
        frame_times,
        sync_times
    );
}
