// A persistent software surface lets us compare partial redraws to a full
// reference on every frame. A newly acquired image has no valid old pixels.
// rustc --edition=2021 -O viewport_host.rs -L native=<directory of libaether_viewport.a>
#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
struct Rect {
    x: i32,
    y: i32,
    width: i32,
    height: i32,
}

#[repr(C)]
#[derive(Default)]
struct Batch {
    count: u64,
    rects: [Rect; 16],
}

#[link(name = "aether_viewport", kind = "static")]
extern "C" {
    fn aether_viewport_collect(bounds: *const Rect, input: *const Rect, len: u64, out: *mut Batch) -> i32;
}

fn repaint(bounds: Rect, changed: &[Rect], preserved: bool) -> Batch {
    let mut batch = Batch::default();
    let input = if preserved { changed } else { std::slice::from_ref(&bounds) };
    // The library borrows all three buffers for one synchronous call.
    let code = unsafe {
        aether_viewport_collect(&bounds, input.as_ptr(), input.len() as u64, &mut batch)
    };
    assert_eq!(code, 0);
    assert!(batch.count <= batch.rects.len() as u64);
    batch
}

fn main() {
    let mut previous = Rect::default();
    let mut pixels = Vec::new();
    let mut written = 0_u64;
    let mut reference = 0_u64;
    for frame in 0..240 {
        let (w, h) = if frame < 120 { (320, 180) } else { (256, 144) };
        let bounds = Rect { x: 0, y: 0, width: w, height: h };
        // Simulate a fresh image even at unchanged dimensions.
        let preserved = frame % 60 != 0;
        if !preserved {
            pixels = vec![255_u8; (w * h) as usize];
        }
        let current = Rect { x: (frame * 3) % (w + 20) - 12, y: 31, width: 22, height: 19 };
        let changes = repaint(bounds, &[previous, current], preserved);
        for r in &changes.rects[..changes.count as usize] {
            assert!(r.width > 0 && r.height > 0 && r.x >= 0 && r.y >= 0);
            assert!(r.x + r.width <= w && r.y + r.height <= h);
            for y in r.y..r.y + r.height {
                for x in r.x..r.x + r.width {
                    let hit = (current.x..current.x + current.width).contains(&x)
                        && (current.y..current.y + current.height).contains(&y);
                    pixels[(y * w + x) as usize] = u8::from(hit);
                    written += 1;
                }
            }
        }
        let mut full = vec![0_u8; pixels.len()];
        for row in full.chunks_exact_mut(w as usize).skip(31).take(19) {
            row[current.x.clamp(0, w) as usize..(current.x + 22).clamp(0, w) as usize].fill(1);
        }
        assert_eq!(pixels, full, "incorrect damage on frame {frame}");
        reference += full.len() as u64;
        previous = current;
    }
    assert!(written < reference);
    println!("frames=240 pixel_writes={written} full_reference={reference}");
}
