//! Type System for AetherLang
#![allow(dead_code)]

use super::PointerWidth;

/// Primitive types
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum PrimitiveType {
    I8, I16, I32, I64, Isize(PointerWidth),
    U8, U16, U32, U64, Usize(PointerWidth),
    F32, F64,
    Bool,
    Char,
    Unit,
    Never,
}

impl PrimitiveType {
    /// Get the size in bytes
    pub fn size_of(&self) -> usize {
        match self {
            Self::I8 | Self::U8 | Self::Bool => 1,
            Self::I16 | Self::U16 => 2,
            Self::I32 | Self::U32 | Self::F32 | Self::Char => 4,
            Self::I64 | Self::U64 | Self::F64 => 8,
            Self::Isize(width) | Self::Usize(width) => width.bytes(),
            Self::Unit | Self::Never => 0,
        }
    }
    
    /// Get the alignment
    pub fn align_of(&self) -> usize {
        self.size_of().max(1)
    }
    
    /// Check if this is a signed integer type
    pub fn is_signed(&self) -> bool {
        matches!(self, Self::I8 | Self::I16 | Self::I32 | Self::I64 | Self::Isize(_))
    }
    
    /// Check if this is an integer type
    pub fn is_integer(&self) -> bool {
        matches!(self, 
            Self::I8 | Self::I16 | Self::I32 | Self::I64 | Self::Isize(_) |
            Self::U8 | Self::U16 | Self::U32 | Self::U64 | Self::Usize(_)
        )
    }
    
    /// Check if this is a floating-point type
    pub fn is_float(&self) -> bool {
        matches!(self, Self::F32 | Self::F64)
    }
}

/// Completed nominal layouts are immutable. Every occurrence in a
/// signature, expression or place refers to the same field slice. Forward
/// declarations still start empty and are refreshed one projection at a time.
pub type StructFields = std::sync::Arc<[(String, ResolvedType)]>;

/// Resolved type (after type checking)
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ResolvedType {
    Primitive(PrimitiveType),
    Pointer(Box<ResolvedType>),
    /// Qualifies pointee storage, not the value produced by a read.
    Volatile(Box<ResolvedType>),
    /// Opt-in affine value; identical runtime layout, distinct source identity.
    Owned(Box<ResolvedType>),
    Reference { mutable: bool, inner: Box<ResolvedType> },
    Array { elem: Box<ResolvedType>, size: usize },
    Slice(Box<ResolvedType>),
    Tuple(Vec<ResolvedType>),
    Struct { name: String, fields: StructFields },
    Enum { name: String },
    Function { params: Vec<ResolvedType>, ret: Box<ResolvedType> },
    /// Generic type instantiation (e.g. Option<i32>)
    Generic(String, Vec<ResolvedType>),
    /// Generic type instantiation with const args (e.g. Matrix<f32, 3, 3>)
    GenericWithConsts {
        name: String,
        type_args: Vec<ResolvedType>,
        const_args: Vec<ConstValue>,
    },
    /// Generic Type Parameter (e.g. T in struct Foo<T>)
    GenericParam(String),
    /// Const Generic Parameter (e.g. N in struct Array<T, const N: usize>)
    ConstParam { name: String, ty: Box<ResolvedType> },
    /// String type (pointer to char array)
    String,
    /// SIMD vector type (element type, lane count)
    /// e.g., Vector(F32, 4) = f32x4
    Vector(Box<ResolvedType>, usize),
    Unknown,
}

/// Compile-time constant value for const generics
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum ConstValue {
    /// Integer constant
    Int(i64),
    /// Boolean constant
    Bool(bool),
    /// Reference to a const parameter
    Param(String),
    /// Binary operation on const values
    BinOp {
        op: ConstBinOp,
        lhs: Box<ConstValue>,
        rhs: Box<ConstValue>,
    },
}

/// Binary operations on const values
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ConstBinOp {
    Add,
    Sub,
    Mul,
    Div,
    Mod,
}

impl ConstValue {
    /// Try to evaluate to a concrete integer value
    pub fn try_eval(&self) -> Option<i64> {
        match self {
            ConstValue::Int(n) => Some(*n),
            ConstValue::Bool(b) => Some(if *b { 1 } else { 0 }),
            ConstValue::Param(_) => None, // Can't evaluate without context
            ConstValue::BinOp { op, lhs, rhs } => {
                let l = lhs.try_eval()?;
                let r = rhs.try_eval()?;
                match op {
                    ConstBinOp::Add => l.checked_add(r),
                    ConstBinOp::Sub => l.checked_sub(r),
                    ConstBinOp::Mul => l.checked_mul(r),
                    ConstBinOp::Div => l.checked_div(r),
                    ConstBinOp::Mod => l.checked_rem(r),
                }
            }
        }
    }
}

impl ResolvedType {
    /// The concrete built-in type vocabulary shared by checking and lowering.
    pub fn core_builtin(name: &str, width: PointerWidth) -> Option<Self> {
        use PrimitiveType as P;
        let scalar = match name {
            "i8" => P::I8, "i16" => P::I16, "i32" => P::I32, "i64" => P::I64,
            "u8" => P::U8, "u16" => P::U16, "u32" => P::U32, "u64" => P::U64,
            "isize" => P::Isize(width), "usize" => P::Usize(width),
            "f32" => P::F32, "f64" => P::F64, "void" => P::Unit,
            "bool" => P::Bool, "char" => P::Char,
            _ => {
                let (element, lanes) = match name {
                    "f32x4" => (P::F32,4), "f32x8" => (P::F32,8),
                    "f64x2" => (P::F64,2), "f64x4" => (P::F64,4),
                    "i32x4" => (P::I32,4), "i32x8" => (P::I32,8),
                    "i64x2" => (P::I64,2), "i64x4" => (P::I64,4),
                    _ => return None,
                };
                return Some(Self::Vector(Box::new(Self::Primitive(element)),lanes));
            }
        };
        Some(Self::Primitive(scalar))
    }

    pub fn unqualified(&self) -> &Self {
        match self { Self::Volatile(inner) => inner.unqualified(), other => other }
    }

    pub fn unit() -> Self {
        Self::Primitive(PrimitiveType::Unit)
    }
    
    pub fn never() -> Self {
        Self::Primitive(PrimitiveType::Never)
    }
    
    pub fn i32() -> Self {
        Self::Primitive(PrimitiveType::I32)
    }
    
    pub fn bool() -> Self {
        Self::Primitive(PrimitiveType::Bool)
    }
    
    // Constants for common types
    pub const UNIT: Self = Self::Primitive(PrimitiveType::Unit);
    pub const NEVER: Self = Self::Primitive(PrimitiveType::Never);
    pub const BOOL: Self = Self::Primitive(PrimitiveType::Bool);
    pub const I8: Self = Self::Primitive(PrimitiveType::I8);
    pub const I16: Self = Self::Primitive(PrimitiveType::I16);
    pub const I32: Self = Self::Primitive(PrimitiveType::I32);
    pub const I64: Self = Self::Primitive(PrimitiveType::I64);
    pub const U8: Self = Self::Primitive(PrimitiveType::U8);
    pub const U16: Self = Self::Primitive(PrimitiveType::U16);
    pub const U32: Self = Self::Primitive(PrimitiveType::U32);
    pub const U64: Self = Self::Primitive(PrimitiveType::U64);
    pub const F32: Self = Self::Primitive(PrimitiveType::F32);
    pub const F64: Self = Self::Primitive(PrimitiveType::F64);
    
    /// Create a pointer type
    pub fn ptr(inner: Box<ResolvedType>) -> Self {
        Self::Pointer(inner)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_constant_arithmetic_never_panics_or_wraps() {
        for (op, left, right) in [
            (ConstBinOp::Div, 1, 0), (ConstBinOp::Mod, 1, 0),
            (ConstBinOp::Add, i64::MAX, 1), (ConstBinOp::Sub, i64::MIN, 1),
            (ConstBinOp::Mul, i64::MAX, 2), (ConstBinOp::Div, i64::MIN, -1),
            (ConstBinOp::Mod, i64::MIN, -1),
        ] {
            let value = ConstValue::BinOp { op, lhs: Box::new(ConstValue::Int(left)), rhs: Box::new(ConstValue::Int(right)) };
            assert_eq!(value.try_eval(), None);
        }
    }
}
