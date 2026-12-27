//! Parser for AetherLang
//!
//! Recursive descent parser with Pratt parsing for expressions.
#![allow(dead_code)]

use crate::frontend::token::{Token, TokenKind};
use crate::frontend::ast::*;
use crate::frontend::lexer::Lexer;
use crate::utils::{Span, Error, Result};

#[path = "parser_limits.rs"]
mod limits;

/// The parser
pub struct Parser {
    tokens: Vec<Token>,
    pos: usize,
    allow_struct_literal: bool,
    limits: limits::ParseLimits,
    contract: Option<(ContractKind, Vec<Ident>)>,
}

impl Parser {
    /// Create a new parser from a lexer
    pub fn new(mut lexer: Lexer) -> Self {
        Self {
            tokens: lexer.tokenize(),
            pos: 0,
            allow_struct_literal: true,
            limits: limits::ParseLimits::default(), contract: None,
        }
    }

    /// Create a parser from pre-tokenized input
    pub fn from_tokens(tokens: Vec<Token>) -> Self {
        Self { tokens, pos: 0, allow_struct_literal: true, limits: limits::ParseLimits::default(), contract: None }
    }

    /// Parse generic parameters: <T, U> or <T, const N: usize>
    fn parse_generic_params(&mut self, allow_bounds: bool) -> Result<Vec<GenericParam>> {
        self.expect(TokenKind::Lt)?;
        let mut params = Vec::new();
        loop {
            // Check for const generic: `const N: Type`
            if self.check(&TokenKind::Const) {
                self.advance(); // consume 'const'
                let name = self.parse_ident()?;
                self.expect(TokenKind::Colon)?;
                let ty = self.parse_type()?;
                params.push(GenericParam::Const {
                    name,
                    ty: Box::new(ty),
                });
            } else {
                // Regular type parameter
                let name = self.parse_ident()?;
                if self.consume(&TokenKind::Colon) {
                    if !allow_bounds {
                        return Err(Error::semantic_expected("E2104", "interface bounds on a free function", name.span));
                    }
                    let mut bounds = Vec::new();
                    loop {
                        let ty = self.parse_type()?;
                        let Type::Named(name, span) = ty else {
                            return Err(Error::semantic_expected("E2104", "a named interface bound", ty.span()));
                        };
                        bounds.push(Ident { name, span });
                        if !self.consume(&TokenKind::Plus) { break; }
                    }
                    params.push(GenericParam::Bound { name, bounds });
                } else {
                    params.push(GenericParam::Type(name));
                }
            }

            if self.at_type_close() {
                break;
            }
            self.expect(TokenKind::Comma)?;
        }
        self.expect(TokenKind::Gt)?;
        Ok(params)
    }

    /// Parse legacy type-only generic parameters (for backward compatibility)
    fn parse_type_params_legacy(&mut self) -> Result<Vec<Ident>> {
        self.expect(TokenKind::Lt)?;
        let mut params = Vec::new();
        loop {
            params.push(self.parse_ident()?);
            if self.at_type_close() {
                break;
            }
            self.expect(TokenKind::Comma)?;
        }
        self.expect(TokenKind::Gt)?;
        Ok(params)
    }

    /// Parse a generic argument: either a type or a const expression
    /// Examples: `i32`, `String`, `3`, `N`, `{N + 1}`
    fn parse_generic_arg(&mut self) -> Result<GenericArg> {
        // Check for const expression in braces: {N + 1}
        if self.check(&TokenKind::LBrace) {
            self.advance();
            let expr = self.parse_expr()?;
            self.expect(TokenKind::RBrace)?;
            return Ok(GenericArg::Const(expr));
        }

        // Check for integer literal: 3, 42
        if let TokenKind::IntLit(n) = self.current_kind().clone() {
            let span = self.current().span;
            self.advance();
            return Ok(GenericArg::Const(Expr::Literal(Literal::Int(n, span))));
        }

        // Bare identifiers are types. Const arguments use literals or braces;
        // capitalization never changes the meaning of a user-defined type.
        // Default: parse as type
        let ty = self.parse_type()?;
        Ok(GenericArg::Type(ty))
    }

    // ==================== Helper Methods ====================

    fn current(&self) -> &Token {
        self.tokens.get(self.pos).unwrap_or_else(|| {
            self.tokens.last().expect("tokens should not be empty")
        })
    }

    fn current_kind(&self) -> &TokenKind {
        &self.current().kind
    }

    fn peek(&self) -> Option<&Token> {
        self.tokens.get(self.pos + 1)
    }

    fn advance(&mut self) -> Token {
        let token = self.current().clone();
        if self.pos < self.tokens.len() - 1 {
            self.pos += 1;
        }
        token
    }

    fn check(&self, kind: &TokenKind) -> bool {
        std::mem::discriminant(self.current_kind()) == std::mem::discriminant(kind)
    }

    fn is_at_end(&self) -> bool {
        matches!(self.current_kind(), TokenKind::Eof)
    }

    fn expect(&mut self, expected: TokenKind) -> Result<Token> {
        // In a type context one closing angle may be the first byte of >=,
        // >> or >>=. Keep the remaining operator and its exact source span.
        if matches!(expected, TokenKind::Gt) && !self.check(&TokenKind::Gt) {
            let rest = match self.current_kind() {
                TokenKind::Ge => Some(TokenKind::Eq),
                TokenKind::Shr => Some(TokenKind::Gt),
                TokenKind::ShrEq => Some(TokenKind::Ge),
                _ => None,
            };
            if let Some(rest) = rest {
                let mut token = self.current().clone();
                token.kind = TokenKind::Gt;
                token.span.end = token.span.start + 1;
                self.tokens[self.pos].kind = rest;
                self.tokens[self.pos].span.start += 1;
                return Ok(token);
            }
        }
        if self.check(&expected) {
            Ok(self.advance())
        } else {
            Err(Error::UnexpectedToken {
                expected: format!("{:?}", expected),
                got: format!("{:?}", self.current_kind()),
                span: self.current().span,
            })
        }
    }

    fn consume(&mut self, kind: &TokenKind) -> bool {
        if self.check(kind) {
            self.advance();
            true
        } else {
            false
        }
    }

    fn at_type_close(&self) -> bool {
        matches!(self.current_kind(), TokenKind::Gt | TokenKind::Ge | TokenKind::Shr | TokenKind::ShrEq)
    }

    fn parse_control_expr(&mut self) -> Result<Expr> {
        let previous = self.allow_struct_literal;
        self.allow_struct_literal = false;
        let result = self.parse_expr();
        self.allow_struct_literal = previous;
        result
    }

    // ==================== Parsing Methods ====================

    /// Parse a complete program
    pub fn parse_program(&mut self) -> Result<Program> {
        if let Some(token) = self.tokens.iter().find(|token| matches!(token.kind, TokenKind::Invalid(_))) {
            if let TokenKind::Invalid(message) = &token.kind {
                return Err(Error::UnexpectedToken { expected: "valid token".into(), got: message.clone(), span: token.span });
            }
        }
        let mut inner_attrs: Vec<Annotation> = Vec::new();
        while self.check(&TokenKind::Hash) {
            if let Some(next) = self.peek() {
                if next.kind == TokenKind::Not {
                    let a = self.parse_inner_attribute()?;
                    if !matches!(a.name.name.as_str(), "no_std" | "no_main") {
                        return Err(Error::Expected("no_std or no_main inner attribute".into(), a.name.span));
                    }
                    if inner_attrs.iter().any(|prev| prev.name.name == a.name.name) {
                        return Err(Error::Semantic { code: "E1000", message: format!("duplicate {} attribute", a.name.name), span: a.name.span });
                    }
                    inner_attrs.push(a);
                    continue;
                }
            }
            break;
        }
        
        let mut items = Vec::new();
        while !self.is_at_end() {
            items.push(self.parse_item()?);
        }

        Ok(Program { items, inner_attrs, module_owners: Default::default(), foreign_uses: Default::default(), reserved_symbols:self.tokens.iter().filter_map(|t|match &t.kind {TokenKind::Ident(n) if n.starts_with("__aeth_")=>Some(n.clone()),_=>None}).collect() })
    }
    
    /// Parse inner attribute: #![name]
    fn parse_inner_attribute(&mut self) -> Result<Annotation> {
        let start_span = self.current().span;
        self.expect(TokenKind::Hash)?;
        self.expect(TokenKind::Not)?;
        self.expect(TokenKind::LBracket)?;
        
        let name = self.parse_ident()?;
        
        // Inner attributes like #![no_std] don't need args
        self.expect(TokenKind::RBracket)?;
        
        Ok(Annotation {
            name,
            args: Vec::new(),
            span: start_span.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    /// Parse a top-level item
    fn parse_item(&mut self) -> Result<Item> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_item_inner();
        self.limits.leave();
        result
    }

    fn parse_item_inner(&mut self) -> Result<Item> {
        // Both annotation spellings may be mixed without changing their meaning.
        let mut attributes = Vec::new();
        while self.check(&TokenKind::Hash) || self.check(&TokenKind::At) {
            attributes.push(self.parse_annotation()?);
        }
        // Async remains an ordinary function until the state-machine lowering.
        let pub_async = self.check(&TokenKind::Pub) && self.peek().is_some_and(|t| matches!(&t.kind,TokenKind::Ident(n) if n=="async"));
        if matches!(self.current_kind(),TokenKind::Ident(n) if n=="async") || pub_async {
            if pub_async {self.advance();}
            let start=self.advance().span;
            // Validate annotation syntax against the function, not its async
            // modifier. A task constructor cannot carry native entry attributes.
            self.check_attributes(&attributes)?;
            if let Some(attr) = attributes.first() {
                return Err(Error::Semantic {
                    code: "E2406",
                    span: attr.name.span,
                    message: "async functions cannot carry declaration attributes".into(),
                });
            }
            let mut function=self.parse_function()?;
            function.is_pub=pub_async;
            attributes.push(Annotation{name:Ident{name:"async".into(),span:start},args:vec![],span:start});
            function.annotations=attributes;
            return Ok(Item::Function(function));
        }
        let repr = self.check_attributes(&attributes)?;
        // Handle pub modifier - peek ahead to see what comes next
        match self.current_kind() {
            TokenKind::Pub => {
                // pub can precede fn, struct, enum, impl, interface, etc.
                if let Some(next) = self.peek() {
                    match &next.kind {
                        TokenKind::Const => {
                            self.advance();
                            Ok(Item::Const(self.parse_const()?))
                        },
                        TokenKind::Fn => {
                            let mut function = self.parse_function()?;
                            function.annotations = attributes;
                            Ok(Item::Function(function))
                        },
                        TokenKind::Struct => Ok(Item::Struct(self.parse_struct_with_attrs(attributes, repr)?)),
                        TokenKind::Enum => {
                            self.advance(); // consume 'pub'
                            Ok(Item::Enum(self.parse_enum()?))
                        },
                        TokenKind::Impl => {
                            self.advance(); // consume 'pub'
                            Ok(Item::Impl(self.parse_impl()?))
                        },
                        TokenKind::Interface => {
                            self.advance(); // consume 'pub'
                            let mut definition = self.parse_interface()?;
                            definition.is_pub = true;
                            Ok(Item::Interface(definition))
                        },
                        TokenKind::Trait => {
                            self.advance(); // consume 'pub'
                            let mut definition = self.parse_trait_def()?;
                            definition.is_pub = true;
                            Ok(Item::Trait(definition))
                        },
                        TokenKind::Type => {
                            self.advance(); // consume 'pub'
                            let mut alias = self.parse_type_alias()?;
                            alias.is_pub = true;
                            Ok(Item::TypeAlias(alias))
                        },
                        TokenKind::Use => {
                            self.advance();
                            let mut item = self.parse_use()?;
                            item.is_pub = true;
                            Ok(Item::Use(item))
                        },
                        TokenKind::Static => Ok(Item::Static(self.parse_static_item(attributes)?)),
                        TokenKind::Union => Ok(Item::Union(self.parse_union_def(repr)?)),
                        _ => Err(Error::UnexpectedToken {
                            expected: "fn, struct, enum, impl, interface or type after pub".to_string(),
                            got: format!("{:?}", next.kind),
                            span: next.span,
                        }),
                    }
                } else {
                    Err(Error::UnexpectedToken {
                        expected: "item after pub".to_string(),
                        got: "EOF".to_string(),
                        span: self.current().span,
                    })
                }
            }
            TokenKind::Fn => {
                let mut func = self.parse_function()?;
                func.annotations = attributes;
                Ok(Item::Function(func))
            }
            TokenKind::Struct => Ok(Item::Struct(self.parse_struct_with_attrs(attributes, repr)?)),
            TokenKind::Enum => Ok(Item::Enum(self.parse_enum()?)),
            TokenKind::Impl => Ok(Item::Impl(self.parse_impl()?)),
            TokenKind::Interface => Ok(Item::Interface(self.parse_interface()?)),
            TokenKind::Const => Ok(Item::Const(self.parse_const()?)),
            // Phase 8: System features
            TokenKind::Extern => Ok(Item::Extern(self.parse_extern_block()?)),
            TokenKind::Static => Ok(Item::Static(self.parse_static_item(attributes)?)),
            TokenKind::Union => Ok(Item::Union(self.parse_union_def(repr)?)),
            // P1 Phase B: Trait and Type alias
            TokenKind::Trait => Ok(Item::Trait(self.parse_trait_def()?)),
            TokenKind::Type => Ok(Item::TypeAlias(self.parse_type_alias()?)),
            // Use/import statement
            TokenKind::Use => Ok(Item::Use(self.parse_use()?)),
            // Module declaration
            TokenKind::Mod => Ok(Item::Module(self.parse_mod()?)),
            _ => Err(Error::UnexpectedToken {
                expected: "item (fn, struct, enum, impl, interface, const, extern, static, union, trait, type, use)".to_string(),
                got: format!("{:?}", self.current_kind()),
                span: self.current().span,
            }),
        }
    }
    
    fn parse_annotation_name(&mut self) -> Result<Ident> {
        if self.current_kind().is_keyword() {
            let name = format!("{:?}", self.current_kind()).to_ascii_lowercase();
            let span = self.current().span;
            self.advance();
            Ok(Ident { name, span })
        } else { self.parse_ident() }
    }

    // Reject ambiguous ABI declarations before an item can discard annotations.
    fn record_repr(kind: Option<&TokenKind>, attributes: &[Annotation]) -> Result<Option<Repr>> {
        let mut representations = attributes.iter().filter(|a| a.name.name == "repr");
        let Some(first) = representations.next() else { return Ok(None) };
        // Point at the offending identifier, independent of bracket spelling.
        let invalid = |at: &Ident, message: &str| Error::Semantic {
            code: "E1000", span: at.span, message: message.into(),
        };
        if let Some(other) = representations.next() {
            return Err(invalid(&other.name, "duplicate record representation"));
        }
        if !matches!(kind, Some(TokenKind::Struct | TokenKind::Union)) {
            return Err(invalid(&first.name, "repr requires a struct or union"));
        }
        match first.args.as_slice() {
            [Expr::Ident(name)] if name.name == "C" => Ok(Some(Repr::C)),
            [Expr::Ident(name)] if name.name == "packed" => Ok(Some(Repr::Packed)),
            [Expr::Ident(name)] if name.name == "transparent" && matches!(kind, Some(TokenKind::Struct)) => Ok(Some(Repr::Transparent)),
            [Expr::Ident(name)] if name.name == "transparent" =>
                Err(invalid(&first.name, "repr(transparent) requires a struct with exactly one field")),
            [Expr::Ident(name)] => Err(invalid(name, "unknown record representation")),
            _ => Err(invalid(&first.name, "repr requires one representation")),
        }
    }

    // Validate before dispatch: several AST item kinds do not store attributes.
    // Never allow a discarded attribute to appear to select a layout or ABI.
    fn check_attributes(&self, attrs: &[Annotation]) -> Result<Option<Repr>> {
        let kind = if self.check(&TokenKind::Pub) {
            self.peek().map(|t| &t.kind)
        } else {
            Some(self.current_kind())
        };
        let repr = Self::record_repr(kind, attrs)?;
        for (i, a) in attrs.iter().enumerate() {
            let name = a.name.name.as_str();
            let error = |message| Error::Semantic {
                code: if name == "drop" { "E2405" } else { "E1000" },
                message, span: a.name.span,
            };
            match name {
                "repr" => continue, // record_repr also checks duplicate layouts
                // Repeating a bare export marker has always been idempotent.
                "no_mangle" if matches!(kind, Some(TokenKind::Fn | TokenKind::Static)) => continue,
                "no_mangle" => return Err(error("no_mangle requires a function or static definition".into())),
                "drop" | "simd" | "naked" | "interrupt" | "volatile" => (),
                _ => return Err(error(format!("unknown declaration attribute '{name}'"))),
            }
            if !matches!(kind, Some(TokenKind::Fn)) {
                if name == "drop" {
                    return Err(error("@drop requires a function definition".into()));
                }
                if matches!(kind, Some(TokenKind::Static)) {
                    return Err(Error::Semantic {
                        code: "E2202",
                        message: format!("static definitions only accept #[no_mangle], found function attribute '{name}'"),
                        span: a.name.span,
                    });
                }
                return Err(error(format!("expected a function declaration for attribute '{name}'")));
            }
            if attrs[..i].iter().any(|other| other.name.name == name) {
                return Err(error(format!("duplicate @{name} annotation")));
            }
        }
        Ok(repr)
    }

    /// Parse a function definition
    /// Syntax: fn name(params) -> type [requires ..., ensures ...] effect[...] { body }
    fn parse_function(&mut self) -> Result<Function> {
        let start = self.current().span;
        
        // Check for pub
        let is_pub = self.consume(&TokenKind::Pub);
        
        self.expect(TokenKind::Fn)?;

        let name = self.parse_ident()?;

        let generic_params = if self.check(&TokenKind::Lt) { self.parse_generic_params(true)? } else { Vec::new() };
        let type_params = generic_params.iter().filter_map(|p|match p {GenericParam::Type(name)|GenericParam::Bound{name,..}=>Some(name.clone()),_=>None}).collect();

        self.expect(TokenKind::LParen)?;
        let params = self.parse_params()?;
        self.expect(TokenKind::RParen)?;

        let ret_type = if self.consume(&TokenKind::Arrow) {
            Some(self.parse_type()?)
        } else {
            None
        };
        
        // Parse optional contract block: [requires ..., ensures ...]
        let contracts = if self.check(&TokenKind::LBracket) {
            self.parse_contract_block()?
        } else {
            Vec::new()
        };
        
        // Parse optional effect annotation: pure or effect[...]
        let effects = self.parse_effect_annotation()?;

        let body = self.parse_block()?;

        Ok(Function {
            name,
            generic_params,
            type_params,
            params,
            ret_type,
            body,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            annotations: Vec::new(),
            contracts,
            effects,
            is_pub,
        })
    }
    
    /// Parse contract block: [requires cond1, ensures cond2, ...]
    fn parse_contract_block(&mut self) -> Result<Vec<Contract>> {
        self.expect(TokenKind::LBracket)?;
        let mut contracts = Vec::new();
        
        while !self.check(&TokenKind::RBracket) && !self.is_at_end() {
            let start = self.current().span;
            
            let kind = match self.current_kind() {
                TokenKind::Requires => {
                    self.advance();
                    ContractKind::Requires
                }
                TokenKind::Ensures => {
                    self.advance();
                    ContractKind::Ensures
                }
                TokenKind::Invariant => {
                    self.advance();
                    ContractKind::Invariant
                }
                _ => {
                    return Err(Error::UnexpectedToken {
                        expected: "requires, ensures, or invariant".to_string(),
                        got: format!("{:?}", self.current_kind()),
                        span: self.current().span,
                    });
                }
            };
            
            let enclosing = self.contract.replace((kind, Vec::new()));
            let parsed = self.parse_expr();
            let (_, snapshots) = std::mem::replace(&mut self.contract, enclosing).unwrap();
            let condition = parsed?;
            let end_span = self.tokens[self.pos.saturating_sub(1)].span;
            
            contracts.push(Contract {
                kind, snapshots,
                condition,
                span: start.merge(&end_span),
            });
            
            // Optional comma between contracts
            self.consume(&TokenKind::Comma);
        }
        
        self.expect(TokenKind::RBracket)?;
        Ok(contracts)
    }
    
    /// Parse effect annotation: pure or effect[read, write, io, ...]
    fn parse_effect_annotation(&mut self) -> Result<EffectSet> {
        if self.consume(&TokenKind::Pure) {
            return Ok(EffectSet { is_pure: true, effects: Vec::new() });
        }
        
        if self.consume(&TokenKind::Effect) {
            self.expect(TokenKind::LBracket)?;
            let mut effects = Vec::new();
            
            while !self.check(&TokenKind::RBracket) && !self.is_at_end() {
                if let TokenKind::Ident(ref name) = self.current_kind().clone() {
                    let effect = Effect::from_name(name).ok_or_else(|| Error::UnexpectedToken {
                        expected: "read, write, io, alloc, or panic".to_string(),
                        got: name.clone(),
                        span: self.current().span,
                    })?;
                    self.advance();
                    effects.push(effect);
                    if !self.consume(&TokenKind::Comma) { break; }
                } else {
                    break;
                }
            }
            
            self.expect(TokenKind::RBracket)?;
            return Ok(EffectSet { is_pure: effects.is_empty(), effects });
        }
        
        // Default: no effect annotation
        Ok(EffectSet::default())
    }

    fn parse_params(&mut self) -> Result<Vec<Param>> {
        let mut params = Vec::new();

        while !self.check(&TokenKind::RParen) && !self.check(&TokenKind::DotDotDot) && !self.is_at_end() {
            params.push(self.parse_param()?);
            if !self.consume(&TokenKind::Comma) {
                break;
            }
            // After comma, check if next is ... (variadic indicator)
            if self.check(&TokenKind::DotDotDot) {
                break;
            }
        }

        Ok(params)
    }

    fn parse_param(&mut self) -> Result<Param> {
        let start = self.current().span;
        let mutable = self.consume(&TokenKind::Mut);
        let name = self.parse_ident()?;
        self.expect(TokenKind::Colon)?;

        let explicit_own = self.consume(&TokenKind::Own);
        let ownership = if explicit_own {
            Ownership::Own
        } else if self.consume(&TokenKind::Ref) {
            Ownership::Ref
        } else if self.consume(&TokenKind::Mut) {
            Ownership::Mut
        } else {
            Ownership::Own
        };

        let ty = self.parse_type()?;
        let ty = if explicit_own { Type::Owned { inner: Box::new(ty), ownership: Ownership::Own, span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span) } } else { ty };

        Ok(Param {
            name,
            mutable,
            ownership,
            ty,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    fn parse_ident(&mut self) -> Result<Ident> {
        let token = self.current().clone();
        match &token.kind {
            TokenKind::Ident(name) => {
                self.advance();
                Ok(Ident {
                    name: name.clone(),
                    span: token.span,
                })
            }
            _ => Err(Error::ExpectedIdent { span: token.span }),
        }
    }

    /// Both spellings share one parameter grammar. A bare marker cannot
    /// silently accept even an empty argument list.
    fn parse_annotation(&mut self) -> Result<Annotation> {
        let start = self.current().span;
        let bracket = self.consume(&TokenKind::Hash);
        if bracket {
            self.expect(TokenKind::LBracket)?;
        } else {
            self.expect(TokenKind::At)?;
        }
        let name = self.parse_annotation_name()?;
        let mut args = Vec::new();
        if self.check(&TokenKind::LParen) {
            if name.name != "repr" {
                return Err(Error::Semantic {
                    code: if name.name == "drop" { "E2405" } else { "E1000" },
                    message: format!("attribute '{}' does not take arguments", name.name),
                    span: self.current().span,
                });
            }
            self.advance();
            let mut groups = 0;
            while self.consume(&TokenKind::LParen) { groups += 1; }
            args.push(Expr::Ident(self.parse_ident()?));
            for _ in 0..groups { self.expect(TokenKind::RParen)?; }
            self.consume(&TokenKind::Comma);
            self.expect(TokenKind::RParen)?;
        } else if name.name == "repr" {
            return Err(Error::Semantic {
                code: "E1000", message: "repr requires one representation".into(), span: name.span,
            });
        }
        if bracket { self.expect(TokenKind::RBracket)?; }

        Ok(Annotation {
            name,
            args,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    fn parse_type(&mut self) -> Result<Type> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_type_inner();
        self.limits.leave();
        result
    }

    fn parse_type_inner(&mut self) -> Result<Type> {
        let start = self.current().span;

        // Ownership modifiers: own T, ref T, mut T, shared T
        // These create an Owned type wrapper (for future semantic analysis)
        if self.consume(&TokenKind::Own) {
            let inner = self.parse_type()?;
            return Ok(Type::Owned {
                inner: Box::new(inner),
                ownership: Ownership::Own,
                span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            });
        }
        
        if self.consume(&TokenKind::Shared) {
            let inner = self.parse_type()?;
            return Ok(Type::Owned {
                inner: Box::new(inner),
                ownership: Ownership::Shared,
                span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            });
        }

        // Pointer type
        if self.consume(&TokenKind::Star) {
            let volatile = self.consume(&TokenKind::Volatile);
            let inner = self.parse_type()?;
            let span = start.merge(&self.tokens[self.pos.saturating_sub(1)].span);
            return Ok(if volatile { Type::Volatile(Box::new(inner), span) }
                else { Type::Pointer(Box::new(inner), span) });
        }

        // Reference type with optional lifetime: &T or &'a T or &'a mut T
        if self.consume(&TokenKind::And) {
            // Check for optional lifetime: &'a
            let lifetime = if let TokenKind::Lifetime(name) = self.current_kind() {
                let lt = name.clone();
                self.advance();
                Some(lt)
            } else {
                None
            };
            let mutable = self.consume(&TokenKind::Mut);
            let inner = self.parse_type()?;
            return Ok(Type::Ref {
                mutable,
                lifetime,
                inner: Box::new(inner),
                span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            });
        }

        // Array or slice
        if self.consume(&TokenKind::LBracket) {
            let elem = self.parse_type()?;
            if self.consume(&TokenKind::Semicolon) {
                let size = self.parse_expr()?;
                self.expect(TokenKind::RBracket)?;
                let span=start.merge(&self.tokens[self.pos.saturating_sub(1)].span);
                if let Expr::Literal(Literal::Int(n,_))=size {
                    let size=usize::try_from(n).map_err(|_|Error::Expected("nonnegative array size representable on this host".into(),span))?;
                    return Ok(Type::Array {elem:Box::new(elem),size,span});
                }
                return Ok(Type::ArrayExpr {elem:Box::new(elem),size:Box::new(size),span});
            } else {
                self.expect(TokenKind::RBracket)?;
                return Ok(Type::Slice(
                    Box::new(elem),
                    start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                ));
            }
        }

        // Unit or tuple
        if self.consume(&TokenKind::LParen) {
            if self.consume(&TokenKind::RParen) {
                return Ok(Type::Unit(start.merge(&self.tokens[self.pos.saturating_sub(1)].span)));
            }

            let first = self.parse_type()?;
            if self.consume(&TokenKind::Comma) {
                let mut types = vec![first];
                loop {
                    if self.check(&TokenKind::RParen) {
                        break;
                    }
                    types.push(self.parse_type()?);
                    if !self.consume(&TokenKind::Comma) {
                        break;
                    }
                }
                self.expect(TokenKind::RParen)?;
                return Ok(Type::Tuple(
                    types,
                    start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                ));
            }
            self.expect(TokenKind::RParen)?;
            return Ok(first);
        }

        // Named type or Generic type
        if let TokenKind::Ident(name) = self.current_kind().clone() {
            self.advance();
            if name == "_" { return Ok(Type::Infer(start)); }
            if name == "dyn" {
                let interface=self.parse_type()?;
                let end=interface.span();
                let Type::Named(name,_) = interface else {return Err(Error::semantic_expected("E2407","one non-generic interface after dyn",end));};
                return Ok(Type::Dyn(name,start.merge(&end)));
            }
            let mut ty_name = name;
            while self.consume(&TokenKind::ColonColon) {
                ty_name.push_str("::");
                ty_name.push_str(&self.parse_ident()?.name);
            }

            // Parse generic arguments if present: Foo<i32, String> or Foo<i32, 3, 3>
            if self.consume(&TokenKind::Lt) {
                 let mut generic_args = Vec::new();
                 loop {
                     // Try to parse as a const expression first (number literals or identifiers that could be const params)
                     let arg = self.parse_generic_arg()?;
                     generic_args.push(arg);

                     if self.at_type_close() {
                         break;
                     }
                     self.expect(TokenKind::Comma)?;
                 }
                 self.expect(TokenKind::Gt)?;

                 let span = start.merge(&self.tokens[self.pos.saturating_sub(1)].span);
                 if generic_args.iter().any(|arg| matches!(arg, GenericArg::Const(_))) {
                     return Ok(Type::GenericWithArgs { name: ty_name, args: generic_args, span });
                 }
                 let inner_types = generic_args.into_iter().filter_map(|arg| match arg {
                     GenericArg::Type(ty) => Some(ty), GenericArg::Const(_) => None,
                 }).collect();
                 return Ok(Type::Generic(ty_name, inner_types, span));
            }

            return Ok(Type::Named(ty_name, start.merge(&self.tokens[self.pos.saturating_sub(1)].span)));
        }

        if self.check(&TokenKind::Fn) {
            return Err(Error::function_pointer_type(self.current().span));
        }
        Err(Error::ExpectedType { span: self.current().span })
    }

    fn parse_block(&mut self) -> Result<Block> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_block_inner();
        self.limits.leave();
        if let Ok(value) = &result { self.limits.block(value)?; }
        result
    }

    fn parse_block_inner(&mut self) -> Result<Block> {
        let start = self.current().span;
        self.expect(TokenKind::LBrace)?;

        let mut stmts = Vec::new();
        while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
            stmts.push(self.parse_stmt()?);
        }

        self.expect(TokenKind::RBrace)?;

        Ok(Block {
            stmts,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    fn parse_stmt(&mut self) -> Result<Stmt> {
        match self.current_kind() {
            TokenKind::Let => self.parse_let_stmt(),
            TokenKind::Return => self.parse_return_stmt(),
            TokenKind::Break => {
                let span = self.current().span;
                self.advance();
                Ok(Stmt::Break { span })
            }
            TokenKind::Continue => {
                let span = self.current().span;
                self.advance();
                Ok(Stmt::Continue { span })
            }
            TokenKind::Semicolon => {
                let span = self.current().span;
                self.advance();
                Ok(Stmt::Empty { span })
            }
            _ => {
                // A block-like expression at statement position ends at its closing
                // brace. A following `*p = ...` is a new statement, not multiplication.
                // Expression contexts (let/return/arguments) still use full precedence.
                let expr = if matches!(self.current_kind(), TokenKind::If | TokenKind::While | TokenKind::For | TokenKind::Loop | TokenKind::Match | TokenKind::Unsafe | TokenKind::LBrace) {
                    self.parse_statement_control()?
                } else { self.parse_expr()? };
                if self.consume(&TokenKind::Semicolon) {
                    Ok(Stmt::Semi(expr))
                } else {
                    Ok(Stmt::Expr(expr))
                }
            }
        }
    }

    fn parse_let_stmt(&mut self) -> Result<Stmt> {
        let start = self.current().span;
        self.expect(TokenKind::Let)?;

        let mutable = self.consume(&TokenKind::Mut);
        let name = self.parse_ident()?;

        // P5.1: Type annotation is REQUIRED for let statements
        // AetherLang enforces explicit types to reduce AI hallucinations
        let ty = if self.consume(&TokenKind::Colon) {
            Some(self.parse_type()?)
        } else {
            return Err(Error::Expected(
                "type annotation required: use `let x: Type = value;` (AetherLang requires explicit types)".into(),
                self.current().span
            ));
        };

        let value = if self.consume(&TokenKind::Eq) {
            Some(self.parse_expr()?)
        } else {
            None
        };

        Ok(Stmt::Let {
            name,
            mutable,
            ty,
            value,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    fn parse_return_stmt(&mut self) -> Result<Stmt> {
        let start = self.current().span;
        self.expect(TokenKind::Return)?;

        let value = if !self.check(&TokenKind::Semicolon)
            && !self.check(&TokenKind::RBrace)
            && !self.is_at_end()
        {
            Some(self.parse_expr()?)
        } else {
            None
        };

        Ok(Stmt::Return {
            value,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    // ==================== Expression Parsing (Pratt) ====================

    fn parse_expr(&mut self) -> Result<Expr> {
        self.parse_expr_bp(0)
    }

    /// Parse expression with binding power (Pratt parsing)
    fn parse_expr_bp(&mut self, min_bp: u8) -> Result<Expr> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_expr_bp_inner(min_bp);
        self.limits.leave();
        if let Ok(value) = &result { self.limits.expression(value)?; }
        result
    }

    fn parse_expr_bp_inner(&mut self, min_bp: u8) -> Result<Expr> {
        let mut left = self.parse_primary()?;

        loop {
            let op_token = self.current().clone();
            
            // Handle Call: expr(args)
            if op_token.kind == TokenKind::LParen {
                let bp = 20; // Postfix precedence
                if bp < min_bp {
                    break;
                }
                self.advance(); // consume (
                left = self.parse_call_rest(left)?;
                self.limits.expression(&left)?;
                continue;
            }

            // Ranges bind below arithmetic/comparison and above assignment.
            if op_token.kind == TokenKind::DotDot {
                let bp = 2;
                if bp < min_bp { break; }
                self.advance();
                let end = self.parse_expr_bp(bp + 1)?;
                let span = left.span().merge(&end.span());
                left = Expr::Range { start: Some(Box::new(left)), end: Some(Box::new(end)), span };
                self.limits.expression(&left)?;
                continue;
            }

            let Some(bp) = op_token.kind.binary_precedence() else {
                break;
            };

            if bp < min_bp {
                break;
            }

            // Handle Cast: expr as Type
            if op_token.kind == TokenKind::As {
                self.advance(); // consume 'as'
                let ty = self.parse_type()?;
                let span = left.span().merge(&ty.span()); // assuming Type has span()
                
                left = Expr::Cast {
                    expr: Box::new(left),
                    ty,
                    span,
                };
                self.limits.expression(&left)?;
                continue;
            }

            self.advance();
            let op = Self::token_to_binop(&op_token.kind)?;

            // Right-associative for assignment
            let next_bp = if op.is_assignment() {
                bp
            } else {
                bp + 1
            };

            let right = self.parse_expr_bp(next_bp)?;
            let span = left.span().merge(&right.span());

            left = Expr::Binary {
                left: Box::new(left),
                op,
                right: Box::new(right),
                span,
            };
            self.limits.expression(&left)?;
        }

        Ok(left)
    }

    fn parse_call_rest(&mut self, func: Expr) -> Result<Expr> {
        if let Expr::Ident(name) = &func {
            let query = match name.name.as_str() {
                "size_of" => Some(LayoutQuery::Size), "align_of" => Some(LayoutQuery::Align),
                "offset_of" => Some(LayoutQuery::Offset), _ => None,
            };
            if let Some(query) = query {
                let ty = self.parse_type()?;
                let field = if query == LayoutQuery::Offset { self.expect(TokenKind::Comma)?; Some(self.parse_ident()?) } else { None };
                let end = self.expect(TokenKind::RParen)?.span;
                return Ok(Expr::Layout { query, ty, field, span: name.span.merge(&end) });
            }
        }
        let previous = self.allow_struct_literal;
        self.allow_struct_literal = true;
        let mut args = Vec::new();
        if !self.check(&TokenKind::RParen) {
            loop {
                args.push(self.parse_expr()?);
                if !self.consume(&TokenKind::Comma) {
                    break;
                }
                if self.check(&TokenKind::RParen) {
                    break;
                }
            }
        }
        self.expect(TokenKind::RParen)?;
        self.allow_struct_literal = previous;
        
        // Calculate span
        let start_span = func.span();
        let end_span = self.tokens[self.pos.saturating_sub(1)].span;

        Ok(Expr::Call {
            func: Box::new(func),
            args,
            span: start_span.merge(&end_span),
        })
    }

    fn parse_statement_control(&mut self) -> Result<Expr> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_atom(false);
        self.limits.leave();
        if let Ok(value) = &result { self.limits.expression(value)?; }
        result
    }

    fn parse_primary(&mut self) -> Result<Expr> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_primary_inner();
        self.limits.leave();
        if let Ok(value) = &result { self.limits.expression(value)?; }
        result
    }

    // Keep recursive prefix parsing outside the large atom match. In debug
    // builds that match has a sizeable frame even when just parsing a '-'.
    fn parse_primary_inner(&mut self) -> Result<Expr> {
        if self.contract.is_some() && matches!(self.current_kind(), TokenKind::Ident(n) if n == "old")
            && self.peek().is_some_and(|t| t.kind == TokenKind::LParen) {
            let span = self.current().span;
            self.advance();
            self.advance();
            let param = self.parse_ident()?;
            self.expect(TokenKind::RParen)?;
            let (kind, snapshots) = self.contract.as_mut().unwrap();
            if *kind != ContractKind::Ensures {
                return Err(Error::semantic_expected("E2104", "old(parameter) in a postcondition", span));
            }
            let name = format!("@old:{}", param.name);
            snapshots.push(param);
            return Ok(Expr::Ident(Ident { name, span }));
        }
        if matches!(self.current_kind(), TokenKind::Ident(n) if n == "async")
            && self.peek().is_some_and(|t| matches!(t.kind, TokenKind::Or | TokenKind::OrOr))
        {
            // Keep the closure AST intact until captures are known. Like await,
            // this marker is not a source identifier or a callable symbol.
            let start = self.advance().span;
            let value = self.parse_atom(false)?;
            let span = start.merge(&value.span());
            return Ok(Expr::Call {
                func: Box::new(Expr::Ident(Ident { name: "@async_closure".into(), span: start })),
                args: vec![value],
                span,
            });
        }
        if matches!(self.current_kind(),TokenKind::Ident(n) if n=="await") {
            let start=self.advance().span;
            let value=self.parse_expr_bp(19)?;
            let span=start.merge(&value.span());
            return Ok(Expr::Call{func:Box::new(Expr::Ident(Ident{name:"@async_await".into(),span:start})),args:vec![value],span});
        }
        if !matches!(self.current_kind(), TokenKind::Minus | TokenKind::Tilde | TokenKind::Not | TokenKind::Star | TokenKind::And) {
            return self.parse_atom(true);
        }
        let token = self.advance();
        let mutable = token.kind == TokenKind::And && self.consume(&TokenKind::Mut);
        let inner = self.parse_primary()?;
        let span = token.span.merge(&inner.span());
        let expr = match token.kind {
            TokenKind::Star => Expr::Deref { expr: Box::new(inner), span },
            TokenKind::And => Expr::Ref { expr: Box::new(inner), mutable, span },
            kind => Expr::Unary {
                op: match kind { TokenKind::Minus => UnOp::Neg, TokenKind::Tilde => UnOp::BitNot, _ => UnOp::Not },
                expr: Box::new(inner), span,
            },
        };
        self.parse_postfix(expr)
    }

    fn parse_atom(&mut self, postfix: bool) -> Result<Expr> {
        let token = self.current().clone();

        let expr = match &token.kind {
            // Literals
            TokenKind::IntLit(n) => {
                self.advance();
                Expr::Literal(Literal::Int(*n, token.span))
            }
            TokenKind::FloatLit(n) => {
                self.advance();
                Expr::Literal(Literal::Float(*n, token.span))
            }
            TokenKind::StringLit(s) => {
                self.advance();
                Expr::Literal(Literal::String(s.clone(), token.span))
            }
            TokenKind::CharLit(c) => {
                self.advance();
                Expr::Literal(Literal::Char(*c, token.span))
            }
            TokenKind::True => {
                self.advance();
                Expr::Literal(Literal::Bool(true, token.span))
            }
            TokenKind::False => {
                self.advance();
                Expr::Literal(Literal::Bool(false, token.span))
            }

            // Identifier or struct literal
            TokenKind::Ident(_) => {
                let ident = self.parse_ident()?;
                
                // A control-flow head reserves the following brace for its body.
                // Parentheses restore the ordinary expression grammar.
                let is_struct_lit = self.allow_struct_literal && self.check(&TokenKind::LBrace);

                if is_struct_lit {
                    let start_span = ident.span;
                    self.advance(); // consume '{'
                    
                    let mut fields = Vec::new();
                    while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
                        // Parse field name
                        let field_name = self.parse_ident()?;
                        self.expect(TokenKind::Colon)?;
                        let field_value = self.parse_expr()?;
                        fields.push((field_name, field_value));
                        
                        if !self.consume(&TokenKind::Comma) {
                            break;
                        }
                    }
                    
                    let end_token = self.expect(TokenKind::RBrace)?;
                    return Ok(Expr::StructLit {
                        name: ident,
                        fields,
                        span: start_span.merge(&end_token.span),
                    });
                }

                // Check for Path: Ident::Ident
                if self.check(&TokenKind::ColonColon) {
                    let mut segments = vec![ident];
                    while self.consume(&TokenKind::ColonColon) {
                        segments.push(self.parse_ident()?);
                    }
                    let span = segments[0].span.merge(&segments.last().unwrap().span);
                    return Ok(Expr::Path {
                        segments,
                        span,
                    });
                }
                
                Expr::Ident(ident)
            }


            // Parenthesized or tuple
            TokenKind::LParen => {
                self.advance();
                if self.check(&TokenKind::RParen) {
                    self.advance();
                    return self.parse_postfix(Expr::Tuple {
                        elements: Vec::new(),
                        span: token.span.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                    });
                }

                let previous = self.allow_struct_literal;
                self.allow_struct_literal = true;
                let first = self.parse_expr()?;
                self.allow_struct_literal = previous;
                if self.consume(&TokenKind::Comma) {
                    let mut elements = vec![first];
                    while !self.check(&TokenKind::RParen) && !self.is_at_end() {
                        elements.push(self.parse_expr()?);
                        if !self.consume(&TokenKind::Comma) {
                            break;
                        }
                    }
                    self.expect(TokenKind::RParen)?;
                    return self.parse_postfix(Expr::Tuple {
                        elements,
                        span: token.span.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                    });
                }

                self.expect(TokenKind::RParen)?;
                first
            }

            // Block
            TokenKind::LBrace => Expr::Block(self.parse_block()?),

            // If
            TokenKind::If => self.parse_if_expr()?,

            // Match  
            TokenKind::Match => self.parse_match_expr()?,

            // Loop
            TokenKind::Loop => {
                self.advance();
                let body = self.parse_block()?;
                Expr::Loop {
                    span: token.span.merge(&body.span),
                    body,
                }
            }

            // While
            TokenKind::While => {
                self.advance();
                let invariants = if self.check(&TokenKind::LBracket)
                    && self.peek().is_some_and(|t| t.kind == TokenKind::Invariant) {
                    self.parse_contract_block()?
                } else { Vec::new() };
                let cond = self.parse_control_expr()?;
                let body = self.parse_block()?;
                Expr::While {
                    invariants,
                    cond: Box::new(cond),
                    span: token.span.merge(&body.span),
                    body,
                }
            }

            // For
            TokenKind::For => {
                self.advance();
                let var = self.parse_ident()?;
                self.expect(TokenKind::In)?;
                let iter = self.parse_control_expr()?;
                let body = self.parse_block()?;
                Expr::For {
                    var,
                    iter: Box::new(iter),
                    span: token.span.merge(&body.span),
                    body,
                }
            }

            // Unsafe with optional AI metadata: unsafe(reason="...", verifier=name) { }
            TokenKind::Unsafe => {
                self.advance();
                
                // Parse optional metadata: unsafe(reason = "...", verifier = name)
                let (reason, verifier) = if self.consume(&TokenKind::LParen) {
                    let mut reason = None;
                    let mut verifier = None;
                    
                    while !self.check(&TokenKind::RParen) && !self.is_at_end() {
                        let key = self.parse_ident()?;
                        self.expect(TokenKind::Eq)?;
                        
                        match key.name.as_str() {
                            "reason" => {
                                if let TokenKind::StringLit(s) = self.current_kind() {
                                    reason = Some(s.clone());
                                    self.advance();
                                }
                            }
                            "verifier" => {
                                verifier = Some(self.parse_ident()?);
                            }
                            _ => {}
                        }
                        
                        self.consume(&TokenKind::Comma);
                    }
                    self.expect(TokenKind::RParen)?;
                    (reason, verifier)
                } else {
                    (None, None)
                };
                
                let body = self.parse_block()?;
                Expr::Unsafe {
                    span: token.span.merge(&body.span),
                    body,
                    reason,
                    verifier,
                }
            }
            
            // Inline Assembly: asm!("template", in("reg") val, out("reg") val, clobber("memory"))
            TokenKind::Asm => {
                self.advance();
                self.expect(TokenKind::Not)?; // asm!
                self.expect(TokenKind::LParen)?;
                
                // Parse template string
                let template = if let TokenKind::StringLit(s) = self.current_kind() {
                    let t = s.clone();
                    self.advance();
                    t
                } else {
                    return Err(Error::Expected("string literal".into(), self.current().span));
                };

                let mut operands = Vec::new();
                while self.consume(&TokenKind::Comma) && !self.check(&TokenKind::RParen) {
                    let ident_str = if let TokenKind::In = self.current_kind() {
                        self.advance();
                        "in".to_string()
                    } else if let TokenKind::Ident(name) = self.current_kind() {
                        let s = name.clone();
                        self.advance();
                        s
                    } else {
                         return Err(Error::Expected("asm operand type (in/out/inout/clobber)".into(), self.current().span));
                    };

                    let kind = match ident_str.as_str() {
                        "in" => AsmOperandKind::Input,
                        "out" => AsmOperandKind::Output,
                        "inout" => AsmOperandKind::InOut,
                        "clobber" => AsmOperandKind::Clobber,
                        _ => return Err(Error::Expected("asm operand type (in/out/inout/clobber)".into(), self.tokens[self.pos.saturating_sub(1)].span)),
                    };
                    
                    self.expect(TokenKind::LParen)?;
                    
                    // Parse options (register class or clobber string)
                    let options = if let TokenKind::StringLit(s) = self.current_kind() {
                        let o = s.clone();
                        self.advance();
                        o
                    } else if let TokenKind::Ident(i) = &self.current().kind {
                        let o = i.clone();
                        self.advance();
                        o
                    } else {
                        return Err(Error::Expected("string or identifier".into(), self.current().span));
                    };
                    
                    self.expect(TokenKind::RParen)?;
                    
                    let expr = if kind != AsmOperandKind::Clobber {
                        Some(self.parse_expr()?)
                    } else {
                        None
                    };
                    
                    operands.push(AsmOperand { kind, options, expr });
                }
                
                self.expect(TokenKind::RParen)?;
                
                Expr::Asm {
                    template,
                    operands,
                    span: token.span.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                }
            }

            // Array literal: [a, b, c] or [expr; N]
            TokenKind::LBracket => {
                self.advance();
                let mut elements = Vec::new();

                // Check for empty array
                if self.check(&TokenKind::RBracket) {
                    self.advance();
                    return Ok(Expr::Array {
                        elements,
                        span: token.span.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                    });
                }

                // Parse first element
                let first = self.parse_expr()?;

                // Check for repeat syntax: [expr; N]
                if self.consume(&TokenKind::Semicolon) {
                    let count = self.parse_expr()?;
                    self.expect(TokenKind::RBracket)?;
                    return self.parse_postfix(Expr::ArrayRepeat {value:Box::new(first),count:Box::new(count),span:token.span.merge(&self.tokens[self.pos.saturating_sub(1)].span)});
                } else {
                    // Normal array literal: [a, b, c]
                    elements.push(first);
                    while self.consume(&TokenKind::Comma) {
                        if self.check(&TokenKind::RBracket) {
                            break; // trailing comma
                        }
                        elements.push(self.parse_expr()?);
                    }
                    self.expect(TokenKind::RBracket)?;
                }

                Expr::Array {
                    elements,
                    span: token.span.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                }
            }

            // Closure: |x, y| expr or |x: T| -> T expr
            TokenKind::Or | TokenKind::OrOr => {
                let empty = matches!(token.kind, TokenKind::OrOr);
                self.advance(); // consume | or ||
                let mut params = Vec::new();
                
                // Parse parameters: |x: T, y: T| - types are REQUIRED (P5.1)
                while !empty && !self.check(&TokenKind::Or) && !self.is_at_end() {
                    let name = self.parse_ident()?;
                    // P5.1: Closure parameters MUST have explicit types
                    let ty = if self.consume(&TokenKind::Colon) {
                        Some(self.parse_type()?)
                    } else {
                        return Err(Error::Expected(
                            "closure parameter requires type annotation: use `|x: Type|` (AetherLang requires explicit types)".into(),
                            self.current().span
                        ));
                    };
                    params.push(ClosureParam { name, ty });
                    if !self.consume(&TokenKind::Comma) {
                        break;
                    }
                }
                if !empty { self.expect(TokenKind::Or)?; } // closing |
                
                // Optional return type: -> T
                let ret_type = if self.consume(&TokenKind::Arrow) {
                    Some(self.parse_type()?)
                } else {
                    None
                };
                
                // Body can be a block { ... } or single expression
                let body = if self.check(&TokenKind::LBrace) {
                    Expr::Block(self.parse_block()?)
                } else {
                    self.parse_expr()?
                };
                let body_span = body.span();
                
                Expr::Closure {
                    params,
                    ret_type,
                    body: Box::new(body),
                    span: token.span.merge(&body_span),
                }
            }

            _ => return Err(Error::ExpectedExpr { span: token.span }),
        };

        // Dot and '?' cannot start another statement, so keep those explicit
        // suffixes even in statement position (e.g. unsafe { result() }?).
        if postfix || matches!(self.current_kind(), TokenKind::Dot | TokenKind::Question) {
            self.parse_postfix(expr)
        } else { Ok(expr) }
    }

    fn parse_postfix(&mut self, mut expr: Expr) -> Result<Expr> {
        self.limits.expression(&expr)?;
        loop {
            if self.consume(&TokenKind::LParen) {
                expr = self.parse_call_rest(expr)?;
            } else if self.consume(&TokenKind::Dot) {
                if let TokenKind::IntLit(index) = self.current_kind() {
                    let field = Ident { name: index.to_string(), span: self.current().span };
                    self.advance();
                    expr = Expr::Field { span: expr.span().merge(&field.span), expr: Box::new(expr), field };
                    self.limits.expression(&expr)?;
                    continue;
                }
                let field = self.parse_ident()?;
                if self.consume(&TokenKind::LParen) {
                    // Method call
                    let mut args = Vec::new();
                    while !self.check(&TokenKind::RParen) && !self.is_at_end() {
                        args.push(self.parse_expr()?);
                        if !self.consume(&TokenKind::Comma) {
                            break;
                        }
                    }
                    self.expect(TokenKind::RParen)?;
                    expr = Expr::MethodCall {
                        span: expr.span().merge(&self.tokens[self.pos.saturating_sub(1)].span),
                        expr: Box::new(expr),
                        method: field,
                        args,
                    };
                } else {
                    // Field access
                    expr = Expr::Field {
                        span: expr.span().merge(&field.span),
                        expr: Box::new(expr),
                        field,
                    };
                }
            } else if self.consume(&TokenKind::LBracket) {
                // Index
                let index = self.parse_expr()?;
                self.expect(TokenKind::RBracket)?;
                expr = Expr::Index {
                    span: expr.span().merge(&self.tokens[self.pos.saturating_sub(1)].span),
                    expr: Box::new(expr),
                    index: Box::new(index),
                };
            } else if self.consume(&TokenKind::Question) {
                // Error propagation (try operator)
                expr = Expr::Try {
                    span: expr.span().merge(&self.tokens[self.pos.saturating_sub(1)].span),
                    expr: Box::new(expr),
                };
            } else {
                break;
            }
            self.limits.expression(&expr)?;
        }
        Ok(expr)
    }

    fn parse_if_expr(&mut self) -> Result<Expr> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_if_expr_inner();
        self.limits.leave();
        if let Ok(value) = &result { self.limits.expression(value)?; }
        result
    }

    fn parse_if_expr_inner(&mut self) -> Result<Expr> {
        let start = self.current().span;
        self.expect(TokenKind::If)?;

        let cond = self.parse_control_expr()?;
        let then_block = self.parse_block()?;

        let else_block = if self.consume(&TokenKind::Else) {
            if self.check(&TokenKind::If) {
                // else if: parse as nested if expression wrapped in a block
                let nested_if = self.parse_if_expr()?;
                let span = nested_if.span();
                Some(Block {
                    stmts: vec![Stmt::Expr(nested_if)],
                    span,
                })
            } else {
                Some(self.parse_block()?)
            }
        } else {
            None
        };

        let end = else_block.as_ref().map(|b| b.span).unwrap_or(then_block.span);

        Ok(Expr::If {
            cond: Box::new(cond),
            then_block,
            else_block,
            span: start.merge(&end),
        })
    }

    fn parse_match_expr(&mut self) -> Result<Expr> {
        let start = self.current().span;
        self.expect(TokenKind::Match)?;

        let expr = self.parse_control_expr()?;
        self.expect(TokenKind::LBrace)?;

        let mut arms = Vec::new();
        while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
            arms.push(self.parse_match_arm()?);
        }

        self.expect(TokenKind::RBrace)?;

        Ok(Expr::Match {
            expr: Box::new(expr),
            arms,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    fn parse_match_arm(&mut self) -> Result<MatchArm> {
        let start = self.current().span;
        let pattern = self.parse_pattern()?;
        let guard = if self.consume(&TokenKind::If) { Some(Box::new(self.parse_expr()?)) } else { None };

        self.expect(TokenKind::FatArrow)?;
        let body = self.parse_expr()?;

        self.consume(&TokenKind::Comma);

        Ok(MatchArm {
            pattern,
            guard,
            body,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    fn parse_pattern(&mut self) -> Result<Pattern> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_pattern_inner();
        self.limits.leave();
        result
    }

    fn pattern_integer(&mut self) -> Result<Literal> {
        let start = self.current().span;
        let negative = self.consume(&TokenKind::Minus);
        let token = self.current().clone();
        if matches!(token.kind, TokenKind::FloatLit(_)) {
            return Err(Error::Semantic {
                code: "E2104", message: "floating-point patterns require an explicit guard".into(),
                span: token.span,
            });
        }
        let TokenKind::IntLit(value) = token.kind else {
            return Err(Error::Expected("integer literal in pattern".into(), token.span));
        };
        self.advance();
        let value = if negative {
            value.checked_neg().ok_or_else(|| Error::Expected("representable integer literal".into(), start))?
        } else { value };
        Ok(Literal::Int(value, start.merge(&token.span)))
    }

    fn parse_pattern_inner(&mut self) -> Result<Pattern> {
        let token = self.current().clone();

        match &token.kind {
            TokenKind::Ident(name) if name == "_" => {
                self.advance();
                Ok(Pattern::Wildcard { span: token.span })
            }
            TokenKind::Ident(name) => {
                self.advance();
                let first_ident = Ident { name: name.clone(), span: token.span };
                
                // Expected enum type resolves an unqualified payload pattern.
                // Parentheses distinguish Ready(x)/Pending() from a new binding.
                if self.consume(&TokenKind::LParen) {
                    let mut fields=Vec::new();
                    while !self.check(&TokenKind::RParen) {
                        fields.push(self.parse_pattern()?);
                        if !self.consume(&TokenKind::Comma) {break;}
                    }
                    let end=self.expect(TokenKind::RParen)?.span;
                    return Ok(Pattern::Variant{enum_name:None,variant:first_ident,fields,span:token.span.merge(&end)});
                }
                // Check for path pattern (e.g., Color::Red)
                if self.consume(&TokenKind::ColonColon) {
                    let variant = self.parse_ident()?;
                    let end_span = variant.span;
                    
                    // Check for optional tuple payload (e.g., Some(x))
                    let fields = if self.consume(&TokenKind::LParen) {
                        let mut fields = vec![];
                        if !self.check(&TokenKind::RParen) {
                            fields.push(self.parse_pattern()?);
                            while self.consume(&TokenKind::Comma) {
                                if self.check(&TokenKind::RParen) { break; }
                                fields.push(self.parse_pattern()?);
                            }
                        }
                        self.expect(TokenKind::RParen)?;
                        fields
                    } else {
                        vec![]
                    };
                    
                    Ok(Pattern::Variant {
                        enum_name: Some(first_ident),
                        variant,
                        fields,
                        span: token.span.merge(&end_span),
                    })
                } else {
                    if name == "_" {
                        Ok(Pattern::Wildcard { span: token.span })
                    } else {
                        Ok(Pattern::Binding {
                            name: first_ident,
                            mutable: false,
                            span: token.span,
                        })
                    }
                }
            }
            TokenKind::LParen => {
                self.advance();
                let first = self.parse_pattern()?;
                if !self.consume(&TokenKind::Comma) {
                    self.expect(TokenKind::RParen)?;
                    return Ok(first);
                }
                let mut elements = vec![first];
                while !self.check(&TokenKind::RParen) {
                    elements.push(self.parse_pattern()?);
                    if !self.consume(&TokenKind::Comma) { break; }
                }
                let end = self.expect(TokenKind::RParen)?.span;
                Ok(Pattern::Tuple { elements, span: token.span.merge(&end) })
            }
            TokenKind::IntLit(_) | TokenKind::Minus | TokenKind::FloatLit(_) => {
                let start = self.pattern_integer()?;
                if !self.consume(&TokenKind::DotDot) { return Ok(Pattern::Literal(start)); }
                let inclusive = self.consume(&TokenKind::Eq);
                let end = self.pattern_integer()?;
                let span = token.span.merge(&end.span());
                Ok(Pattern::Range { start, end, inclusive, span })
            }
            TokenKind::StringLit(s) => {
                self.advance();
                Ok(Pattern::Literal(Literal::String(s.clone(), token.span)))
            }
            TokenKind::True => {
                self.advance();
                Ok(Pattern::Literal(Literal::Bool(true, token.span)))
            }
            TokenKind::False => {
                self.advance();
                Ok(Pattern::Literal(Literal::Bool(false, token.span)))
            }
            _ => Err(Error::ExpectedPattern { span: token.span }),
        }
    }

    // ==================== Struct, Enum, Impl, Interface, Const ====================

    fn parse_struct_with_attrs(&mut self, annotations: Vec<Annotation>, repr: Option<Repr>) -> Result<StructDef> {
        let start = self.current().span;

        let is_pub = self.consume(&TokenKind::Pub);
        self.expect(TokenKind::Struct)?;

        let name = self.parse_ident()?;
        
        let generic_params = if self.check(&TokenKind::Lt) {
            self.parse_generic_params(false)?
        } else {
            Vec::new()
        };

        // Extract type-only params for backward compatibility
        let type_params: Vec<Ident> = generic_params.iter()
            .filter_map(|p| match p {
                GenericParam::Type(name) | GenericParam::Bound { name, .. } => Some(name.clone()),
                GenericParam::Const { .. } => None,
            })
            .collect();

        // Parse optional invariants/contracts before body
        let invariants = if self.check(&TokenKind::LBracket) {
            self.parse_contract_block()?
        } else {
            Vec::new()
        };

        self.expect(TokenKind::LBrace)?;

        let mut fields = Vec::new();
        while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
            // Allow optional 'pub' visibility on fields (currently ignored)
            let _is_pub_field = self.consume(&TokenKind::Pub);
            
            let field_name = self.parse_ident()?;
            self.expect(TokenKind::Colon)?;
            let ty = self.parse_type()?;

            fields.push(Field {
                span: field_name.span.merge(&ty.span()),
                name: field_name,
                ty,
            });

            self.consume(&TokenKind::Comma);
        }

        self.expect(TokenKind::RBrace)?;

        if matches!(repr, Some(Repr::Transparent)) && fields.len() != 1 {
            return Err(Error::Semantic {
                code: "E1000",
                message: "repr(transparent) requires exactly one field".into(),
                span: name.span,
            });
        }
        Ok(StructDef {
            name,
            generic_params,
            type_params,
            fields,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            annotations,
            invariants,
            is_pub,
        })
    }

    fn parse_enum(&mut self) -> Result<EnumDef> {
        let start = self.current().span;
        self.expect(TokenKind::Enum)?;
        let name = self.parse_ident()?;
        
        let generic_params = if self.check(&TokenKind::Lt) {
            self.parse_generic_params(false)?
        } else {
            Vec::new()
        };

        // Extract type-only params for backward compatibility
        let type_params: Vec<Ident> = generic_params.iter()
            .filter_map(|p| match p {
                GenericParam::Type(name) | GenericParam::Bound { name, .. } => Some(name.clone()),
                GenericParam::Const { .. } => None,
            })
            .collect();

        self.expect(TokenKind::LBrace)?;
        let mut variants = Vec::new();
        while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
            let var_name = self.parse_ident()?;

            let mut fields = Vec::new();
            if self.consume(&TokenKind::LParen) {
                while !self.check(&TokenKind::RParen) && !self.is_at_end() {
                    fields.push(self.parse_type()?);
                    if !self.consume(&TokenKind::Comma) {
                        break;
                    }
                }
                self.expect(TokenKind::RParen)?;
            }

            variants.push(Variant {
                span: var_name.span,
                name: var_name,
                fields,
            });

            self.consume(&TokenKind::Comma);
        }

        self.expect(TokenKind::RBrace)?;

        Ok(EnumDef {
            name,
            variants,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            generic_params,
            type_params,
        })
    }

    fn parse_impl_name(&mut self) -> Result<Ident> {
        let mut id = self.parse_ident()?;
        while self.consume(&TokenKind::ColonColon) {
            let member = self.parse_ident()?;
            id.name.push_str("::");
            id.name.push_str(&member.name);
            id.span = id.span.merge(&member.span);
        }
        Ok(id)
    }

    fn parse_impl(&mut self) -> Result<ImplBlock> {
        let start = self.current().span;
        self.expect(TokenKind::Impl)?;

        let first = self.parse_impl_name()?;

        let (interface, target) = if self.consume(&TokenKind::For) {
            (Some(first), self.parse_impl_name()?)
        } else {
            (None, first)
        };

        self.expect(TokenKind::LBrace)?;

        let mut methods = Vec::new();
        let mut associated_types = Vec::new();
        while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
            if self.consume(&TokenKind::Type) {
                let name = self.parse_ident()?;
                if interface.is_none() {
                    return Err(Error::semantic_expected("E2104", "an interface impl for an associated type", name.span));
                }
                self.expect(TokenKind::Eq)?;
                let ty = self.parse_type()?;
                self.expect(TokenKind::Semicolon)?;
                associated_types.push((name, ty));
                continue;
            }
            let method = self.parse_function()?;
            if method.generic_params.iter().any(|p| matches!(p, GenericParam::Bound { .. })) {
                return Err(Error::semantic_expected("E2104", "interface bounds on a free function", method.span));
            }
            methods.push(method);
        }

        self.expect(TokenKind::RBrace)?;

        Ok(ImplBlock {
            target,
            interface,
            associated_types,
            requirements: Vec::new(),
            methods,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    fn parse_interface(&mut self) -> Result<InterfaceDef> {
        let start = self.current().span;
        self.expect(TokenKind::Interface)?;

        let name = self.parse_ident()?;
        self.parse_interface_members(start, name, Vec::new())
    }

    fn parse_interface_members(&mut self, start: Span, name: Ident, type_params: Vec<Ident>) -> Result<InterfaceDef> {
        self.expect(TokenKind::LBrace)?;
        let mut methods = Vec::new();
        let mut default_methods = Vec::new();
        let mut associated_types = Vec::new();
        while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
            if self.consume(&TokenKind::Type) {
                let name = self.parse_ident()?;
                self.expect(TokenKind::Semicolon)?;
                associated_types.push(AssociatedType { span: name.span, name, default_ty: None, bounds: Vec::new() });
                continue;
            }
            let signature = self.parse_fn_sig()?;
            if self.check(&TokenKind::LBrace) {
                let body = self.parse_block()?;
                default_methods.push(Function {
                    span: signature.span.merge(&body.span),
                    name: signature.name.clone(),
                    params: signature.params.clone(),
                    ret_type: signature.ret_type.clone(),
                    effects: signature.effects.clone(),
                    contracts: Vec::new(),
                    annotations: Vec::new(),
                    generic_params: Vec::new(),
                    type_params: Vec::new(),
                    is_pub: false,
                    body,
                });
            } else {
                self.consume(&TokenKind::Semicolon);
            }
            methods.push(signature);
        }
        self.expect(TokenKind::RBrace)?;
        Ok(InterfaceDef {
            name, type_params, methods, default_methods,
            associated_types,
            abstract_templates: Vec::new(),
            supertraits: Vec::new(),
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            is_pub: false,
        })
    }

    fn parse_fn_sig(&mut self) -> Result<FunctionSig> {
        let start = self.current().span;
        self.expect(TokenKind::Fn)?;

        let name = self.parse_ident()?;
        self.expect(TokenKind::LParen)?;
        let params = self.parse_params()?;
        self.expect(TokenKind::RParen)?;

        let ret_type = if self.consume(&TokenKind::Arrow) {
            Some(self.parse_type()?)
        } else {
            None
        };

        let effects = self.parse_effect_annotation()?;
        Ok(FunctionSig {
            name,
            params,
            ret_type,
            effects,
            contracts: Vec::new(),
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    fn parse_const(&mut self) -> Result<ConstDef> {
        let start = self.current().span;
        self.expect(TokenKind::Const)?;

        let name = self.parse_ident()?;

        let ty = if self.consume(&TokenKind::Colon) {
            Some(self.parse_type()?)
        } else {
            None
        };

        self.expect(TokenKind::Eq)?;
        let value = self.parse_expr()?;
        self.consume(&TokenKind::Semicolon);

        Ok(ConstDef {
            name,
            ty,
            value,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    // ==================== P1 Phase B: Trait and Type Alias ====================
    
    /// Parse trait definition: trait Name { fn method_sig; ... }
    fn parse_trait_def(&mut self) -> Result<InterfaceDef> {
        let start = self.current().span;
        self.expect(TokenKind::Trait)?;

        let name = self.parse_ident()?;
        
        // Optional type parameters: trait Name<T, U>
        let type_params = if self.consume(&TokenKind::Lt) {
            let mut params = Vec::new();
            while !self.at_type_close() && !self.is_at_end() {
                params.push(self.parse_ident()?);
                if !self.consume(&TokenKind::Comma) {
                    break;
                }
            }
            self.expect(TokenKind::Gt)?;
            params
        } else {
            Vec::new()
        };
        
        self.parse_interface_members(start, name, type_params)
    }

    /// Parse type alias: type Name = Type
    fn parse_type_alias(&mut self) -> Result<TypeAliasDef> {
        let start = self.current().span;
        self.expect(TokenKind::Type)?;
        
        let name = self.parse_ident()?;
        
        // Optional type parameters: type Name<T>
        let type_params = if self.consume(&TokenKind::Lt) {
            let mut params = Vec::new();
            while !self.at_type_close() && !self.is_at_end() {
                params.push(self.parse_ident()?);
                if !self.consume(&TokenKind::Comma) {
                    break;
                }
            }
            self.expect(TokenKind::Gt)?;
            params
        } else {
            Vec::new()
        };
        
        self.expect(TokenKind::Eq)?;
        let ty = self.parse_type()?;
        self.consume(&TokenKind::Semicolon);
        
        Ok(TypeAliasDef {
            name,
            type_params,
            ty,
            is_pub: false,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }
    
    /// Parse a use tree. Group members keep paths relative to their parent.
    fn parse_use(&mut self) -> Result<UseDecl> {
        let start = self.expect(TokenKind::Use)?.span;
        let mut declaration = self.parse_use_tree()?;
        self.consume(&TokenKind::Semicolon);
        declaration.span = start.merge(&self.tokens[self.pos.saturating_sub(1)].span);
        Ok(declaration)
    }

    fn parse_use_tree(&mut self) -> Result<UseDecl> {
        let start = self.current().span;
        let mut path = Vec::new();
        let kind = loop {
            if self.consume(&TokenKind::Star) {
                break UseKind::Glob;
            }
            if self.consume(&TokenKind::LBrace) {
                let mut children = Vec::new();
                while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
                    children.push(self.parse_use_tree()?);
                    if !self.consume(&TokenKind::Comma) {
                        break;
                    }
                }
                self.expect(TokenKind::RBrace)?;
                break UseKind::Group(children);
            }
            path.push(self.parse_ident()?);
            if self.consume(&TokenKind::ColonColon) {
                continue;
            }
            if self.consume(&TokenKind::As) {
                break UseKind::Alias(self.parse_ident()?);
            }
            break UseKind::Simple;
        };
        Ok(UseDecl {
            path,
            kind,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            is_pub: false,
        })
    }

    /// Parse module declaration: mod name { items } or mod name;
    fn parse_mod(&mut self) -> Result<ModuleDef> {
        self.limits.enter(self.current().span)?;
        let result = self.parse_mod_inner();
        self.limits.leave();
        result
    }

    fn parse_mod_inner(&mut self) -> Result<ModuleDef> {
        let start = self.current().span;
        self.expect(TokenKind::Mod)?;
        
        let name = self.parse_ident()?;
        
        // Check for inline module (mod foo { ... }) or external (mod foo;)
        let items = if self.consume(&TokenKind::LBrace) {
            let mut items = Vec::new();
            while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
                items.push(self.parse_item()?);
            }
            self.expect(TokenKind::RBrace)?;
            Some(items)
        } else {
            // External module - file will be loaded by semantic phase
            self.consume(&TokenKind::Semicolon);
            None
        };
        
        Ok(ModuleDef {
            name,
            items,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            is_pub: false,
        })
    }

    // ==================== Phase 8: System Features ====================

    /// Parse extern block: extern "C" { fn declarations... }
    fn parse_extern_block(&mut self) -> Result<ExternBlock> {
        let start = self.current().span;
        self.expect(TokenKind::Extern)?;

        // Parse optional ABI string (e.g., "C", "stdcall")
        let abi = if let TokenKind::StringLit(s) = self.current_kind() {
            let abi_str = s.clone();
            self.advance();
            Some(abi_str)
        } else {
            None
        };

        self.expect(TokenKind::LBrace)?;

        let mut items = Vec::new();
        while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
            items.push(self.parse_foreign_item()?);
        }

        self.expect(TokenKind::RBrace)?;

        Ok(ExternBlock {
            abi,
            items,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    /// Parse a foreign item (fn or static) inside extern block
    /// Supports @annotation syntax before fn declarations
    fn parse_foreign_item(&mut self) -> Result<ForeignItem> {
        let start = self.current().span;
        
        // Parse any @annotations before the item
        let mut annotations = Vec::new();
        while self.check(&TokenKind::At) {
            let a = self.parse_annotation()?;
            let name = a.name.name.as_str();
            if name != "pure" && Effect::from_name(name).is_none() {
                return Err(Error::Semantic {
                    code: if name == "drop" { "E2405" } else { "E1000" },
                    message: format!("unknown foreign effect annotation '{name}'"),
                    span: a.name.span,
                });
            }
            annotations.push(a);
        }
        if let Some(effect) = annotations.first().filter(|_| !self.check(&TokenKind::Fn)) {
            return Err(Error::Semantic {
                code: "E1000", message: "effect annotation requires a function".into(),
                span: effect.name.span,
            });
        }

        match self.current_kind() {
            TokenKind::Fn => {
                self.advance();
                let name = self.parse_ident()?;
                self.expect(TokenKind::LParen)?;
                let params = self.parse_params()?;
                
                // Check for variadic ... after params
                let variadic = if self.check(&TokenKind::DotDotDot) {
                    self.advance();
                    true
                } else if !params.is_empty() && self.check(&TokenKind::Comma) {
                    // Handle case: fn printf(fmt: *u8, ...)
                    self.advance();
                    if self.check(&TokenKind::DotDotDot) {
                        self.advance();
                        true
                    } else {
                        // Wasn't ..., put comma back conceptually by not consuming
                        // Actually we already consumed it, so this is an error
                        // For now, just treat as non-variadic
                        false
                    }
                } else {
                    false
                };
                
                self.expect(TokenKind::RParen)?;

                let ret_type = if self.consume(&TokenKind::Arrow) {
                    Some(self.parse_type()?)
                } else {
                    None
                };

                self.consume(&TokenKind::Semicolon);

                Ok(ForeignItem::Fn {
                    name,
                    params,
                    ret_type,
                    annotations,
                    variadic,
                    span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                })
            }
            TokenKind::Static => {
                self.advance();
                let is_mut = self.consume(&TokenKind::Mut);
                let name = self.parse_ident()?;
                self.expect(TokenKind::Colon)?;
                let ty = self.parse_type()?;
                self.consume(&TokenKind::Semicolon);

                Ok(ForeignItem::Static {
                    name,
                    ty,
                    is_mut,
                    span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
                })
            }
            _ => Err(Error::UnexpectedToken {
                expected: "fn or static in extern block".to_string(),
                got: format!("{:?}", self.current_kind()),
                span: self.current().span,
            }),
        }
    }

    /// Parse static variable: static [mut] name: type = value;
    fn parse_static_item(&mut self, annotations: Vec<Annotation>) -> Result<StaticDef> {
        let start = self.current().span;
        let is_pub = self.consume(&TokenKind::Pub);
        self.expect(TokenKind::Static)?;

        let is_mut = self.consume(&TokenKind::Mut);
        let name = self.parse_ident()?;

        self.expect(TokenKind::Colon)?;
        let ty = self.parse_type()?;

        let value = if self.consume(&TokenKind::Eq) {
            Some(self.parse_expr()?)
        } else {
            None
        };

        self.consume(&TokenKind::Semicolon);

        Ok(StaticDef {
            name,
            ty,
            value,
            is_mut,
            is_pub,
            annotations,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
        })
    }

    /// Parse union definition: union Name { fields... }
    fn parse_union_def(&mut self, repr: Option<Repr>) -> Result<UnionDef> {
        let start = self.current().span;
        let is_pub = self.consume(&TokenKind::Pub);
        self.expect(TokenKind::Union)?;

        let name = self.parse_ident()?;

        self.expect(TokenKind::LBrace)?;

        let mut fields = Vec::new();
        while !self.check(&TokenKind::RBrace) && !self.is_at_end() {
            let field_name = self.parse_ident()?;
            self.expect(TokenKind::Colon)?;
            let field_ty = self.parse_type()?;
            self.consume(&TokenKind::Comma);

            fields.push(Field {
                name: field_name.clone(),
                ty: field_ty,
                span: field_name.span,
            });
        }

        self.expect(TokenKind::RBrace)?;

        Ok(UnionDef {
            name,
            fields,
            span: start.merge(&self.tokens[self.pos.saturating_sub(1)].span),
            is_pub,
            repr,
        })
    }

    fn token_to_binop(kind: &TokenKind) -> Result<BinOp> {
        match kind {
            TokenKind::Plus => Ok(BinOp::Add),
            TokenKind::Minus => Ok(BinOp::Sub),
            TokenKind::Star => Ok(BinOp::Mul),
            TokenKind::Slash => Ok(BinOp::Div),
            TokenKind::Percent => Ok(BinOp::Mod),
            TokenKind::EqEq => Ok(BinOp::Eq),
            TokenKind::Ne => Ok(BinOp::Ne),
            TokenKind::Lt => Ok(BinOp::Lt),
            TokenKind::Le => Ok(BinOp::Le),
            TokenKind::Gt => Ok(BinOp::Gt),
            TokenKind::Ge => Ok(BinOp::Ge),
            TokenKind::AndAnd => Ok(BinOp::And),
            TokenKind::OrOr => Ok(BinOp::Or),
            TokenKind::And => Ok(BinOp::BitAnd),
            TokenKind::Or => Ok(BinOp::BitOr),
            TokenKind::Caret => Ok(BinOp::BitXor),
            TokenKind::Shl => Ok(BinOp::Shl),
            TokenKind::Shr => Ok(BinOp::Shr),
            TokenKind::Eq => Ok(BinOp::Assign),
            TokenKind::PlusEq => Ok(BinOp::Compound(CompoundOp::Add)),
            TokenKind::MinusEq => Ok(BinOp::Compound(CompoundOp::Sub)),
            TokenKind::StarEq => Ok(BinOp::Compound(CompoundOp::Mul)),
            TokenKind::SlashEq => Ok(BinOp::Compound(CompoundOp::Div)),
            TokenKind::PercentEq => Ok(BinOp::Compound(CompoundOp::Mod)),
            TokenKind::AndEq => Ok(BinOp::Compound(CompoundOp::BitAnd)),
            TokenKind::OrEq => Ok(BinOp::Compound(CompoundOp::BitOr)),
            TokenKind::CaretEq => Ok(BinOp::Compound(CompoundOp::BitXor)),
            TokenKind::ShlEq => Ok(BinOp::Compound(CompoundOp::Shl)),
            TokenKind::ShrEq => Ok(BinOp::Compound(CompoundOp::Shr)),
            _ => Err(Error::InvalidOperator { span: Span::dummy() }),
        }
    }
}

// Helper for Expr span
impl Expr {
    pub fn span(&self) -> Span {
        match self {
            Expr::Literal(lit) => lit.span(),
            Expr::Layout { span, .. } => *span,
            Expr::Ident(ident) => ident.span,
            Expr::Path { span, .. } => *span,
            Expr::Binary { span, .. } => *span,
            Expr::Unary { span, .. } => *span,
            Expr::Call { span, .. } => *span,
            Expr::Field { span, .. } => *span,
            Expr::MethodCall { span, .. } => *span,
            Expr::Index { span, .. } => *span,
            Expr::Block(block) => block.span,
            Expr::If { span, .. } => *span,
            Expr::Match { span, .. } => *span,
            Expr::Loop { span, .. } => *span,
            Expr::While { span, .. } => *span,
            Expr::For { span, .. } => *span,
            Expr::StructLit { span, .. } => *span,
            Expr::Array { span, .. } | Expr::ArrayRepeat {span,..} => *span,
            Expr::Tuple { span, .. } => *span,
            Expr::Ref { span, .. } => *span,
            Expr::Deref { span, .. } => *span,
            Expr::Cast { span, .. } => *span,
            Expr::Range { span, .. } => *span,
            Expr::Unsafe { span, .. } => *span,
            Expr::Asm { span, .. } => *span,
            Expr::Try { span, .. } => *span,
            Expr::Closure { span, .. } => *span,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(source: &str) -> Result<Program> {
        let lexer = Lexer::new(source, 0);
        let mut parser = Parser::new(lexer);
        parser.parse_program()
    }

    #[test]
    fn test_empty_function() {
        let program = parse("fn main() {}").unwrap();
        assert_eq!(program.items.len(), 1);
    }

    #[test]
    fn test_function_with_return() {
        let program = parse("fn add(a: i32, b: i32) -> i32 { return a + b }").unwrap();
        assert_eq!(program.items.len(), 1);
    }

    #[test]
    fn test_let_statement() {
        // P5.1: AetherLang requires explicit type annotations
        let program = parse("fn main() { let x: i32 = 42 }").unwrap();
        assert_eq!(program.items.len(), 1);
    }

    #[test]
    fn test_struct_def() {
        let program = parse("struct Point { x: i32, y: i32 }").unwrap();
        assert_eq!(program.items.len(), 1);
    }

    #[test]
    fn test_if_expr() {
        let program = parse("fn main() { if x > 0 { return 1 } else { return 0 } }").unwrap();
        assert_eq!(program.items.len(), 1);
    }
    
    #[test]
    fn test_function_with_contracts() {
        let program = parse("fn divide(a: i32, b: i32) -> i32 [requires b != 0] { a / b }").unwrap();
        assert_eq!(program.items.len(), 1);
        if let Item::Function(f) = &program.items[0] {
            assert_eq!(f.contracts.len(), 1);
            assert!(matches!(f.contracts[0].kind, ContractKind::Requires));
        } else {
            panic!("Expected function");
        }
    }
    
    #[test]
    fn test_function_with_effects() {
        let program = parse("fn log(msg: str) effect[io] { }").unwrap();
        assert_eq!(program.items.len(), 1);
        if let Item::Function(f) = &program.items[0] {
            assert!(!f.effects.is_pure);
            assert_eq!(f.effects.effects.len(), 1);
            assert!(matches!(f.effects.effects[0], Effect::IO));
        } else {
            panic!("Expected function");
        }
    }
    
    #[test]
    fn test_pure_function() {
        let program = parse("fn add(a: i32, b: i32) -> i32 pure { a + b }").unwrap();
        assert_eq!(program.items.len(), 1);
        if let Item::Function(f) = &program.items[0] {
            assert!(f.effects.is_pure);
        } else {
            panic!("Expected function");
        }
    }
    
    #[test]
    fn test_pub_function() {
        let program = parse("pub fn main() {}").unwrap();
        assert_eq!(program.items.len(), 1);
        if let Item::Function(f) = &program.items[0] {
            assert!(f.is_pub);
        } else {
            panic!("Expected function");
        }
    }
    #[test]
    fn test_use_tree_preserves_groups_aliases_and_globs() {
        let program = parse("use foo::{bar as baz, nested::{x, y}, *};").unwrap();
        let Item::Use(root) = &program.items[0] else { panic!("expected use") };
        assert_eq!(root.path[0].name, "foo");
        let UseKind::Group(children) = &root.kind else { panic!("expected group") };
        assert_eq!(children.len(), 3);
        assert_eq!(children[0].path[0].name, "bar");
        assert!(matches!(&children[0].kind, UseKind::Alias(alias) if alias.name == "baz"));
        assert_eq!(children[1].path[0].name, "nested");
        assert!(matches!(&children[1].kind, UseKind::Group(items) if items.len() == 2));
        assert!(children[2].path.is_empty());
        assert!(matches!(children[2].kind, UseKind::Glob));
        let program = parse("use foo::bar as renamed;").unwrap();
        let Item::Use(root) = &program.items[0] else { panic!("expected use") };
        assert_eq!(root.path.len(), 2);
        assert!(matches!(&root.kind, UseKind::Alias(alias) if alias.name == "renamed"));
        assert!(parse("use foo::{bar baz};").is_err());
    }

    #[test]
    fn test_range_and_semicolon_are_preserved() {
        let program = parse("fn main() { for i in 1 + 2..10 - 1 { i; } 7; 8 }").unwrap();
        let Item::Function(function) = &program.items[0] else { panic!("expected fn") };
        assert!(matches!(function.body.stmts[1], Stmt::Semi(_)));
        assert!(matches!(function.body.stmts[2], Stmt::Expr(_)));
        let Stmt::Expr(Expr::For { iter, .. }) = &function.body.stmts[0] else { panic!("expected for") };
        assert!(matches!(iter.as_ref(), Expr::Range { start: Some(_), end: Some(_), .. }));
    }

    #[test]
    fn test_malformed_literals_fail_before_semantics() {
        for source in ["fn main() { let x: u64 = 18446744073709551616; }", "fn main() { let x: f64 = 1e+; }", "fn main() {} /* unfinished"] {
            assert!(matches!(parse(source), Err(Error::UnexpectedToken { .. })));
        }
    }

    #[test]
    fn integer_boundary_types_are_deferred_and_negative_patterns_preserved() {
        let program = parse("fn f(x:i64)->i64 { let high:u64=18446744073709551615; match x { -9223372036854775808=>1,_=>0 } }").unwrap();
        let Item::Function(function) = &program.items[0] else {panic!("function")};
        let statements: Vec<_> = function.body.stmts.iter().filter(|stmt| !matches!(stmt, Stmt::Empty {..})).collect();
        assert_eq!(statements.len(), 2);
        assert!(matches!(statements[0], Stmt::Let {value:Some(Expr::Literal(Literal::Int(value,_))),..} if *value == u64::MAX as i128));
        assert!(matches!(statements[1], Stmt::Expr(Expr::Match {arms,..}) if matches!(&arms[0].pattern,Pattern::Literal(Literal::Int(value,_)) if *value == i64::MIN as i128)));
    }

    #[test]
    fn block_statements_do_not_consume_following_dereference_assignment() {
        let program = parse("fn f(p: *i32, b: bool) { if b {} *p = 1; while b {} *p = 2; let x: i32 = if b { 1 } else { 2 }; }").unwrap();
        let Item::Function(function) = &program.items[0] else { panic!("expected fn") };
        assert_eq!(function.body.stmts.len(), 6);
        assert!(matches!(function.body.stmts[1], Stmt::Semi(Expr::Binary { op: BinOp::Assign, .. })));
        assert!(matches!(function.body.stmts[3], Stmt::Semi(Expr::Binary { op: BinOp::Assign, .. })));
    }

    #[test]
    fn control_statements_do_not_capture_a_following_parenthesized_place() {
        let program=parse("fn f(){let mut a:[i64;1]=[0];if true {} (a)[0]=2;while false{} (a)[0]=3;let b:[i64;1]=(if true{a}else{a});unsafe{g()}?;}").unwrap();
        let Item::Function(function)=&program.items[0] else {panic!("function")};
        let statements:Vec<_>=function.body.stmts.iter().filter(|statement|!matches!(statement,Stmt::Empty{..})).collect();
        assert_eq!(statements.len(),7);
        assert!(matches!(statements[6],Stmt::Semi(Expr::Try{..})));
        assert!(matches!(statements[2],Stmt::Semi(Expr::Binary{op:BinOp::Assign,..})));
        assert!(matches!(statements[4],Stmt::Semi(Expr::Binary{op:BinOp::Assign,..})));
    }

    #[test]
    fn qualified_types_and_const_generic_arguments_are_preserved() {
        let program = parse("fn f(x: module::Value, y: Array<i32, 4>) {}").unwrap();
        let Item::Function(function) = &program.items[0] else { panic!("expected fn") };
        assert!(matches!(&function.params[0].ty, Type::Named(name, _) if name == "module::Value"));
        assert!(matches!(&function.params[1].ty, Type::GenericWithArgs { args, .. } if args.len() == 2 && matches!(&args[1], GenericArg::Const(Expr::Literal(Literal::Int(4, _))))));
    }

    #[test]
    fn const_declarations_accept_optional_semicolons() {
        assert_eq!(parse("const X: i32 = 1; const Y: i32 = 2 fn f() {}").unwrap().items.len(), 3);
    }

    #[test]
    fn public_type_alias_preserves_export_visibility() {
        let program = parse("pub type Number = i32; type PrivateNumber = i64;").unwrap();
        let Item::TypeAlias(public) = &program.items[0] else { panic!("expected type alias") };
        let Item::TypeAlias(private) = &program.items[1] else { panic!("expected type alias") };
        assert!(public.is_pub);
        assert!(!private.is_pub);
        assert_eq!(public.name.name, "Number");
        assert!(matches!(&public.ty, Type::Named(name, _) if name == "i32"));
    }

    #[test]
    fn record_attributes_require_one_representation_on_a_record() {
        for name in ["C", "packed"] {
            assert!(parse(&format!("#[repr({name})] pub struct S {{ x:u8 }}")).is_ok());
            assert!(parse(&format!("@repr({name}) pub union U {{ x:u8 }}")).is_ok());
        }
        for invalid in [
            "#[repr(C)] @repr(packed) struct S { x:u8 }",
            "@repr(C) #[repr(C)] pub union U { x:u8 }",
            "#[repr(other)] struct S { x:u8 }",
            "#[repr(C,packed)] struct S { x:u8 }",
            "@repr(C) pub fn f() {}",
        ] {
            assert!(parse(invalid).is_err(), "{invalid}");
        }
    }

    #[test]
    fn system_annotations_and_public_items_keep_their_meaning() {
        let program = parse("@volatile #[no_mangle] pub fn read(p: *volatile i32) -> i32 { return *p; }");
        assert!(program.is_ok());
        let program = parse("#[no_mangle] @volatile pub fn read(p: *volatile i32) -> i32 { return *p; } pub static mut X:i32=0; @repr(C) pub union U { a:i32, b:f32 }").unwrap();
        let Item::Function(f) = &program.items[0] else { panic!("function") };
        assert_eq!(f.annotations.iter().map(|a| a.name.name.as_str()).collect::<Vec<_>>(), vec!["no_mangle","volatile"]);
        assert!(matches!(f.params[0].ty, Type::Volatile(_, _)));
        assert!(matches!(&program.items[1], Item::Static(s) if s.is_pub));
        assert!(matches!(&program.items[2], Item::Union(u) if u.is_pub && u.repr == Some(Repr::C)));
        let program = parse("extern \"C\" { @pure fn abs(x:i32)->i32; }").unwrap();
        let Item::Extern(ext) = &program.items[0] else {panic!("extern")};
        assert!(matches!(&ext.items[0], ForeignItem::Fn { annotations, .. } if annotations[0].name.name == "pure"));
    }

    #[test]
    fn static_annotations_are_retained_for_linkage() {
        let program = parse("#[no_mangle] static mut ABI:i64=7; @no_mangle pub static ALSO:i32=2; pub static PUBLIC:i32=1;").unwrap();
        for item in &program.items[..2] {
            let Item::Static(definition) = item else { panic!("static") };
            assert_eq!(definition.annotations.len(), 1);
            assert_eq!(definition.annotations[0].name.name, "no_mangle");
        }
        assert!(matches!(&program.items[2], Item::Static(definition) if definition.is_pub && definition.annotations.is_empty()));
    }

    #[test]
    fn empty_aggregates_and_control_braces_are_unambiguous() {
        let p = parse("struct Empty {} fn f(b:bool) { let x:Empty=Empty{}; if b {} while b {} if test(Empty{}) {} match x {} if (Empty{}).ok {} }").unwrap();
        let Item::Function(f)=&p.items[1] else {panic!("function")};
        let statements:Vec<_>=f.body.stmts.iter().filter(|s|!matches!(s,Stmt::Empty{..})).collect();
        assert_eq!(statements.len(),6);
        assert!(matches!(statements[1],Stmt::Expr(Expr::If{cond,..}) if matches!(cond.as_ref(),Expr::Ident(_))));
    }

    #[test]
    fn adjacent_generic_closers_do_not_consume_assignment_or_shift() {
        let p=parse("type Link<T>=*T; fn f() { let x:Box<Box<i64>>=make(); let b:bool=4>=3; let n:i64=8>>1; }").unwrap();
        let Item::Function(f)=&p.items[1] else {panic!("function")};
        let statements:Vec<_>=f.body.stmts.iter().filter(|s|!matches!(s,Stmt::Empty{..})).collect();
        assert_eq!(statements.len(),3);
        assert!(matches!(statements[1],Stmt::Let{value:Some(Expr::Binary{op:BinOp::Ge,..}),..}));
        assert!(matches!(statements[2],Stmt::Let{value:Some(Expr::Binary{op:BinOp::Shr,..}),..}));
        let generic=parse("fn f<const N:usize>(values:[i64;N])->usize {N}").unwrap();
        let Item::Function(f)=&generic.items[0] else {panic!("function")};
        assert!(matches!(&f.generic_params[0], GenericParam::Const{name,..} if name.name=="N"));
        assert!(matches!(&f.params[0].ty,Type::ArrayExpr{..}));
        let p=parse("fn f(x:Box<UUID>) {}").unwrap();
        let Item::Function(f)=&p.items[0] else {panic!("function")};
        assert!(matches!(&f.params[0].ty,Type::Generic(_,args,_) if matches!(&args[0],Type::Named(name,_) if name=="UUID")));
    }

    #[test]
    fn layout_queries_take_types_not_value_expressions() {
        let program = parse("fn main() { size_of([u8;16]); align_of(*i64); offset_of(Packet, tail); }").unwrap();
        let Item::Function(f)=&program.items[0] else {panic!("function")};
        assert!(matches!(&f.body.stmts[0],Stmt::Semi(Expr::Layout {query:LayoutQuery::Size,ty:Type::Array {size:16,..},..})));
        assert!(matches!(&f.body.stmts[2],Stmt::Semi(Expr::Layout {query:LayoutQuery::Offset,field:Some(field),..}) if field.name=="tail"));
    }

    #[test]
    fn parameter_binding_mutability_is_separate_from_ownership() {
        let program=parse("fn f(mut value:i32, borrowed:&mut i32, mut owned:own Item, legacy:mut i32) {}").unwrap();
        let Item::Function(f)=&program.items[0] else {panic!("function")};
        assert!(f.params[0].mutable);
        assert_eq!(f.params[0].ownership,Ownership::Own);
        assert!(!f.params[1].mutable);
        assert!(matches!(f.params[1].ty,Type::Ref{mutable:true,..}));
        assert!(f.params[2].mutable);
        assert!(matches!(f.params[2].ty,Type::Owned{ownership:Ownership::Own,..}));
        assert!(!f.params[3].mutable);
        assert_eq!(f.params[3].ownership,Ownership::Mut);
    }

}
