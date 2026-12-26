use std::time::Instant;

#[cfg(not(reference))]
extern "C" {
    fn aq_version() -> u32;
    fn aq_step(word: u32, op: u32) -> u32;
    fn aq_transform(words: *mut u32, n: u32, salt: u32);
}
#[cfg(reference)]
unsafe fn aq_version() -> u32 { 1 }
#[cfg(reference)]
unsafe fn aq_step(x: u32, _: u32) -> u32 {
    x.rotate_left(11).wrapping_mul(1664525).wrapping_add(1013904223)
}
#[cfg(reference)]
unsafe fn aq_transform(p: *mut u32, n: u32, salt: u32) {
    for (i, x) in std::slice::from_raw_parts_mut(p, n as usize).iter_mut().enumerate() {
        *x = (*x ^ salt).swap_bytes().wrapping_add((i as u32).wrapping_mul(33));
    }
}
fn main() {
    assert_eq!(unsafe { aq_version() }, 1);
    let mut args = std::env::args().skip(1).map(|s| s.parse::<u32>().unwrap());
    let seed = args.next().unwrap_or(23);
    let count = args.next().unwrap_or(250000);
    let rounds = args.next().unwrap_or(128);
    let mut q: Vec<u32> = (0..8191u32).map(|i| seed ^ i.wrapping_mul(2654435761)).collect();
    let mut x = seed;
    let t0 = Instant::now();
    for i in 0..count { x = unsafe { aq_step(x ^ i, 17) }; }
    let t1 = Instant::now();
    // q owns all words exclusively for the entire synchronous call.
    for r in 0..rounds { unsafe { aq_transform(q.as_mut_ptr(), q.len() as u32, seed.wrapping_add(r)) } }
    let t2 = Instant::now();
    let hash = q.into_iter().fold(0u32, |h, v| h.wrapping_mul(31).wrapping_add(v));
    println!("71017 {} {} {} {}", x, hash, (t1-t0).as_nanos(), (t2-t1).as_nanos());
}
