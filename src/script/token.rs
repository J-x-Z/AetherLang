#[derive(Debug, Clone, PartialEq)]
pub enum TokenKind {
    // Structure
    Indent,
    Dedent,
    Newline,
    Eof,

    // Keywords
    Def,
    Async,
    Await,
    Lambda,
    Return,
    If,
    Else,
    Elif,
    While,
    For,
    In,
    Class,
    Import,
    From,
    As,
    Pass,
    Break,
    Continue,
    And, Or, Not, True, False,
    
    // Metaprogramming

    // Literals
    Identifier(String),
    Integer(u64),
    Float(f64),
    String(String),

    // Operators
    Plus,       // +
    Minus,      // -
    Star,       // *
    Percent, BitAnd, BitOr, BitXor, BitNot, Shl, Shr,
    Compound(crate::frontend::ast::CompoundOp),
    Slash,      // /
    Eq,         // =
    EqEq,       // ==
    NotEq,      // !=
    Lt,         // <
    Gt,         // >
    LtEq,       // <=
    GtEq,       // >=
    Arrow,      // ->
    Colon,      // :
    Comma,      // ,
    Dot,        // .
    LParen,     // (
    RParen,     // )
    LBracket,   // [
    RBracket,   // ]
    LBrace,     // {
    RBrace,     // }
    
    // Comments are usually skipped, but explicit comment token might be useful for some tools?
    // For now, skip comments.
    
    Unknown(char),
    Invalid(String),
}

#[derive(Debug, Clone)]
pub struct Token {
    pub kind: TokenKind,
    pub span: Span,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Span {
    /// Half-open Unicode scalar offsets into the Script lexer input.
    pub start: usize,
    pub end: usize,
    pub line: usize,
    pub column: usize,
}

impl Span {
    pub fn new(start: usize, end: usize, line: usize, column: usize) -> Self {
        Self { start, end, line, column }
    }

    /// Core diagnostics and editor source indexes use UTF-8 byte offsets.
    /// The parser can append a virtual closing newline at EOF.
    pub(crate) fn byte_range(self, source: &str) -> (usize, usize) {
        let start = source.char_indices().nth(self.start).map_or(source.len(), |(i, _)| i);
        let end = source[start..].char_indices().nth(self.end.saturating_sub(self.start))
            .map_or(source.len(), |(i, _)| start + i);
        (start, end)
    }
}
