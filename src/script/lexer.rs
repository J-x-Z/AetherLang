use crate::frontend::ast::CompoundOp;
use super::token::{Token, TokenKind, Span};

pub struct Lexer {
    input: Vec<char>,
    pos: usize,
    line: usize,
    col: usize,
    indent_stack: Vec<usize>,
    grouping: Vec<(char, Span)>,
    pending_dedents: usize, // Number of DEDENT tokens waiting to be emitted
    at_line_start: bool,    // True if we are at the start of a line (before any non-whitespace)
}

impl Lexer {
    pub fn new(input: &str) -> Self {
        Self {
            input: input.chars().collect(),
            pos: 0,
            line: 1,
            col: 1,
            indent_stack: vec![0],
            grouping: Vec::new(),
            pending_dedents: 0,
            at_line_start: true,
        }
    }

    fn peek(&self) -> Option<char> {
        self.input.get(self.pos).copied()
    }

    fn advance(&mut self) -> Option<char> {
        if self.pos < self.input.len() {
            let c = self.input[self.pos];
            self.pos += 1;
            if c == '\n' {
                self.line += 1;
                self.col = 1;
                self.at_line_start = true;
            } else {
                self.col += 1;
            }
            Some(c)
        } else {
            None
        }
    }

    fn skip_whitespace_and_comments(&mut self) {
        while let Some(c) = self.peek() {
            match c {
                ' ' | '\t' | '\r' => {
                    self.advance();
                }
                '#' => {
                    // Comment until end of line
                    while let Some(next) = self.peek() {
                        if next == '\n' {
                            break;
                        }
                        self.advance();
                    }
                }
                _ => break,
            }
        }
    }

    fn update_or_operator(&mut self, op: CompoundOp, plain: TokenKind) -> Token {
        if self.peek() == Some('=') {
            self.advance();
            self.make_token(TokenKind::Compound(op))
        } else {
            self.make_token(plain)
        }
    }

    fn delimiter(&mut self, ch: char) -> Token {
        let span = Span::new(self.pos, self.pos + 1, self.line, self.col);
        self.advance();
        let kind = match ch {
            '(' | '[' if self.grouping.len() >= 256 =>
                TokenKind::Invalid("Script grouping depth exceeds 256 levels".into()),
            '(' | '[' => {
                self.grouping.push((ch, span));
                if ch == '(' { TokenKind::LParen } else { TokenKind::LBracket }
            }
            _ => match (self.grouping.pop(), ch) {
                (Some(('(', _)), ')') => TokenKind::RParen,
                (Some(('[', _)), ']') => TokenKind::RBracket,
                _ => TokenKind::Invalid("unmatched Script closing delimiter".into()),
            }
        };
        Token { kind, span }
    }

    pub fn next_token(&mut self) -> Token {
        if self.pending_dedents > 0 {
            self.pending_dedents -= 1;
            return self.make_token(TokenKind::Dedent);
        }
        // Indentation belongs to the first non-comment token of a logical
        // line. Blank lines (including CRLF) and continuations have no level.
        loop {
            let start = self.pos;
            let indent = self.at_line_start && self.grouping.is_empty();
            self.skip_whitespace_and_comments();
            if self.peek().is_none() {
                if let Some((_, span)) = self.grouping.first().copied() {
                    self.grouping.clear();
                    return Token { kind: TokenKind::Invalid("unclosed Script grouping".into()), span };
                }
                if self.indent_stack.len() > 1 {
                    self.indent_stack.pop();
                    return self.make_token(TokenKind::Dedent);
                }
                return self.make_token(TokenKind::Eof);
            }
            if self.peek() == Some('\n') {
                let span = Span::new(self.pos, self.pos + 1, self.line, self.col);
                self.advance();
                if indent || !self.grouping.is_empty() { continue; }
                return Token { kind: TokenKind::Newline, span };
            }
            self.at_line_start = false;
            if indent {
                let prefix = &self.input[start..self.pos];
                if let Some(offset) = prefix.iter().position(|&c| c == '\t') {
                    let span = Span::new(start + offset, start + offset + 1, self.line, offset + 1);
                    return Token { span, kind: TokenKind::Invalid("Script indentation must use spaces, not tabs".into()) };
                }
                let width = prefix.iter().take_while(|&&c| c == ' ').count();
                let level = *self.indent_stack.last().unwrap();
                if width > level {
                    if self.indent_stack.len() > 256 {
                        return self.make_token(TokenKind::Invalid("Script indentation depth exceeds 256 levels".into()));
                    }
                    self.indent_stack.push(width);
                    return self.make_token(TokenKind::Indent);
                }
                if width < level {
                    while width < *self.indent_stack.last().unwrap() {
                        self.indent_stack.pop();
                        self.pending_dedents += 1;
                    }
                    if width != *self.indent_stack.last().unwrap() {
                        let span = self.line_token().span;
                        return Token { span, kind: TokenKind::Invalid("indentation does not match an enclosing block".into()) };
                    }
                    self.pending_dedents -= 1;
                    return self.make_token(TokenKind::Dedent);
                }
            }
            break;
        }
        self.line_token()
    }

    fn line_token(&mut self) -> Token {
        // Structural tokens above are zero-width insertions. Punctuation
        // and operators below must retain the characters they consumed.
        let (start, column) = (self.pos, self.col);
        let mut token = match self.peek() {
            Some(c) if c.is_alphabetic() || c == '_' || c == '@' => self.identifier_or_keyword(),
            Some(c) if c.is_ascii_digit() => self.number(),
            Some(quote @ ('"' | '\'')) => self.string(quote),
            Some('+') => { self.advance(); self.update_or_operator(CompoundOp::Add, TokenKind::Plus) }
            Some('-') => {
                self.advance();
                if self.peek() == Some('>') {
                    self.advance();
                    self.make_token(TokenKind::Arrow)
                } else {
                    self.update_or_operator(CompoundOp::Sub, TokenKind::Minus)
                }
            }
            Some('%') => { self.advance(); self.update_or_operator(CompoundOp::Mod, TokenKind::Percent) }
            Some('&') => { self.advance(); self.update_or_operator(CompoundOp::BitAnd, TokenKind::BitAnd) }
            Some('|') => { self.advance(); self.update_or_operator(CompoundOp::BitOr, TokenKind::BitOr) }
            Some('^') => { self.advance(); self.update_or_operator(CompoundOp::BitXor, TokenKind::BitXor) }
            Some('~') => { self.advance(); self.make_token(TokenKind::BitNot) }
            Some('<') | Some('>') | Some('!') => {
                let first = self.advance().unwrap();
                if first != '!' && self.peek() == Some(first) {
                    self.advance();
                    if first == '<' {
                        self.update_or_operator(CompoundOp::Shl, TokenKind::Shl)
                    } else {
                        self.update_or_operator(CompoundOp::Shr, TokenKind::Shr)
                    }
                } else {
                    let equal = if self.peek() == Some('=') { self.advance(); true } else { false };
                    self.make_token(match (first, equal) {
                        ('<', false) => TokenKind::Lt, ('<', true) => TokenKind::LtEq,
                        ('>', false) => TokenKind::Gt, ('>', true) => TokenKind::GtEq,
                        ('!', true) => TokenKind::NotEq, _ => TokenKind::Unknown(first),
                    })
                }
            }
            Some('*') => { self.advance(); self.update_or_operator(CompoundOp::Mul, TokenKind::Star) }
            Some('/') => { self.advance(); self.update_or_operator(CompoundOp::Div, TokenKind::Slash) }
            Some(':') => { self.advance(); self.make_token(TokenKind::Colon) }
            Some(',') => { self.advance(); self.make_token(TokenKind::Comma) }
            Some('.') => { self.advance(); self.make_token(TokenKind::Dot) }
            Some(c @ ('(' | ')' | '[' | ']')) => self.delimiter(c),
            Some('{') => { self.advance(); self.make_token(TokenKind::LBrace) }
            Some('}') => { self.advance(); self.make_token(TokenKind::RBrace) }
            Some('=') => {
                self.advance();
                if self.peek() == Some('=') {
                     self.advance();
                     self.make_token(TokenKind::EqEq)
                } else {
                    self.make_token(TokenKind::Eq)
                }
            }
            None => unreachable!("end of input checked before token dispatch"),
            Some(c) => {
                self.advance();
                self.make_token(TokenKind::Unknown(c))
            }
        };
        if token.span.start == token.span.end {
            token.span = Span::new(start, self.pos, self.line, column);
        }
        token
    }

    fn identifier_or_keyword(&mut self) -> Token {
        let start = self.pos;
        let mut text = String::new();
        
        while let Some(c) = self.peek() {
            if c.is_alphanumeric() || c == '_' || c == '@' {
                text.push(c);
                self.advance();
            } else {
                break;
            }
        }

        let kind = match text.as_str() {
            "def" => TokenKind::Def,
            "async" => TokenKind::Async,
            "await" => TokenKind::Await,
            "lambda" => TokenKind::Lambda,
            "return" => TokenKind::Return,
            "if" => TokenKind::If,
            "else" => TokenKind::Else,
            "elif" => TokenKind::Elif,
            "while" => TokenKind::While,
            "for" => TokenKind::For,
            "in" => TokenKind::In,
            "class" => TokenKind::Class,
            "import" => TokenKind::Import,
            "from" => TokenKind::From,
            "as" => TokenKind::As,
            "pass" => TokenKind::Pass,
            "break" => TokenKind::Break,
            "continue" => TokenKind::Continue,
            "and" => TokenKind::And, "or" => TokenKind::Or, "not" => TokenKind::Not,
            "True" | "true" => TokenKind::True, "False" | "false" => TokenKind::False,
            "@comptime" => TokenKind::Invalid("Script @comptime execution is not supported".into()),
            _ => TokenKind::Identifier(text),
        };

        let span = Span::new(start, self.pos, self.line, self.col - (self.pos - start));
        Token { kind, span }
    }

    fn number(&mut self) -> Token {
        use crate::frontend::number::{scan, Number};
        let start = self.pos;
        let col = self.col;
        let (size, number) = scan(&self.input[start..], false);
        self.pos += size;
        self.col += size;
        let kind = match number {
            Ok(Number::Integer(n)) => TokenKind::Integer(n),
            Ok(Number::Float(x)) => TokenKind::Float(x),
            Err(message) => TokenKind::Invalid(message.into()),
        };
        let span = Span::new(start, self.pos, self.line, col);
        Token { kind, span }
    }
    fn string(&mut self, quote: char) -> Token {
        let start = self.pos;
        let line = self.line;
        let column = self.col;
        self.advance();
        let mut text = String::new();
        let mut terminated = false;
        while let Some(c) = self.peek() {
            if c == quote { self.advance(); terminated = true; break; }
            if matches!(c, '\n' | '\r') { break; }
            let escape_start = self.pos;
            let escape_column = self.col;
            self.advance();
            if c == '\\' {
                let mut end = self.pos;
                let decoded = crate::frontend::escape::decode_escape(&self.input, &mut end);
                while self.pos < end { self.advance(); }
                match decoded {
                    Ok(c) => text.push(c),
                    Err(message) => {
                        let span = Span::new(escape_start, self.pos, self.line, escape_column);
                        while let Some(c) = self.peek() {
                            if matches!(c, '\n' | '\r') { break; }
                            self.advance();
                            if c == quote { break; }
                            if c == '\\' && !matches!(self.peek(), None | Some('\n' | '\r')) { self.advance(); }
                        }
                        return Token { kind: TokenKind::Invalid(message.into()), span };
                    }
                }
            } else { text.push(c); }
        }
        let kind = if terminated { TokenKind::String(text) }
            else { TokenKind::Invalid("unterminated string literal".into()) };
        Token { kind, span: Span::new(start, self.pos, line, column) }
    }

    fn make_token(&self, kind: TokenKind) -> Token {
        Token { kind, span: Span::new(self.pos, self.pos, self.line, self.col) } 
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn literal_escapes_match_core_and_keep_error_location() {
        let mut lexer = Lexer::new(r#""\x1b\u{4e2d}\0A""#);
        assert!(matches!(lexer.next_token().kind, TokenKind::String(ref s) if s == "\u{1b}中\0A"));
        let source = r#""中\q" next"#;
        let mut lexer = Lexer::new(source);
        let bad = lexer.next_token();
        assert!(matches!(bad.kind, TokenKind::Invalid(_)));
        assert_eq!(source.chars().skip(bad.span.start).take(bad.span.end - bad.span.start).collect::<String>(), "\\q");
        assert!(matches!(lexer.next_token().kind, TokenKind::Identifier(ref s) if s == "next"));
        for text in [r#""\x80""#, r#""\u{}""#, r#""\u{110000}""#, "\"\\"] {
            assert!(matches!(Lexer::new(text).next_token().kind, TokenKind::Invalid(_)), "{text}");
        }
    }

    #[test]
    fn test_indentation() {
        let input = "
def main():
    print(\"Hello\")
    if x:
        pass
    return 0
";
        let mut lexer = Lexer::new(input);
        
        // Helper to debug
        let mut tokens = Vec::new();
        loop {
            let t = lexer.next_token();
            println!("Token: {:?}", t.kind);
            tokens.push(t.kind.clone());
            if matches!(tokens.last().unwrap(), TokenKind::Eof) { break; }
        }
        
        let mut iter = tokens.into_iter();
        
        macro_rules! check {
            ($p:pat) => {
                let t = iter.next().unwrap();
                assert!(matches!(t, $p), "Expected {}, got {:?}", stringify!($p), t);
            }
        }
        
        // Skip initial newlines? No, my logic consumes them strictly if empty lines.
        // My test string starts with empty line `\n`.
        // Logic: Empty line -> consumed -> loop -> Def.
        // So first token IS Def.
        
        check!(TokenKind::Def);
        check!(TokenKind::Identifier(_)); // main
        check!(TokenKind::LParen);
        check!(TokenKind::RParen);
        check!(TokenKind::Colon);
        check!(TokenKind::Newline);
        
        check!(TokenKind::Indent);
        check!(TokenKind::Identifier(_)); // print
        check!(TokenKind::LParen);
        check!(TokenKind::String(_));
        check!(TokenKind::RParen);
        check!(TokenKind::Newline);
        
        check!(TokenKind::If);
        check!(TokenKind::Identifier(_));
        check!(TokenKind::Colon);
        check!(TokenKind::Newline);
        
        check!(TokenKind::Indent);
        check!(TokenKind::Pass);
        check!(TokenKind::Newline);
        
        check!(TokenKind::Dedent);
        check!(TokenKind::Return);
        check!(TokenKind::Integer(0));
        check!(TokenKind::Newline);
        
        check!(TokenKind::Dedent);
        check!(TokenKind::Eof);
    }
}

