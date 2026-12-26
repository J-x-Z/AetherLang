use aether_systems::{
    device::{Device, Kind},
    ir::{execute, Field, Op},
    queue::{self, Format},
    Endian, Error, Result, Width,
};

fn main() -> Result<()> {
    let mut bytes = [0u8; 16];
    let mut field = Field::new(1, Width::U16, Endian::Big).signed();
    field.bits = 10;
    field.shift = 2;
    field.write(&mut bytes, (-7i64) as u64)?;
    assert_eq!(field.read(&bytes)? as i64, -7);
    assert_eq!(&bytes[1..3], &[15, 228]);
    let program = [
        Op::Store {
            offset: 4,
            width: Width::U32,
            value: 17,
        },
        Op::Store {
            offset: 4,
            width: Width::U32,
            value: 33,
        },
        Op::Load {
            offset: 4,
            width: Width::U32,
            register: 1,
        },
        Op::Fill {
            offset: 8,
            bytes: 4,
            value: 0xAA,
        },
        Op::Fill {
            offset: 12,
            bytes: 4,
            value: 0xAA,
        },
        Op::Signal { bit: 63 },
    ];
    let mut plain = bytes;
    let baseline = execute(&mut plain, &program, false)?;
    let r = execute(&mut bytes, &program, true)?;
    assert_eq!(
        (plain, baseline.registers, baseline.events),
        (bytes, r.registers, r.events)
    );
    assert_eq!(
        (r.registers[1], r.events, r.discarded, r.coalesced),
        (33, 1u64 << 63, 1, 1)
    );
    assert_eq!(bytes[8..], [0xaa; 8]);
    let saved = bytes;
    let bad = [
        Op::Fill {
            offset: 0,
            bytes: 4,
            value: 0,
        },
        Op::Signal { bit: 64 },
    ];
    assert!(execute(&mut bytes, &bad, true).is_err());
    assert_eq!(bytes, saved);

    let split = queue::layout(Format::Split, 8, true, true)?;
    let packed = queue::layout(Format::Packed, 8, false, true)?;
    assert_eq!((split.descriptor_bytes, packed.driver_bytes), (128, 4));
    assert!(matches!(queue::channel(3), Err(Error::InvalidCapacity)));
    let (tx, mut rx) = queue::channel(4)?;
    assert_eq!(tx.push(&[1, 2, 3, 4, 5])?, 4);
    assert_eq!(tx.push(&[5])?, 0);
    let mut values = [0u64; 4];
    assert_eq!(rx.pop(&mut values)?, 4);
    assert_eq!(values, [1, 2, 3, 4]);
    std::thread::scope(|scope| {
        for value in 6..10 {
            let sender = tx.clone();
            scope.spawn(move || {
                while sender.push(&[value]).unwrap() == 0 {
                    std::thread::yield_now();
                }
            });
        }
    });
    drop(tx);
    assert_eq!(rx.pop(&mut values)?, 4);
    values.sort_unstable();
    assert_eq!(values, [6, 7, 8, 9]);

    for kind in [
        Kind::Console,
        Kind::Timer,
        Kind::Input,
        Kind::Sensor,
        Kind::SharedMemory,
        Kind::Gpu,
    ] {
        let mut dev = Device::open(kind)?;
        let id = u64::from((dev.spec().device << 16) | dev.spec().vendor);
        assert_eq!(dev.read(0, Width::U32)?, id);
    }
    let mut timer = Device::open(Kind::Timer)?;
    assert!(timer.advance(1).is_err());
    timer.start(timer.spec().required)?;
    timer.write(40, Width::U64, 20)?;
    timer.advance(19)?;
    assert_eq!(timer.pending(), 0);
    timer.advance(1)?;
    assert_eq!((timer.read(32, Width::U64)?, timer.pending()), (20, 4));
    timer.write(28, Width::U32, 4)?;
    assert_eq!(timer.pending(), 0);
    let mut sensor = Device::open(Kind::Sensor)?;
    sensor.start(sensor.spec().required)?;
    sensor.sample(0x12345678)?;
    assert_eq!(sensor.read(32, Width::U32)?, 0x12345678);
    assert_eq!(sensor.read(36, Width::U16)?, 271);
    println!("IR=33 MPSC=4 timer=20 sensor=305419896 devices=6");
    Ok(())
}
