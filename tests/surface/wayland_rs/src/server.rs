use super::*;
use rustix::event::{poll, PollFd, PollFlags, Timespec};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use wayland_backend::server::{ClientData, ClientId, DisconnectReason};
use wayland_server::protocol::{wl_buffer, wl_callback, wl_compositor, wl_shm, wl_shm_pool, wl_surface};
use wayland_server::{
    Client, DataInit, Dispatch, Display, DisplayHandle, GlobalDispatch, New, Resource, WEnum,
};

#[derive(Default)]
struct State {
    buffer: Option<wl_buffer::WlBuffer>,
    callback: Option<wl_callback::WlCallback>,
    damaged: bool,
    frames: u32,
    fds: u32,
    pools: u32,
    buffers: u32,
    surfaces: u32,
}
struct Life(AtomicBool);
impl ClientData for Life {
    fn disconnected(&self, _: ClientId, _: DisconnectReason) {
        self.0.store(true, Ordering::Release);
    }
}
impl GlobalDispatch<wl_compositor::WlCompositor, ()> for State {
    fn bind(
        _: &mut Self,
        _: &DisplayHandle,
        _: &Client,
        id: New<wl_compositor::WlCompositor>,
        _: &(),
        init: &mut DataInit<'_, Self>,
    ) {
        let c = init.init(id, ());
        assert_eq!(c.version(), 4);
    }
}
impl GlobalDispatch<wl_shm::WlShm, ()> for State {
    fn bind(
        _: &mut Self,
        _: &DisplayHandle,
        _: &Client,
        id: New<wl_shm::WlShm>,
        _: &(),
        init: &mut DataInit<'_, Self>,
    ) {
        init.init(id, ()).format(wl_shm::Format::Xrgb8888);
    }
}
impl Dispatch<wl_compositor::WlCompositor, ()> for State {
    fn request(
        _: &mut Self,
        _: &Client,
        _: &wl_compositor::WlCompositor,
        r: wl_compositor::Request,
        _: &(),
        _: &DisplayHandle,
        init: &mut DataInit<'_, Self>,
    ) {
        let wl_compositor::Request::CreateSurface { id } = r else { panic!("expected surface") };
        init.init(id, ());
    }
}
impl Dispatch<wl_shm::WlShm, ()> for State {
    fn request(
        s: &mut Self,
        _: &Client,
        _: &wl_shm::WlShm,
        r: wl_shm::Request,
        _: &(),
        _: &DisplayHandle,
        init: &mut DataInit<'_, Self>,
    ) {
        let wl_shm::Request::CreatePool { id, fd, size } = r else { panic!("expected pool") };
        assert_eq!(size, SIZE as i32);
        let file = File::from(fd);
        assert_eq!(file.metadata().unwrap().len(), SIZE as u64);
        init.init(id, file);
        s.fds += 1;
    }
}
impl Dispatch<wl_shm_pool::WlShmPool, File> for State {
    fn request(
        s: &mut Self,
        _: &Client,
        _: &wl_shm_pool::WlShmPool,
        r: wl_shm_pool::Request,
        file: &File,
        _: &DisplayHandle,
        init: &mut DataInit<'_, Self>,
    ) {
        match r {
            wl_shm_pool::Request::CreateBuffer { id, offset, width, height, stride, format } => {
                assert_eq!((offset, width, height, stride), (0, W, H, W * 4));
                assert_eq!(format, WEnum::Value(wl_shm::Format::Xrgb8888));
                init.init(id, file.try_clone().unwrap());
            }
            wl_shm_pool::Request::Destroy => s.pools += 1,
            _ => panic!("unexpected pool request"),
        }
    }
}
impl Dispatch<wl_buffer::WlBuffer, File> for State {
    fn request(
        s: &mut Self,
        _: &Client,
        _: &wl_buffer::WlBuffer,
        r: wl_buffer::Request,
        _: &File,
        _: &DisplayHandle,
        _: &mut DataInit<'_, Self>,
    ) {
        assert!(matches!(r, wl_buffer::Request::Destroy));
        s.buffers += 1;
    }
}
impl Dispatch<wl_callback::WlCallback, ()> for State {
    fn request(
        _: &mut Self,
        _: &Client,
        _: &wl_callback::WlCallback,
        _: wl_callback::Request,
        _: &(),
        _: &DisplayHandle,
        _: &mut DataInit<'_, Self>,
    ) {
        unreachable!()
    }
}
impl Dispatch<wl_surface::WlSurface, ()> for State {
    fn request(
        s: &mut Self,
        _: &Client,
        _: &wl_surface::WlSurface,
        r: wl_surface::Request,
        _: &(),
        _: &DisplayHandle,
        init: &mut DataInit<'_, Self>,
    ) {
        match r {
            wl_surface::Request::Attach { buffer: Some(buffer), x: 0, y: 0 } => s.buffer = Some(buffer),
            wl_surface::Request::DamageBuffer { x: 0, y: 0, width: W, height: H } => s.damaged = true,
            wl_surface::Request::Frame { callback } => s.callback = Some(init.init(callback, ())),
            wl_surface::Request::Commit => {
                s.frames += 1;
                assert!(s.damaged && s.pools == s.frames);
                let buffer = s.buffer.take().unwrap();
                let mut bytes = [0u8; SIZE];
                buffer.data::<File>().unwrap().read_exact_at(&mut bytes, 0).unwrap();
                for (x, b) in bytes.chunks_exact(4).enumerate() {
                    assert_eq!(
                        u32::from_ne_bytes(b.try_into().unwrap()),
                        0xff000000 | s.frames << 16 | x as u32
                    );
                }
                s.callback.take().unwrap().done(s.frames);
                buffer.release();
                s.damaged = false;
            }
            wl_surface::Request::Destroy => s.surfaces += 1,
            _ => panic!("unexpected surface request"),
        }
    }
}

pub fn run(socket: UnixStream, frames: u32) {
    let mut display = Display::<State>::new().unwrap();
    let mut handle = display.handle();
    handle.create_global::<State, wl_compositor::WlCompositor, _>(5, ());
    handle.create_global::<State, wl_shm::WlShm, _>(1, ());
    let life = Arc::new(Life(AtomicBool::new(false)));
    let _client = handle.insert_client(socket, life.clone()).unwrap();
    let mut state = State::default();
    while !life.0.load(Ordering::Acquire) {
        let mut fds = [PollFd::new(&display, PollFlags::IN)];
        let timeout = Timespec { tv_sec: 10, tv_nsec: 0 };
        assert_eq!(poll(&mut fds, Some(&timeout)).unwrap(), 1);
        display.dispatch_clients(&mut state).unwrap();
        display.flush_clients().unwrap();
    }
    assert_eq!(
        (state.frames, state.fds, state.buffers, state.pools, state.surfaces),
        (frames, frames, frames, frames, 1)
    );
    println!(
        "{{\"frames\":{},\"fds\":{},\"buffers\":{},\"pools\":{}}}",
        state.frames, state.fds, state.buffers, state.pools
    );
}
