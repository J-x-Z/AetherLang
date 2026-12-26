//! Hosted language functions. Explicit declarations may shadow these names.
use crate::frontend::ast::{Effect, EffectSet};
use crate::types::{PointerWidth, PrimitiveType as P, ResolvedType as T};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HostBuiltin {
    Print,
    Println,
    PrintI64,
    PrintlnI64,
    Puts,
    Alloc,
    Malloc,
    Free,
    Atof,
    Strcmp,
    Exit,
    Assert,
}

pub fn host_builtin_names() -> &'static [&'static str] {
    &[
        "print",
        "println",
        "print_i64",
        "println_i64",
        "puts",
        "alloc",
        "malloc",
        "free",
        "atof",
        "strcmp",
        "exit",
        "assert",
    ]
}

pub fn host_builtin(name: &str) -> Option<HostBuiltin> {
    use HostBuiltin::*;
    Some(match name {
        "print" => Print,
        "println" => Println,
        "print_i64" => PrintI64,
        "println_i64" => PrintlnI64,
        "puts" => Puts,
        "alloc" => Alloc,
        "malloc" => Malloc,
        "free" => Free,
        "atof" => Atof,
        "strcmp" => Strcmp,
        "exit" => Exit,
        "assert" => Assert,
        _ => return None,
    })
}

impl HostBuiltin {
    pub fn params(self, width: PointerWidth) -> Vec<T> {
        let bytes = T::Pointer(Box::new(T::U8));
        use HostBuiltin::*;
        match self {
            Print | Println | Puts | Free | Atof => vec![bytes],
            PrintI64 | PrintlnI64 => vec![T::I64],
            // Preserve existing u64 calls on 64-bit hosts; never narrow a
            // u64 argument silently when compiling for a 32-bit target.
            Alloc | Malloc => vec![T::Primitive(match width {
                PointerWidth::W32 => P::U32,
                PointerWidth::W64 => P::U64,
            })],
            Strcmp => vec![bytes.clone(), bytes],
            Exit => vec![T::I32],
            Assert => vec![T::BOOL],
        }
    }

    pub fn result(self) -> T {
        use HostBuiltin::*;
        match self {
            Alloc | Malloc => T::Pointer(Box::new(T::U8)),
            Puts | Strcmp => T::I32,
            Atof => T::F64,
            Exit => T::NEVER,
            _ => T::UNIT,
        }
    }

    pub fn effects(self) -> EffectSet {
        use HostBuiltin::*;
        let effects = match self {
            Print | Println | PrintI64 | PrintlnI64 | Puts => vec![Effect::IO],
            Alloc | Malloc | Free => vec![Effect::Alloc],
            // Reads through raw pointers are effects even without mutation.
            Atof | Strcmp => vec![Effect::Read],
            Exit | Assert => vec![Effect::Panic],
        };
        EffectSet {
            is_pure: false,
            effects,
        }
    }
}

/// Use the requested target for both module overlays and CRT declarations.
pub fn windows_target(target: &str) -> bool {
    (target == "native" && cfg!(windows)) || target.split('-').any(|part| part == "windows")
}

/// The standalone compiler consumes the same table via scripts/host_headers.py.
/// Lookup is also used by C codegen for the fixed char* and FILE* positions.
pub fn header_rule(name: &str, windows: bool) -> Option<&'static str> {
    use std::collections::HashMap;
    use std::sync::OnceLock;
    static RULES: OnceLock<HashMap<&str, &str>> = OnceLock::new();
    RULES.get_or_init(|| {
        let mut rules = HashMap::new();
        for line in include_str!("host_abi.def").lines() {
            let mut fields = line.split('#').next().unwrap_or_default().split_ascii_whitespace();
            if let Some(signature) = fields.next() {
                for symbol in fields {
                    rules.insert(symbol, signature);
                }
            }
        }
        rules
    }).get(name).copied().and_then(|rule| match rule.strip_prefix("win:") {
        Some(signature) => windows.then_some(signature),
        None => Some(rule),
    })
}

/// Fixed C names are ABI contracts in hosted programs. Aliases such as
/// print and alloc are language functions and have no C header entry.
pub fn host_c_signature(name: &str, width: PointerWidth, long_bits: Option<u8>, windows: bool) -> Option<(Vec<T>, T, bool)> {
    let rule = header_rule(name, windows)?;
    if rule.contains('?') { return None; }
    let slot = |kind| Some(match kind {
        b'c' | b's' | b'p' | b'f' => T::Pointer(Box::new(T::U8)),
        b'e' => T::Pointer(Box::new(T::Pointer(Box::new(T::U8)))),
        b'v' => T::UNIT,
        b'n' => T::Primitive(match width { PointerWidth::W32 => P::U32, PointerWidth::W64 => P::U64 }),
        b'i' => T::I32, b'u' => T::U32,
        b'q' => T::I64, b'Q' => T::U64,
        b'l' | b'L' => match (kind, long_bits?) {
            (b'l', 32) => T::I32, (b'l', 64) => T::I64,
            (b'L', 32) => T::U32, (b'L', 64) => T::U64,
            _ => return None,
        },
        b'r' => T::F32, b'd' => T::F64,
        _ => return None,
    });
    let mut slots = rule.trim_end_matches('+').bytes();
    let result = slot(slots.next()?)?;
    Some((slots.map(slot).collect::<Option<Vec<_>>>()?, result, rule.ends_with('+')))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NumberConversion { Float, Double, Long, ULong, LongLong, ULongLong }

impl NumberConversion {
    pub fn lookup(name: &str) -> Option<Self> {
        Some(match header_rule(name, false)? {
            "rce" => Self::Float, "dce" => Self::Double,
            "lcei" => Self::Long, "Lcei" => Self::ULong,
            "qcei" => Self::LongLong, "Qcei" => Self::ULongLong,
            _ => return None,
        })
    }

    pub fn c_result(self) -> &'static str {
        match self {
            Self::Float => "float", Self::Double => "double",
            Self::Long => "long", Self::ULong => "unsigned long",
            Self::LongLong => "long long", Self::ULongLong => "unsigned long long",
        }
    }

    pub fn has_base(self) -> bool {
        !matches!(self, Self::Float | Self::Double)
    }
}
