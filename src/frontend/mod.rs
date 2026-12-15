//! Frontend module - Lexer, Parser, Semantic Analysis

pub mod token;
pub(crate) mod escape;
pub(crate) mod number;
pub mod lexer;
pub mod ast;
pub mod parser;
pub mod semantic;
pub(crate) mod try_shape;

pub mod resolve;

pub mod session;

pub mod symbols;

pub mod specialize;
