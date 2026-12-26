// Minimal wayland-rs peers bound to one inherited socket each. No display
// socket discovery, native libwayland dependency or desktop interaction.
use std::fs::File;
use std::os::fd::{FromRawFd, RawFd};
use std::os::unix::fs::FileExt;
use std::os::unix::net::UnixStream;

mod client;
mod server;

const W: i32 = 64;
const H: i32 = 32;
const SIZE: usize = W as usize * H as usize * 4;

fn image(serial: u32) -> Vec<u8> {
    (0..W * H).flat_map(|x| (0xff000000 | serial << 16 | x as u32).to_ne_bytes()).collect()
}

fn main() {
    let args: Vec<_> = std::env::args().collect();
    let fd: RawFd = args[2].parse().unwrap();
    let frames: u32 = args[3].parse().unwrap();
    assert!(fd > 2 && (1..=255).contains(&frames));
    // The Python harness creates the pair and passes this endpoint exactly once.
    let stream = unsafe { UnixStream::from_raw_fd(fd) };
    match args[1].as_str() {
        "client" => client::run(stream, frames, args[4].parse().unwrap()),
        "server" => server::run(stream, frames),
        _ => panic!("unknown endpoint"),
    }
}
