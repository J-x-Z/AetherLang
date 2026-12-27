//! Semantic Analysis for AetherLang
//!
//! Performs:
//! - Symbol table management (scopes, definitions)
//! - Contextual type checking and canonical constant facts
//! - Definite assignment, scoped loans, and reference provenance
//! - Transitive effect inference and explicit effect bounds
#![allow(dead_code)]

use std::collections::{HashMap, HashSet};
use crate::frontend::ast::*;
use crate::types::*;
use crate::types::type_system::ConstBinOp;
use crate::utils::{Span, Error, Result};

// The only conditions shared by type checking, flow analysis and IR that
// can be selected without interpreting a potentially effectful expression.
pub(crate) fn literal_branch(expr: &Expr) -> Option<bool> {
    if let Expr::Literal(Literal::Bool(flag, _)) = expr { Some(*flag) } else { None }
}

#[path = "semantic_constants.rs"]
mod constants;
#[path = "semantic_system.rs"]
mod system;
#[path = "semantic_flow.rs"]
mod flow;
#[path = "semantic_effects.rs"]
mod effects;
#[path = "semantic_methods.rs"]
mod methods;
#[path = "semantic_places.rs"]
mod places;
#[path = "semantic_interfaces.rs"]
mod interfaces;
#[path = "semantic_contracts.rs"]
mod contracts;
#[path = "semantic_tuples.rs"]
mod tuples;
#[path = "semantic_host.rs"]
mod host;
#[path = "semantic_owned.rs"]
mod owned;
#[path = "semantic_enums.rs"]
mod enums;
#[path = "semantic_patterns.rs"]
mod patterns;
#[path = "semantic_memory.rs"]
mod memory;
#[path = "semantic_simd.rs"]
mod simd;
pub use places::{ResolvedPlace, PlaceOrigin};
pub use methods::{ResolvedMethodSignature, ResolvedMethodCall, ReceiverAdjustment};
pub use constants::{ScalarConstant, SemanticFacts, TypedInitializer, InitializerValue};

// ==================== Symbol Table ====================

/// Unique identifier for a scope
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct ScopeId(usize);

/// Symbol information
#[derive(Debug, Clone)]
pub struct Symbol {
    pub name: String,
    pub kind: SymbolKind,
    pub ty: ResolvedType,
    pub span: Span,
    pub mutable: bool,
}

/// Kind of symbol
#[derive(Debug, Clone)]
pub enum SymbolKind {
    Variable,
    Function { params: Vec<ResolvedType>, ret: ResolvedType, type_params: Vec<String>, const_params: Vec<(String, ResolvedType)>, effects: EffectSet },
    Struct { fields: StructFields, type_params: Vec<String>, const_params: Vec<(String, ResolvedType)> },
    Enum { variants: Vec<String>, type_params: Vec<String>, const_params: Vec<(String, ResolvedType)> },
    Param { ownership: Ownership },
    TypeParam,
    /// Const generic parameter (e.g., N in `const N: usize`)
    ConstParam { ty: ResolvedType },
    TypeAlias { target: ResolvedType },
}

/// A scope containing symbols
#[derive(Debug)]
struct Scope {
    parent: Option<ScopeId>,
    symbols: HashMap<String, Symbol>,
}

/// Symbol table with nested scopes
pub struct SymbolTable {
    scopes: Vec<Scope>,
    current: ScopeId,
}

impl SymbolTable {
    pub fn new() -> Self {
        // Create global scope
        let global = Scope {
            parent: None,
            symbols: HashMap::new(),
        };
        Self {
            scopes: vec![global],
            current: ScopeId(0),
        }
    }

    /// Enter a new scope
    pub fn enter_scope(&mut self) -> ScopeId {
        let id = ScopeId(self.scopes.len());
        self.scopes.push(Scope {
            parent: Some(self.current),
            symbols: HashMap::new(),
        });
        self.current = id;
        id
    }

    /// Exit the current scope
    pub fn exit_scope(&mut self) {
        if let Some(parent) = self.scopes[self.current.0].parent {
            self.current = parent;
        }
    }

    /// Define a symbol in the current scope
    pub fn define(&mut self, symbol: Symbol) -> Result<()> {
        let scope = &mut self.scopes[self.current.0];
        if let Some(existing) = scope.symbols.get(&symbol.name) {
            // Allow extern functions to override builtin function definitions
            if existing.span == Span::dummy()
               && matches!(existing.kind, SymbolKind::Function { .. })
               && matches!(symbol.kind, SymbolKind::Function { .. }) {
                // Silently replace - extern declaration overrides builtin
                scope.symbols.insert(symbol.name.clone(), symbol);
                return Ok(());
            }
            return Err(Error::DuplicateDefinition {
                name: symbol.name.clone(),
                span: symbol.span,
            });
        }
        scope.symbols.insert(symbol.name.clone(), symbol);
        Ok(())
    }

    /// Look up a symbol, searching from current scope upward
    pub fn lookup(&self, name: &str) -> Option<&Symbol> {
        let mut scope_id = Some(self.current);
        while let Some(id) = scope_id {
            if let Some(symbol) = self.scopes[id.0].symbols.get(name) {
                return Some(symbol);
            }
            scope_id = self.scopes[id.0].parent;
        }
        None
    }

    /// Look up a symbol only in the current scope
    pub fn lookup_local(&self, name: &str) -> Option<&Symbol> {
        self.scopes[self.current.0].symbols.get(name)
    }
}

impl Default for SymbolTable {
    fn default() -> Self {
        Self::new()
    }
}

// ==================== Semantic Analyzer ====================

/// Semantic analyzer
pub struct SemanticAnalyzer {
    pub(super) origins: Option<std::sync::Arc<super::specialize::Origins>>,
    pub symbols: SymbolTable,
    pub errors: Vec<Error>,
    // AI-Native extensions
    current_return: Option<ResolvedType>,
    current_function_name: Option<String>,
    async_frames: HashSet<String>,
    in_poll: bool,
    current_module: usize,
    module_owners: HashMap<Span, usize>,
    interfaces: HashMap<String, InterfaceDef>,
    interface_effect_bounds: Vec<(String, EffectSet, Span)>,
    unsafe_depth: usize,
    loop_depth: usize,
    loop_breaks: Vec<bool>,
    variadic_functions: HashSet<String>,
    declared_types: HashMap<String, ResolvedType>,
    type_aliases: HashMap<String, Type>,
    constant_defs: HashMap<String, ConstDef>,
    facts: SemanticFacts,
    foreign_signatures: HashMap<String, String>,
    foreign_uses: HashMap<Span, Span>,
    foreign_types: HashMap<Span, ResolvedType>,
    /// C ABI symbols whose single definition is supplied by this program.
    /// Declarations may share the identity, never replace its semantics.
    c_abi_definitions: HashSet<String>,
    check_entrypoint: bool,
    system_target: String,
    llvm_abi: Option<crate::types::ffi_target::ForeignAbiTarget>,
    /// Whether we're in strict mode (@production) or lenient mode (@prototype)
    strict_mode: bool,
}

impl SemanticAnalyzer {
    pub fn new() -> Self {
        Self::for_pointer_width(PointerWidth::default())
    }

    pub fn for_pointer_width(pointer_width: PointerWidth) -> Self {
        let mut analyzer = Self {
            origins: None,
            symbols: SymbolTable::new(),
            errors: Vec::new(),
            current_return: None,
            current_function_name: None,
            async_frames: HashSet::new(),
            in_poll: false,
            current_module: 0,
            module_owners: HashMap::new(),
            interfaces: HashMap::new(),
            interface_effect_bounds: Vec::new(),
            unsafe_depth: 0,
            loop_depth: 0,
            loop_breaks: Vec::new(),
            variadic_functions: HashSet::new(),
            declared_types: HashMap::new(),
            type_aliases: HashMap::new(),
            constant_defs: HashMap::new(),
            facts: SemanticFacts { pointer_width, windows_crt: cfg!(windows), c_long_bits: Some(if cfg!(windows) { 32 } else { (pointer_width.bytes() * 8) as u8 }), ..SemanticFacts::default() },
            foreign_signatures: HashMap::new(),
            foreign_uses: HashMap::new(),
            foreign_types: HashMap::new(),
            c_abi_definitions: HashSet::new(),
            check_entrypoint: true,
            system_target: "native".into(),
            llvm_abi: None,
            strict_mode: false, // Default: lenient mode
        };
        analyzer.register_builtins();
        analyzer
    }
    
    pub fn for_target(target: &str) -> std::result::Result<Self, String> {
        let mut analyzer = Self::for_pointer_width(PointerWidth::for_target(target)?);
        if target != "native" {
            let triple: target_lexicon::Triple = target.parse().map_err(|e| format!("invalid target: {e}"))?;
            analyzer.facts.c_long_bits = triple.data_model().ok().map(|model| model.long_size().bits());
        }
        analyzer.facts.windows_crt = crate::intrinsics::windows_target(target);
        analyzer.system_target = target.into();
        Ok(analyzer)
    }

    /// Set strict mode for production-level checking
    pub fn set_strict_mode(&mut self, strict: bool) {
        self.strict_mode = strict;
    }
    
    /// Register built-in functions
    fn register_builtins(&mut self) {
        self.register_memory_intrinsics();
        for name in crate::intrinsics::platform_names() {
            let spec = crate::intrinsics::platform(name).expect("platform inventory");
            self.define_builtin_with_effects(name, spec.params(), spec.result(),
                EffectSet { is_pure: false, effects: vec![Effect::Read] });
        }
        for name in crate::intrinsics::host_builtin_names() {
            let builtin = crate::intrinsics::host_builtin(name).expect("host builtin inventory");
            self.define_builtin_with_effects(name, builtin.params(self.facts.pointer_width), builtin.result(), builtin.effects());
        }

        self.register_vector_intrinsics();
    }
    
    /// Define a built-in function
    fn define_builtin(&mut self, name: &str, params: Vec<ResolvedType>, ret: ResolvedType) {
        self.define_builtin_with_effects(name, params, ret, EffectSet::default());
    }

    /// Define a built-in function with specific effects
    fn define_builtin_with_effects(&mut self, name: &str, params: Vec<ResolvedType>, ret: ResolvedType, effects: EffectSet) {
        let symbol = Symbol {
            name: name.to_string(),
            kind: SymbolKind::Function { params, ret, type_params: vec![], const_params: vec![], effects },
            ty: ResolvedType::Unknown,
            span: Span::dummy(),
            mutable: false,
        };
        let _ = self.symbols.define(symbol);
    }

    /// Analyze a program
    pub fn analyze(&mut self, program: &Program) -> Result<()> {
        self.module_owners = program.module_owners.clone();
        self.foreign_uses.clone_from(&program.foreign_uses);
        self.check_entrypoint = !program.inner_attrs.iter().any(|attribute| attribute.name.name == "no_main");
        // Nominal names are known before resolving any signatures. This supports
        // forward and pointer-recursive structs without accepting invented types.
        for item in &program.items {
            let declaration = match item {
                Item::Struct(def) => {
                    if def.annotations.iter().any(|a| a.name.name == "async_frame") {
                        self.async_frames.insert(def.name.name.clone());
                    }
                    Some((&def.name, ResolvedType::Struct { name: def.name.name.clone(), fields: StructFields::default() }))
                }
                Item::Enum(def) => Some((&def.name, ResolvedType::Enum { name: def.name.name.clone() })),
                Item::Union(def) => Some((&def.name, ResolvedType::Struct { name: def.name.name.clone(), fields: StructFields::default() })),
                Item::Const(definition) => { self.constant_defs.insert(definition.name.name.clone(), definition.clone()); None }
                Item::TypeAlias(alias) => {
                    if !alias.type_params.is_empty() { return Err(Error::Expected("non-generic type alias; generic aliases are not implemented".into(), alias.span)); }
                    if self.type_aliases.insert(alias.name.name.clone(), alias.ty.clone()).is_some() {
                        return Err(Error::DuplicateDefinition { name: alias.name.name.clone(), span: alias.span });
                    }
                    None
                }
                _ => None,
            };
            if let Some((name, ty)) = declaration {
                if self.declared_types.insert(name.name.clone(), ty).is_some() {
                    return Err(Error::DuplicateDefinition { name: name.name.clone(), span: name.span });
                }
            }
        }
        for name in self.type_aliases.keys() {
            self.validate_alias(name, &mut HashSet::new())?;
        }
        self.validate_struct_layouts(program)?;
        // Pass 1: Collect all top-level definitions
        for item in &program.items {
            self.collect_definition(item)?;
        }

        self.collect_enum_facts(program)?;
        self.collect_interfaces(program)?;
        self.collect_methods(program)?;
        self.check_interface_implementations(program)?;
        self.check_owned_declarations(program)?;
        self.collect_destructors(program)?;
        self.prepare_constant_facts()?;

        // Pass 2: Type check all items
        for item in &program.items {
            self.check_item(item)?;
        }

        // Call identities and receiver adjustments are now known; effects use
        // those same facts instead of guessing from a method suffix.
        self.check_hosted_abi(program)?;
        self.check_foreign_abi_boundaries(program)?;
        self.check_system_attributes(program)?;
        self.analyze_flows(program)?;
        self.infer_effects(program)?;
        self.check_contract_effects(program)?;
        self.check_interface_effect_bounds()?;
        if self.errors.is_empty() {
            Ok(())
        } else {
            Err(self.errors[0].clone())
        }
    }

    fn register_foreign(&mut self, name: &str, signature: String, span: Span) -> Result<bool> {
        if let Some(previous) = self.foreign_signatures.get(name) {
            if previous != &signature {
                return Err(Error::Semantic { code: "E2202", span,
                    message: format!("conflicting foreign declarations or definition for '{}': {} versus {}", name, previous, signature) });
            }
            return Ok(false);
        }
        self.foreign_signatures.insert(name.into(), signature);
        Ok(true)
    }

    fn c_function_signature(params: &[ResolvedType], ret: &ResolvedType, variadic: bool) -> String {
        format!("C:fn({})->{}:{}", params.iter().map(|ty| Self::type_key(ty, true)).collect::<Vec<_>>().join(","),
            Self::type_key(ret, true), variadic)
    }

    pub(crate) fn type_identity(ty: &ResolvedType) -> String {
        Self::type_key(ty, false)
    }

    fn type_key(ty: &ResolvedType, c_abi: bool) -> String {
        let nested = |ty: &ResolvedType| Self::type_key(ty, c_abi);
        let ty = if c_abi { Self::c_integer_type(ty) } else { ty };
        match ty {
            ResolvedType::Struct { name, .. } => format!("struct {}", name),
            ResolvedType::Enum { name } => format!("enum {}", name),
            ResolvedType::Pointer(inner) => format!("*{}", nested(inner)),
            ResolvedType::Volatile(inner) => format!("volatile {}", nested(inner)),
            ResolvedType::Owned(inner) => format!("own {}", nested(inner)),
            ResolvedType::Reference { mutable, inner } => format!("&{}{}", mutable, nested(inner)),
            ResolvedType::Array { elem, size } => format!("[{};{}]", nested(elem), size),
            ResolvedType::Slice(inner) => format!("[{}]", nested(inner)),
            ResolvedType::Tuple(types) => format!("({})", types.iter().map(nested).collect::<Vec<_>>().join(",")),
            ResolvedType::Function { params, ret } => format!("fn({})->{}", params.iter().map(nested).collect::<Vec<_>>().join(","), nested(ret)),
            ResolvedType::Vector(inner, lanes) => format!("vector<{};{}>", nested(inner), lanes),
            ResolvedType::Generic(name, args) => format!("generic {}<{}>", name, args.iter().map(nested).collect::<Vec<_>>().join(",")),
            ResolvedType::GenericWithConsts { name, type_args, const_args } => format!("generic {}<{};{:?}>", name, type_args.iter().map(nested).collect::<Vec<_>>().join(","), const_args),
            ResolvedType::ConstParam { name, ty } => format!("const {}:{}", name, nested(ty)),
            _ => format!("{:?}", ty),
        }
    }

    /// Recursive nominal types cannot contain an infinitely expanded field tree.
    /// A forward declaration and a later field snapshot have the same identity;
    /// exact conversions must not compare those snapshots structurally.
    fn types_identical(left: &ResolvedType, right: &ResolvedType) -> bool {
        Self::type_identity(left) == Self::type_identity(right)
    }

    /// Refresh only the current nominal projection from its completed definition.
    /// Its fields may still refer back to nominal placeholders; following another
    /// field/index/deref resolves that next projection without recursive expansion.
    fn refresh_nominal_type(&self, ty: ResolvedType) -> ResolvedType {
        match ty {
            ResolvedType::Struct { ref name, .. } => self.symbols.scopes[0].symbols.get(name)
                .filter(|symbol| matches!(symbol.kind, SymbolKind::Struct { .. }))
                .map(|symbol| symbol.ty.clone()).unwrap_or(ty),
            ResolvedType::Volatile(inner) => ResolvedType::Volatile(Box::new(self.refresh_nominal_type(*inner))),
            ResolvedType::Owned(inner) => ResolvedType::Owned(Box::new(self.refresh_nominal_type(*inner))),
            other => other,
        }
    }

    fn define_type_parameters(&mut self, params: &[Ident]) -> Result<()> {
        for param in params {
            self.symbols.define(Symbol { name: param.name.clone(), kind: SymbolKind::TypeParam,
                ty: ResolvedType::GenericParam(param.name.clone()), span: param.span, mutable: false })?;
        }
        Ok(())
    }

    fn type_names(ty: &Type, behind_pointer: bool, names: &mut Vec<String>) {
        match ty {
            Type::Named(name, _) => names.push(name.clone()),
            Type::Pointer(inner, _) | Type::Slice(inner, _) | Type::Ref { inner, .. } => {
                if behind_pointer { Self::type_names(inner, true, names); }
            }
            Type::Volatile(inner, _) => Self::type_names(inner, true, names),
            Type::Array { elem, .. } | Type::ArrayExpr {elem,..} | Type::Owned { inner: elem, .. } => Self::type_names(elem, behind_pointer, names),
            Type::Tuple(elements, _) => for elem in elements { Self::type_names(elem, behind_pointer, names); },
            Type::Generic(name, args, _) => {
                names.push(name.clone());
                if behind_pointer { for arg in args { Self::type_names(arg, true, names); } }
            }
            Type::GenericWithArgs { name, args, .. } => {
                names.push(name.clone());
                if behind_pointer { for arg in args { if let GenericArg::Type(ty) = arg { Self::type_names(ty, true, names); } } }
            }
            Type::Function { params, ret, .. } if behind_pointer => {
                for param in params { Self::type_names(param, true, names); }
                Self::type_names(ret, true, names);
            }
            _ => {}
        }
    }

    fn validate_alias(&self, name: &str, visiting: &mut HashSet<String>) -> Result<()> {
        let Some(ty) = self.type_aliases.get(name) else { return Ok(()); };
        if !visiting.insert(name.into()) { return Err(Error::Expected(format!("non-recursive type alias '{}'", name), ty.span())); }
        let mut dependencies = Vec::new();
        Self::type_names(ty, true, &mut dependencies);
        for dependency in dependencies { self.validate_alias(&dependency, visiting)?; }
        visiting.remove(name);
        Ok(())
    }

    fn validate_struct_layouts(&self, program: &Program) -> Result<()> {
        let mut graph: HashMap<String, (Vec<String>, Span)> = HashMap::new();
        fn dependencies(analyzer: &SemanticAnalyzer, ty: &Type, result: &mut Vec<String>) {
            if let Type::Named(name, _) = ty {
                if let Some(alias) = analyzer.type_aliases.get(name) { dependencies(analyzer, alias, result); return; }
            }
            let mut names = Vec::new();
            SemanticAnalyzer::type_names(ty, false, &mut names);
            for name in names {
                if let Some(alias) = analyzer.type_aliases.get(&name) { dependencies(analyzer, alias, result); }
                else { result.push(name); }
            }
        }
        for item in &program.items {
            let (name, fields, span) = match item {
                Item::Struct(def) => (&def.name.name, &def.fields, def.span),
                Item::Union(def) => (&def.name.name, &def.fields, def.span),
                _ => continue,
            };
            let mut deps = Vec::new();
            for field in fields { dependencies(self, &field.ty, &mut deps); }
            graph.insert(name.clone(), (deps, span));
        }
        for item in &program.items {
            if let Item::Enum(def) = item {
                let mut deps = Vec::new();
                for variant in &def.variants {for ty in &variant.fields {dependencies(self,ty,&mut deps);}}
                graph.insert(def.name.name.clone(),(deps,def.span));
            }
        }
        fn visit(name: &str, graph: &HashMap<String, (Vec<String>, Span)>, visiting: &mut HashSet<String>, done: &mut HashSet<String>) -> Result<()> {
            if done.contains(name) { return Ok(()); }
            let Some((deps, span)) = graph.get(name) else { return Ok(()); };
            if !visiting.insert(name.into()) { return Err(Error::Expected(format!("finite layout for '{}'; use a pointer for recursive fields", name), *span)); }
            for dependency in deps { visit(dependency, graph, visiting, done)?; }
            visiting.remove(name); done.insert(name.into()); Ok(())
        }
        let mut done = HashSet::new();
        for name in graph.keys() { visit(name, &graph, &mut HashSet::new(), &mut done)?; }
        Ok(())
    }

    /// Collect a top-level definition
    fn collect_definition(&mut self, item: &Item) -> Result<()> {
        match item {
            Item::Function(func) => {
                if crate::intrinsics::is_reserved(&func.name.name){return Err(Error::Expected("non-reserved function name".into(),func.name.span));}
                self.symbols.enter_scope();
                self.define_type_parameters(&func.type_params)?;
                let params: Vec<ResolvedType> = func.params.iter()
                    .map(|p| self.resolve_type(&p.ty))
                    .collect::<Result<Vec<_>>>()?;
                let ret = func.ret_type.as_ref()
                    .map(|t| self.resolve_type(t))
                    .transpose()?
                    .unwrap_or(ResolvedType::unit());
                self.symbols.exit_scope();

                let is_c_abi = func.annotations.iter().any(|annotation| annotation.name.name == "no_mangle");
                let replaces_declaration = if is_c_abi {
                    if !self.c_abi_definitions.insert(func.name.name.clone()) {
                        return Err(Error::DuplicateDefinition { name: func.name.name.clone(), span: func.span });
                    }
                    !self.register_foreign(&func.name.name, Self::c_function_signature(&params, &ret, false), func.name.span)?
                } else { false };
                let symbol = Symbol {
                    name: func.name.name.clone(),
                    kind: SymbolKind::Function { params: params.clone(), ret: ret.clone(), type_params: func.type_params.iter().map(|p| p.name.clone()).collect(), const_params: vec![], effects: func.effects.clone() },
                    ty: ResolvedType::Function {
                        params,
                        ret: Box::new(ret),
                    },
                    span: func.span,
                    mutable: false,
                };
                if is_c_abi { self.foreign_types.insert(func.name.span, symbol.ty.clone()); }
                if replaces_declaration {
                    // The linkage registry has checked the exact resolved signature
                    // and the unique body. Do not relax duplicate checking for locals
                    // or ordinary language functions in SymbolTable::define.
                    self.symbols.scopes[0].symbols.insert(symbol.name.clone(), symbol);
                } else {
                    self.symbols.define(symbol)?;
                }
            }
            Item::Struct(s) => {
                self.symbols.enter_scope();

                // Collect type params and const params separately
                let mut type_params = Vec::new();
                let mut const_params = Vec::new();

                for param in &s.generic_params {
                    match param {
                        crate::frontend::ast::GenericParam::Type(ident)
                        | crate::frontend::ast::GenericParam::Bound {name: ident,..} => {
                            type_params.push(ident.name.clone());
                            self.symbols.define(Symbol {
                                name: ident.name.clone(),
                                kind: SymbolKind::TypeParam,
                                ty: ResolvedType::GenericParam(ident.name.clone()),
                                span: ident.span,
                                mutable: false,
                            })?;
                        }
                        crate::frontend::ast::GenericParam::Const { name, ty } => {
                            let resolved_ty = self.resolve_type(ty)?;
                            const_params.push((name.name.clone(), resolved_ty.clone()));
                            self.symbols.define(Symbol {
                                name: name.name.clone(),
                                kind: SymbolKind::ConstParam { ty: resolved_ty.clone() },
                                ty: resolved_ty,
                                span: name.span,
                                mutable: false,
                            })?;
                        }
                    }
                }

                // Also handle legacy type_params field for backward compatibility
                for param in &s.type_params {
                    if !type_params.contains(&param.name) {
                        type_params.push(param.name.clone());
                        self.symbols.define(Symbol {
                            name: param.name.clone(),
                            kind: SymbolKind::TypeParam,
                            ty: ResolvedType::GenericParam(param.name.clone()),
                            span: param.span,
                            mutable: false,
                        })?;
                    }
                }

                if s.annotations.iter().any(|a| a.name.name=="repr" &&
                    matches!(a.args.first(),Some(Expr::Ident(n)) if n.name=="packed")) {
                    self.facts.packed.insert(s.name.name.clone());
                }
                let fields: StructFields = s.fields.iter()
                    .map(|f| Ok((f.name.name.clone(), self.resolve_type(&f.ty)?)))
                    .collect::<Result<Vec<_>>>()?.into();

                self.symbols.exit_scope();

                self.symbols.define(Symbol {
                    name: s.name.name.clone(),
                    kind: SymbolKind::Struct {
                        fields: fields.clone(),
                        type_params,
                        const_params,
                    },
                    ty: ResolvedType::Struct {
                        name: s.name.name.clone(),
                        fields, // Use generic fields
                    },
                    span: s.span,
                    mutable: false,
                })?;
            }
            Item::Union(definition) => {
                if definition.fields.is_empty() { return Err(Error::Expected("at least one union field".into(), definition.span)); }
                let fields: StructFields = definition.fields.iter().map(|field| Ok((field.name.name.clone(), self.resolve_type(&field.ty)?))).collect::<Result<Vec<_>>>()?.into();
                self.facts.unions.insert(definition.name.name.clone());
                self.symbols.define(Symbol { name: definition.name.name.clone(),
                    kind: SymbolKind::Struct { fields: fields.clone(), type_params: vec![], const_params: vec![] },
                    ty: ResolvedType::Struct { name: definition.name.name.clone(), fields }, span: definition.span, mutable: false })?;
            }
            Item::Static(definition) => {
                let ty = self.resolve_type(&definition.ty)?;
                for annotation in &definition.annotations {
                    if annotation.name.name != "no_mangle" || !annotation.args.is_empty() {
                        return Err(Error::semantic_expected("E2202", "only #[no_mangle] is supported on static definitions", annotation.span));
                    }
                }
                let is_c_abi = definition.annotations.iter().any(|annotation| annotation.name.name == "no_mangle");
                let replaces_declaration = if is_c_abi {
                    if !self.c_abi_definitions.insert(definition.name.name.clone()) {
                        return Err(Error::DuplicateDefinition { name: definition.name.name.clone(), span: definition.span });
                    }
                    self.foreign_types.insert(definition.name.span, ty.clone());
                    let signature = format!("static:{}:{}", Self::type_key(&ty, true), definition.is_mut);
                    !self.register_foreign(&definition.name.name, signature, definition.name.span)?
                } else { false };
                self.facts.global_types.insert(definition.name.name.clone(), ty.clone());
                let symbol = Symbol { name: definition.name.name.clone(), kind: SymbolKind::Variable, ty,
                    span: definition.span, mutable: definition.is_mut };
                if replaces_declaration {
                    self.symbols.scopes[0].symbols.insert(symbol.name.clone(), symbol);
                } else {
                    self.symbols.define(symbol)?;
                }
            }
            Item::Enum(e) => {
                self.symbols.enter_scope();

                // Collect type params and const params separately
                let mut type_params = Vec::new();
                let mut const_params = Vec::new();

                for param in &e.generic_params {
                    match param {
                        crate::frontend::ast::GenericParam::Type(ident)
                        | crate::frontend::ast::GenericParam::Bound {name: ident,..} => {
                            type_params.push(ident.name.clone());
                            self.symbols.define(Symbol {
                                name: ident.name.clone(),
                                kind: SymbolKind::TypeParam,
                                ty: ResolvedType::GenericParam(ident.name.clone()),
                                span: ident.span,
                                mutable: false,
                            })?;
                        }
                        crate::frontend::ast::GenericParam::Const { name, ty } => {
                            let resolved_ty = self.resolve_type(ty)?;
                            const_params.push((name.name.clone(), resolved_ty.clone()));
                            self.symbols.define(Symbol {
                                name: name.name.clone(),
                                kind: SymbolKind::ConstParam { ty: resolved_ty.clone() },
                                ty: resolved_ty,
                                span: name.span,
                                mutable: false,
                            })?;
                        }
                    }
                }

                // Also handle legacy type_params field for backward compatibility
                for param in &e.type_params {
                    if !type_params.contains(&param.name) {
                        type_params.push(param.name.clone());
                        self.symbols.define(Symbol {
                            name: param.name.clone(),
                            kind: SymbolKind::TypeParam,
                            ty: ResolvedType::GenericParam(param.name.clone()),
                            span: param.span,
                            mutable: false,
                        })?;
                    }
                }

                let variants: Vec<String> = e.variants.iter()
                    .map(|v| v.name.name.clone())
                    .collect();

                self.symbols.exit_scope();

                self.symbols.define(Symbol {
                    name: e.name.name.clone(),
                    kind: SymbolKind::Enum { variants, type_params, const_params },
                    ty: ResolvedType::Enum { name: e.name.name.clone() },
                    span: e.span,
                    mutable: false,
                })?;
            }
            Item::Const(c) => {
                let ty = c.ty.as_ref()
                    .map(|t| self.resolve_type(t))
                    .transpose()?
                    .unwrap_or(ResolvedType::Unknown);

                self.symbols.define(Symbol {
                    name: c.name.name.clone(),
                    kind: SymbolKind::Variable,
                    ty,
                    span: c.span,
                    mutable: false,
                })?;
            }
            Item::Extern(ext) => {
                if ext.abi.as_deref().is_some_and(|abi| abi != "C") {
                    return Err(Error::semantic_expected("E2202","supported foreign ABI \"C\"", ext.span));
                }
                for foreign_item in &ext.items {
                    match foreign_item {
                        ForeignItem::Fn { name, params, ret_type, variadic, annotations, .. } => {
                            let param_types = params.iter().map(|param| self.resolve_type(&param.ty)).collect::<Result<Vec<_>>>()?;
                            let ret = ret_type.as_ref().map(|ty| self.resolve_type(ty)).transpose()?.unwrap_or(ResolvedType::UNIT);
                            if let Some(spec)=crate::intrinsics::memory(&name.name) {
                                if spec.params()!=param_types || spec.result()!=ret {return Err(Error::Expected("canonical memory intrinsic signature".into(),name.span));}
                            }
                            if crate::intrinsics::platform(&name.name).is_some() {return Err(Error::Expected("platform intrinsic is compiler-defined, not an extern symbol".into(),name.span));}
                            if crate::intrinsics::vector(&name.name).is_some() {return Err(Error::Expected("SIMD intrinsic is compiler-defined, not an extern symbol".into(),name.span));}
                            let effects = self.foreign_effects(&name.name, annotations);
                            self.foreign_types.insert(name.span, ResolvedType::Function { params: param_types.clone(), ret: Box::new(ret.clone()) });
                            let signature = Self::c_function_signature(&param_types, &ret, *variadic);
                            if !self.register_foreign(&name.name, signature, name.span)? {
                                if !self.c_abi_definitions.contains(&name.name) {
                                    if let Some(Symbol {kind:SymbolKind::Function {effects:previous,..},..})=self.symbols.scopes[0].symbols.get_mut(&name.name) {
                                        for effect in &effects.effects {if !previous.effects.contains(effect){previous.effects.push(*effect);}}
                                        previous.is_pure=previous.effects.is_empty();
                                    }
                                }
                                continue;
                            }
                            if *variadic { self.variadic_functions.insert(name.name.clone()); }
                            self.symbols.define(Symbol {
                                name: name.name.clone(),
                                kind: SymbolKind::Function { params: param_types.clone(), ret: ret.clone(), type_params: vec![], const_params: vec![], effects },
                                ty: ResolvedType::Function { params: param_types, ret: Box::new(ret) },
                                span: name.span, mutable: false,
                            })?;
                        }
                        ForeignItem::Static { name, ty, is_mut, .. } => {
                            let resolved = self.resolve_type(ty)?;
                            self.facts.global_types.insert(name.name.clone(), resolved.clone());
                            self.foreign_types.insert(name.span, resolved.clone());
                            let signature = format!("static:{}:{}", Self::type_key(&resolved, true), is_mut);
                            if !self.register_foreign(&name.name, signature, name.span)? { continue; }
                            self.symbols.define(Symbol { name: name.name.clone(), kind: SymbolKind::Variable,
                                ty: resolved, span: name.span, mutable: *is_mut })?;
                        }
                    }
                }
            }
            Item::TypeAlias(alias) => {
                // Resolve the target type
                let target = self.alias_target(&alias.ty)?;
                self.symbols.define(Symbol {
                    name: alias.name.name.clone(),
                    kind: SymbolKind::TypeAlias { target: target.clone() },
                    ty: target,
                    span: alias.span,
                    mutable: false,
                })?;
            }
            Item::Use(declaration) => {
                return Err(Error::Semantic { code: "E2000", message: "unresolved import reached semantic analysis; resolve modules before checking".into(), span: declaration.span });
            }
            _ => {} // Impl and Interface handled separately
        }
        Ok(())
    }
    
    /// Type check an item
    fn check_item(&mut self, item: &Item) -> Result<()> {
        match item {
            Item::Function(func) => self.check_function(func),
            Item::Struct(_) => Ok(()), // Already collected
            Item::Enum(_) => Ok(()),   // Already collected
            Item::Impl(impl_block) => self.check_impl(impl_block),
            Item::Interface(_) => Ok(()), // Already collected
            Item::Const(c) => {
                if let Some(ty) = &c.ty {
                    let expected = self.resolve_type(ty)?;
                    self.check_expected_expr(&c.value, &expected)?;
                } else { self.check_expr(&c.value)?; }
                Ok(())
            }
            Item::Macro(_) => Ok(()), // Macro expansion handled elsewhere
            Item::Module(m) => {
                // Recursively check module items
                if let Some(items) = &m.items {
                    for item in items {
                        self.check_item(item)?;
                    }
                }
                Ok(())
            }
            Item::Use(declaration) => Err(Error::Semantic { code: "E2000", message: "unresolved import reached semantic analysis; resolve modules before checking".into(), span: declaration.span }),
            // Phase 8: FFI and System features
            Item::Extern(_) => Ok(()), // FFI - external symbols registered elsewhere
            Item::Static(definition) => self.check_static_initializer(definition),
            Item::Union(_) => Ok(()),
            Item::Trait(_) => Ok(()), // Trait definitions checked in collect phase
            Item::TypeAlias(_) => Ok(()), // Type aliases resolved in collect phase
        }
    }

    /// Type check a function
    fn check_function(&mut self, func: &Function) -> Result<()> {
        let previous=self.current_function_name.replace(func.name.name.clone());
        let previous_module = self.current_module;
        self.current_module = self.module_owners.get(&func.span).copied().unwrap_or(0);
        let previous_poll = std::mem::replace(&mut self.in_poll, false);
        let result=self.check_function_inner(func);
        self.in_poll = previous_poll;
        self.current_function_name=previous;
        self.current_module = previous_module;
        result
    }
    fn check_function_inner(&mut self, func: &Function) -> Result<()> {
        self.symbols.enter_scope();
        self.define_type_parameters(&func.type_params)?;
        
        // Add parameters to scope
        for param in &func.params {
            if crate::intrinsics::is_reserved(&param.name.name){return Err(Error::Expected("non-reserved parameter name".into(),param.name.span));}
            let ty = self.resolve_type(&param.ty)?;
            if let ResolvedType::Reference { inner, .. } = &ty {
                if let ResolvedType::Owned(payload) = inner.as_ref() {
                    self.in_poll |= matches!(payload.as_ref(), ResolvedType::Struct { name, .. }
                        if self.async_frames.contains(name));
                }
            }
            self.symbols.define(Symbol {
                name: param.name.name.clone(),
                kind: SymbolKind::Param { ownership: param.ownership },
                ty: ty.clone(),
                span: param.span,
                mutable: param.mutable || param.ownership == Ownership::Mut,
            })?;
        }
        
        // Resolve return type for 'result' variable in ensures contracts
        let return_type = if let Some(ref ret_ty) = func.ret_type {
            self.resolve_type(ret_ty)?
        } else {
            ResolvedType::UNIT
        };
        
        if self.check_entrypoint && func.name.name == "main" {
            if func.ret_type.is_some() && return_type != ResolvedType::I32 {
                return Err(Error::Expected("main returning i32 (omit the return annotation for automatic status 0)".into(), func.name.span));
            }
            let params = func.params.iter().map(|param| self.resolve_type(&param.ty)).collect::<Result<Vec<_>>>()?;
            let argv = ResolvedType::Pointer(Box::new(ResolvedType::Pointer(Box::new(ResolvedType::U8))));
            if !params.is_empty() && params != vec![ResolvedType::I32, argv] {
                return Err(Error::Expected("main() or main(argc: i32, argv: **u8)".into(), func.span));
            }
        }

        self.check_function_contracts(func, &return_type)?;

        // Return checks share the same contextual typing as arguments and assignments.
        self.current_return = Some(return_type.clone());
        self.loop_depth = 0;
        self.check_function_body(&func.body, &return_type)?;
        self.current_return = None;
        

        self.symbols.exit_scope();
        Ok(())
    }

    /// Type check an impl block
    fn check_impl(&mut self, impl_block: &ImplBlock) -> Result<()> {
        let target = self.resolve_type(&Type::Named(impl_block.target.name.clone(), impl_block.target.span))?;
        self.symbols.enter_scope();
        self.symbols.define(Symbol { name: "Self".into(), kind: SymbolKind::TypeAlias { target: target.clone() },
            ty: target, span: impl_block.span, mutable: false })?;
        for method in &impl_block.methods {
            let signature = &self.facts.method_signatures[&format!("{}::{}", impl_block.target.name, method.name.name)];
            let mut lowered=method.clone();lowered.name.name=signature.emitted_name.clone();
            self.check_function(&lowered)?;
        }
        self.symbols.exit_scope();
        Ok(())
    }

    /// Type check a block
    fn check_block(&mut self, block: &Block) -> Result<ResolvedType> {
        let mut last_ty = ResolvedType::unit();

        for stmt in &block.stmts {
            let saved = self.loop_breaks.clone();
            let ty = self.check_stmt(stmt)?;
            if last_ty == ResolvedType::NEVER { self.loop_breaks = saved; }
            // A trailing semicolon or unreachable statement cannot make a return fall through.
            if last_ty != ResolvedType::NEVER && !matches!(stmt, Stmt::Empty { .. }) {
                last_ty = ty;
            }
        }

        Ok(last_ty)
    }

    /// Type check a statement
    fn check_stmt(&mut self, stmt: &Stmt) -> Result<ResolvedType> {
        match stmt {
            Stmt::Let { name, mutable, ty, value, span } => {
                if crate::intrinsics::is_reserved(&name.name){return Err(Error::Expected("non-reserved binding name".into(),name.span));}
                let declared_ty = ty.as_ref()
                    .map(|t| self.resolve_type(t))
                    .transpose()?;

                let mut diverges = false;
                let final_ty = match (declared_ty, value) {
                    (Some(expected), Some(value)) => {
                        diverges = self.check_expected_expr(value, &expected)? == ResolvedType::NEVER;
                        expected
                    }
                    (Some(expected), None) => expected,
                    (None, Some(value)) => { let ty = self.check_expr(value)?; diverges = ty == ResolvedType::NEVER; ty },
                    (None, None) => return Err(Error::semantic_expected("E2100",
                        format!("a type annotation or initializer for local '{}'", name.name), name.span)),
                };

                self.symbols.define(Symbol {
                    name: name.name.clone(),
                    kind: SymbolKind::Variable,
                    ty: final_ty,
                    span: *span,
                    mutable: *mutable,
                })?;


                Ok(if diverges { ResolvedType::NEVER } else { ResolvedType::UNIT })
            }
            Stmt::Expr(expr) => self.check_expr(expr),
            Stmt::Semi(expr) => {
                let ty = self.check_expr(expr)?;
                Ok(if ty == ResolvedType::NEVER { ty } else { ResolvedType::UNIT })
            }
            Stmt::Return { value, span } => {
                let expected = self.current_return.clone().ok_or_else(||
                    Error::Expected("return inside a function".into(), *span))?;
                if let Some(value) = value {
                    if expected == ResolvedType::Unknown {
                        self.current_return = Some(self.check_expr(value)?);
                    } else { self.check_expected_expr(value, &expected)?; }
                } else {
                    self.require_type(&expected, &ResolvedType::UNIT, *span)?;
                    if expected == ResolvedType::Unknown { self.current_return = Some(ResolvedType::UNIT); }
                }
                Ok(ResolvedType::NEVER)
            }
            Stmt::Break { span } | Stmt::Continue { span } => {
                if self.loop_depth == 0 {
                    return Err(Error::Expected("break/continue inside a loop".into(), *span));
                }
                if matches!(stmt, Stmt::Break { .. }) {
                    if let Some(has_break) = self.loop_breaks.last_mut() { *has_break = true; }
                }
                Ok(ResolvedType::NEVER)
            }
            Stmt::Empty { .. } => Ok(ResolvedType::UNIT),
        }
    }

    /// Type check an expression
    fn remember_expr_type(&mut self, expr:&Expr, ty:&ResolvedType) {
        if let Some(name)=&self.current_function_name {self.facts.expr_types.insert((name.clone(),expr.span()),ty.clone());}
    }
    fn check_expr(&mut self, expr: &Expr) -> Result<ResolvedType> {
        let ty=self.check_expr_inner(expr)?;
        self.validate_owned_shape(&ty, true, expr.span())?;
        self.remember_expr_type(expr,&ty);
        self.remember_place(expr, &ty);
        Ok(ty)
    }
    fn check_expr_inner(&mut self, expr: &Expr) -> Result<ResolvedType> {
        match expr {
            Expr::Literal(Literal::Int(value, span)) if *value > i64::MAX as i128 || *value < i64::MIN as i128 => {
                Err(Error::Expected("i64 integer literal, or an explicit representable integer context".into(), *span))
            }
            Expr::Literal(lit) => Ok(self.literal_type(lit)),
            Expr::Layout { query, ty, field, span } => {
                let resolved = self.resolve_type(ty)?;
                if *query == LayoutQuery::Offset {
                    let ResolvedType::Struct { name, fields } = &resolved else { return Err(Error::Expected("struct or union for offset_of".into(), *span)); };
                    let fields = self.symbols.lookup(name).and_then(|symbol| if let SymbolKind::Struct {fields,..}=&symbol.kind {Some(fields)}else{None}).unwrap_or(fields);
                    if !field.as_ref().is_some_and(|field| fields.iter().any(|(name,_)|name==&field.name)) {
                        return Err(Error::UnknownField {field:field.as_ref().map(|f|f.name.clone()).unwrap_or_default(),span:*span});
                    }
                }
                Ok(ResolvedType::Primitive(PrimitiveType::Usize(self.facts.pointer_width)))
            }
            
            Expr::Ident(ident) => {
                // Equal machine signatures can retain different source types (for
                // example size_t and u64). Use the declaration selected by imports.
                if let Some(ty) = self.foreign_uses.get(&ident.span).and_then(|span| self.foreign_types.get(span)) {
                    return Ok(ty.clone());
                }
                if let Some(symbol) = self.symbols.lookup(&ident.name) {
                    if matches!(symbol.kind, SymbolKind::Struct {..}|SymbolKind::Enum {..}|SymbolKind::TypeAlias {..}|SymbolKind::TypeParam) {
                        return Err(Error::semantic_expected("E2104",format!("value expression; '{}' names a type",ident.name),ident.span));
                    }
                    // For functions, return the function type from SymbolKind
                    if let SymbolKind::Function { params, ret, .. } = &symbol.kind {
                        Ok(ResolvedType::Function {
                            params: params.clone(),
                            ret: Box::new(ret.clone()),
                        })
                    } else {
                        Ok(symbol.ty.clone())
                    }
                } else {
                    Err(Error::UndefinedVariable {
                        name: ident.name.clone(),
                        span: ident.span,
                    })
                }
            }


            Expr::Path { segments, span } => {
                // Phase 11: Basic path resolution for Enum constructors and Struct static methods
                if segments.len() >= 2 {
                    let type_name = &segments[0].name;
                    let symbol_name = &segments[1].name;
                    
                    // Resolve registered associated functions and constructors.
                    let qualified_name = segments.iter().map(|s| s.name.as_str()).collect::<Vec<_>>().join("::");
                    self.check_method_visibility(&qualified_name, *span)?;
                    if let Some(symbol) = self.symbols.lookup(&qualified_name) {
                        return Ok(symbol.ty.clone());
                    }
                    
                    if let Some(Symbol { kind: SymbolKind::Enum { variants, .. }, ty, .. }) = self.symbols.lookup(type_name) {
                        if segments.len() == 2 && variants.contains(symbol_name) { return Ok(ty.clone()); }
                    }
                }
                
                Err(Error::UndefinedVariable {
                    name: segments.iter().map(|i| i.name.clone()).collect::<Vec<_>>().join("::"),
                    span: *span,
                })
            }


            Expr::Binary { left, op, right, span } => {
                if op.is_assignment() {
                    let left_ty = self.check_expr(left)?;
                    self.check_assignable(left)?;
                    let right_ty = if matches!(left_ty, ResolvedType::Pointer(_)) && matches!(op, BinOp::Compound(CompoundOp::Add | CompoundOp::Sub)) {
                        self.check_expr(right)?
                    } else { self.check_expected_expr(right, &left_ty)? };
                    if let BinOp::Compound(operation) = op {
                        self.check_binary_op(&left_ty, operation.binary(), &right_ty, *span)?;
                    }
                    return Ok(if left_ty == ResolvedType::NEVER || right_ty == ResolvedType::NEVER { ResolvedType::NEVER } else { ResolvedType::UNIT });
                }
                let lhs_hint = Self::number_hint(left);
                let rhs_hint = Self::number_hint(right);
                let (left_ty, right_ty, saved_breaks) = if lhs_hint > rhs_hint {
                    let saved = self.loop_breaks.clone();
                    let right_ty = self.check_expr(right)?;
                    let left_ty = if Self::is_numeric(&right_ty) { self.check_expected_expr(left, &right_ty)? } else { self.check_expr(left)? };
                    (left_ty, right_ty, saved)
                } else {
                    let left_ty = self.check_expr(left)?;
                    let saved = self.loop_breaks.clone();
                    let right_ty = if rhs_hint != 0 && Self::is_numeric(&left_ty) { self.check_expected_expr(right, &left_ty)? } else { self.check_expr(right)? };
                    (left_ty, right_ty, saved)
                };
                let skips=matches!((op,left.as_ref()),(BinOp::And,Expr::Literal(Literal::Bool(false,_)))|(BinOp::Or,Expr::Literal(Literal::Bool(true,_))));
                let mandatory=matches!((op,left.as_ref()),(BinOp::And,Expr::Literal(Literal::Bool(true,_)))|(BinOp::Or,Expr::Literal(Literal::Bool(false,_))));
                if left_ty==ResolvedType::NEVER || skips {self.loop_breaks=saved_breaks;}
                if left_ty == ResolvedType::NEVER || (right_ty == ResolvedType::NEVER && (!matches!(op, BinOp::And | BinOp::Or)||mandatory)) { return Ok(ResolvedType::NEVER); }
                if matches!(op,BinOp::And|BinOp::Or) && right_ty==ResolvedType::NEVER {self.require_type(&ResolvedType::BOOL,&left_ty,left.span())?;return Ok(ResolvedType::BOOL);}
                let (left_ty, right_ty) = self.common_operand_types(left, left_ty, right, right_ty);
                self.check_binary_op(&left_ty, *op, &right_ty, *span)
            }

            Expr::Try { expr, span } => self.check_try(expr, *span),

            Expr::Unary { op: UnOp::Neg, expr: operand, .. } if matches!(operand.as_ref(), Expr::Literal(Literal::Int(_, _))) => {
                self.check_expected_expr(expr, &ResolvedType::I64)
            }
            Expr::Unary { op, expr, span } => {
                let ty = self.check_expr(expr)?;
                if ty == ResolvedType::NEVER {return Ok(ty);}
                self.check_unary_op(*op, &ty, *span)
            }

            Expr::Call { func, args, span } => {
                if let Expr::Ident(ident) = func.as_ref() {
                    if let Some(operation) = crate::intrinsics::platform(&ident.name) {
                        self.check_platform_call(operation, *span)?;
                    }
                }
                let func_ty = self.check_expr(func)?;


                match func_ty {
                    ResolvedType::Function { params, ret } => {
                        // For method calls (func is field access), skip the self parameter
                        let expected_args = if matches!(func.as_ref(), Expr::Field { .. }) && !params.is_empty() {
                            params.len() - 1  // Exclude self parameter
                        } else {
                            params.len()
                        };
                        
                        // Skip arg count check for variadic C functions
                        let is_variadic = matches!(func.as_ref(), Expr::Ident(ident) if self.variadic_functions.contains(&ident.name));
                        
                        if args.len() < expected_args || (!is_variadic && args.len() != expected_args) {
                            // Debug: print function name for better error messages
                            let func_name = match func.as_ref() {
                                Expr::Ident(ident) => ident.name.clone(),
                                Expr::Path { segments, .. } => segments.iter().map(|s| s.name.clone()).collect::<Vec<_>>().join("::"),
                                _ => "unknown".to_string(),
                            };
                            return Err(Error::ArgCountMismatch {
                                func_name,
                                expected: expected_args,
                                got: args.len(),
                                span: *span,
                            });
                        }
                        
                        let mut diverges = false;
                        let mut type_substitutions: HashMap<String, ResolvedType> = HashMap::new();
                        for (index, arg) in args.iter().enumerate() {
                            if let Some(param_ty) = params.get(index) {
                                let expected = self.substitute_type(param_ty, &type_substitutions);
                                if let ResolvedType::GenericParam(name) = &expected {
                                    let arg_ty = self.check_expr(arg)?;
                                    diverges |= arg_ty == ResolvedType::NEVER;
                                    type_substitutions.insert(name.clone(), arg_ty);
                                } else {
                                    diverges |= self.check_expected_expr(arg, &expected)? == ResolvedType::NEVER;
                                }
                            } else {
                                // Variadic arguments still need semantic checking.
                                let argument = self.check_expr(arg)?;
                                self.check_tuple_abi_type(&argument, arg.span())?;
                                if self.contains_owned(&argument) { return Err(Error::semantic_expected("E2405", "no owned values in C variadic arguments", arg.span())); }
                                let scalar_or_pointer = match argument.unqualified() {
                                    ResolvedType::Primitive(primitive) => *primitive != PrimitiveType::Unit,
                                    // A direct address expression requests the existing
                                    // call-scoped C vararg pointer conversion. A stored
                                    // reference needs an explicit raw cast.
                                    ResolvedType::Reference { inner, .. } => matches!(arg, Expr::Ref { .. })
                                        && !self.contains_value_reference(inner),
                                    ResolvedType::Pointer(_) | ResolvedType::String | ResolvedType::Function { .. } => true,
                                    _ => false,
                                };
                                if !scalar_or_pointer {
                                    return Err(Error::semantic_expected("E2407", "C variadic arguments must be scalar or pointer values", arg.span()));
                                }
                                diverges |= argument == ResolvedType::NEVER;
                            }
                        }

                        if let (Expr::Ident(name), Some(function)) = (func.as_ref(), &self.current_function_name) {
                            if self.symbols.lookup(&name.name).is_some_and(|symbol| symbol.span == Span::dummy()) {
                                if let Some(builtin) = crate::intrinsics::host_builtin(&name.name) {
                                    self.facts.host_calls.insert((function.clone(), *span), builtin);
                                }
                            }
                        }
                        if let Expr::Ident(name)=func.as_ref(){self.validate_memory_call(&name.name,args,*span)?;self.validate_vector_call(&name.name,*span)?;}
                        // Substitute generic params in return type
                        let actual_ret = self.substitute_type(&ret, &type_substitutions);
                        Ok(if diverges {ResolvedType::NEVER}else{actual_ret})
                    }
                    ty if ty==ResolvedType::NEVER => {for arg in args {self.check_expr(arg)?;} Ok(ResolvedType::NEVER)}
                    _ => Err(Error::NotCallable { span: *span }),
                }
            }

            Expr::Field { .. } => Ok(self.check_place_type(expr)?.unqualified().clone()),

            Expr::If { cond, then_block, else_block, .. } => {
                self.check_if(cond, then_block, else_block.as_ref(), None)
            }

            Expr::Block(block) => {
                self.symbols.enter_scope();
                let ty = self.check_block(block)?;
                self.symbols.exit_scope();
                Ok(ty)
            }

            Expr::Loop { body, .. } => {
                let has_break = self.check_loop_body(body)?;
                Ok(if has_break { ResolvedType::UNIT } else { ResolvedType::NEVER })
            }

            Expr::While { cond, invariants, body, .. } => {
                for clause in invariants { self.check_loop_invariant(clause)?; }
                let cond_ty = self.check_expr(cond)?;
                if cond_ty != ResolvedType::bool() && cond_ty != ResolvedType::Unknown && cond_ty != ResolvedType::NEVER {
                    self.errors.push(Error::TypeMismatch {
                        expected: "bool".to_string(),
                        got: self.diagnostic_type(&cond_ty),
                        span: cond.span(),
                    });
                }
                let has_break = self.check_loop_body(body)?;
                Ok(if cond_ty == ResolvedType::NEVER || (!has_break && matches!(cond.as_ref(),Expr::Literal(Literal::Bool(true,_)))) {ResolvedType::NEVER}else{ResolvedType::UNIT})
            }

            Expr::For { var, iter, body, span } => {
                let Expr::Range { start: Some(start), end: Some(end), .. } = iter.as_ref() else {
                    return Err(Error::Expected("bounded integer range (start..end)".into(), iter.span()));
                };
                let end_hint = Self::number_hint(end);
                let (start_ty, end_ty) = if Self::number_hint(start) > end_hint {
                    let end_ty = self.check_expr(end)?;
                    let start_ty = if Self::is_integer(&end_ty) { self.check_expected_expr(start, &end_ty)? } else { self.check_expr(start)? };
                    (start_ty, end_ty)
                } else {
                    let start_ty = self.check_expr(start)?;
                    let end_ty = if end_hint != 0 && Self::is_integer(&start_ty) { self.check_expected_expr(end, &start_ty)? } else { self.check_expr(end)? };
                    (start_ty, end_ty)
                };
                let (start_ty, end_ty) = self.common_operand_types(start, start_ty, end, end_ty);
                if !Self::is_integer(&start_ty) {
                    return Err(Error::TypeMismatch { expected: "integer range".into(), got: self.diagnostic_type(&start_ty), span: iter.span() });
                }
                self.require_type(&start_ty, &end_ty, iter.span())?;
                self.symbols.enter_scope();
                self.symbols.define(Symbol {
                    name: var.name.clone(), kind: SymbolKind::Variable, ty: start_ty,
                    span: *span, mutable: false,
                })?;
                self.check_loop_body(body)?;
                self.symbols.exit_scope();
                Ok(ResolvedType::unit())
            }

            Expr::ArrayRepeat {value,count,span} => self.check_array_repeat(value,count,*span,None),
            Expr::Array { elements, .. } => {
                if elements.is_empty() {
                    return Ok(ResolvedType::Array {
                        elem: Box::new(ResolvedType::Unknown),
                        size: 0,
                    });
                }
                let first_ty = self.check_expr(&elements[0])?;
                for elem in elements.iter().skip(1) {
                    self.check_expected_expr(elem, &first_ty)?;
                }
                Ok(ResolvedType::Array {
                    elem: Box::new(first_ty),
                    size: elements.len(),
                })
            }

            Expr::Tuple { elements, .. } => {
                let types: Vec<ResolvedType> = elements.iter()
                    .map(|e| self.check_expr(e))
                    .collect::<Result<Vec<_>>>()?;
                Ok(if types.contains(&ResolvedType::NEVER) { ResolvedType::NEVER } else if types.is_empty() { ResolvedType::UNIT } else { ResolvedType::Tuple(types) })
            }

            Expr::Ref { mutable, expr, .. } => {
                let inner_ty = self.check_place_type(expr)?;
                if inner_ty==ResolvedType::NEVER {return Ok(inner_ty);}
                
                if *mutable { self.check_assignable(expr)?; }

                Ok(ResolvedType::Reference {
                    mutable: *mutable,
                    inner: Box::new(inner_ty),
                })
            }

            Expr::Deref { .. } | Expr::Index { .. } => Ok(self.check_place_type(expr)?.unqualified().clone()),

            Expr::Match { expr, arms, span } => {
                self.check_owned_match(expr)?;
                self.check_match(expr, arms, *span, None)
            },

            Expr::Unsafe { body, .. } => {
                self.symbols.enter_scope(); self.unsafe_depth+=1;
                let result = self.check_block(body);
                self.unsafe_depth-=1; self.symbols.exit_scope();
                result
            }

            Expr::MethodCall { expr, method, args, span } => self.check_method_call(expr, method, args, *span),

            Expr::StructLit { name, fields, span } => {
                // First, check struct exists and get field info
                let symbol = self.symbols.lookup(&name.name)
                    .ok_or(Error::UndefinedType { name: name.name.clone(), span: *span })
                    .cloned()?;

                if let SymbolKind::Struct { fields: def_fields, type_params, .. } = &symbol.kind {
                    let mut inferred_params = std::collections::HashMap::new();
                    
                    let mut seen = HashSet::new();
                    for (fname, _) in fields {
                        if !seen.insert(fname.name.clone()) {
                            return Err(Error::DuplicateDefinition { name: fname.name.clone(), span: fname.span });
                        }
                    }
                    if self.facts.unions.contains(&name.name) {
                        if fields.len() != 1 { return Err(Error::Expected("exactly one active union field".into(), *span)); }
                    } else {
                        for (field, _) in def_fields.iter() {
                            if !seen.contains(field) { return Err(Error::Expected(format!("initializer for field {}", field), *span)); }
                        }
                    }
                    for (fname, fvalue) in fields {
                        // Check each initializer exactly once: checking a borrow mutates ownership state.
                        // Find definition
                        if let Some((_, def_ty)) = def_fields.iter().find(|(n, _)| n == &fname.name) {
                             // Unify def_ty and fvalue_ty
                             if let ResolvedType::GenericParam(p_name) = def_ty {
                                 inferred_params.insert(p_name.clone(), self.check_expr(fvalue)?);
                             } else if let ResolvedType::Generic(g_name, g_args) = def_ty {
                                 let fvalue_ty = self.check_expr(fvalue)?;
                                 if let ResolvedType::Generic(v_name, v_args) = &fvalue_ty {
                                     if g_name == v_name && g_args.len() == v_args.len() {
                                         for (g_arg, v_arg) in g_args.iter().zip(v_args.iter()) {
                                              if let ResolvedType::GenericParam(p_name) = g_arg {
                                                  inferred_params.insert(p_name.clone(), v_arg.clone());
                                              }
                                         }
                                     }
                                 }
                             } else {
                                 self.check_expected_expr(fvalue, def_ty)?;
                             }
                        } else {
                            return Err(Error::UnknownField { field: fname.name.clone(), span: *span });
                        }
                    }
                    
                    // Construct Result
                    if !type_params.is_empty() {
                        let mut args = Vec::new();
                        for param in type_params {
                             if let Some(ty) = inferred_params.get(param) {
                                 args.push(ty.clone());
                             } else {
                                  args.push(ResolvedType::Unknown);
                             }
                        }
                        return Ok(ResolvedType::Generic(name.name.clone(), args));
                    }

                    // Return struct type (Value, not Pointer)
                    Ok(ResolvedType::Struct {
                        name: name.name.clone(),
                        fields: def_fields.clone(),
                    })
                } else {
                    Err(Error::NotAStruct { span: *span })
                }
            }


            Expr::Cast { expr, ty, span } => {
                let target_ty = self.resolve_type(ty)?;
                let source_ty = if let Some(context) = Self::wide_cast_context(expr, &target_ty) {
                    self.check_expected_expr(expr, &context)?
                } else { self.check_expr(expr)? };
                if source_ty==ResolvedType::NEVER {return Ok(source_ty);}
                if matches!(&source_ty,ResolvedType::Owned(_)) || matches!(&target_ty,ResolvedType::Owned(_)) {
                    self.check_owned_cast(&source_ty,&target_ty,*span)?;
                    return Ok(target_ty);
                }
                
                // Allow explicit casts in the following cases:
                // 1. Integer to Integer (any size)
                // 2. Integer to Pointer (for raw memory access)
                // 3. Pointer to Integer (address extraction)
                // 4. Pointer to Pointer (reinterpret)
                // 5. Same type (no-op)
                
                let is_valid_cast = match (&source_ty, &target_ty) {
                    // Same type
                    (s, t) if Self::types_identical(s, t) => true,

                    // A character's scalar value may be explicitly converted
                    // to an integer. The reverse direction requires validation.
                    (ResolvedType::Primitive(PrimitiveType::Char), ResolvedType::Primitive(p))
                        if p.is_integer() => true,
                    
                    // Int to Int
                    (ResolvedType::Primitive(p1), ResolvedType::Primitive(p2)) 
                        if (p1.is_integer() || p1.is_float() || *p1 == PrimitiveType::Bool)
                            && (p2.is_integer() || p2.is_float() || *p2 == PrimitiveType::Bool) => true,
                    
                    // Int to Pointer
                    (ResolvedType::Primitive(p), ResolvedType::Pointer(_)) => {
                        p.is_integer()
                    },
                    
                    // Pointer to Int
                    (ResolvedType::Pointer(_), ResolvedType::Primitive(p))
                        if p.is_integer() => true,
                    
                    // Pointer to Pointer
                    (ResolvedType::Pointer(_), ResolvedType::Pointer(_)) => true,
                    
                    // Reference to Pointer (same inner type or compatible)
                    (ResolvedType::Reference { inner, .. }, ResolvedType::Pointer(ptr_inner)) => {
                        // A restored binding is a new place. Raw addresses,
                        // unlike checked views, cannot be rebuilt at resume.
                        if self.in_poll && self.unsafe_depth == 0 {
                            return Err(Error::semantic_expected("E2405", "unsafe for raw address conversion in an async task; do not retain a poll-local address", *span));
                        }
                        if let ResolvedType::Owned(payload) = inner.unqualified() {
                            if self.unsafe_depth == 0 {
                                return Err(Error::semantic_expected("E2405", "unsafe block to expose an owned resource as a raw pointer", *span));
                            }
                            return if Self::types_identical(payload, ptr_inner) { Ok(target_ty) }
                                else { Err(Error::semantic_expected("E2405", "pointer to the exact payload type of the borrowed owner", *span)) };
                        }
                        Self::types_identical(inner.unqualified(), ptr_inner.unqualified())
                    },
                    
                    // Unknown source (permissive for now)
                    (ResolvedType::Unknown, _) => true,
                    
                    _ => false,
                };
                
                if !is_valid_cast {
                    return Err(Error::TypeMismatch {
                        expected: self.diagnostic_type(&target_ty),
                        got: self.diagnostic_type(&source_ty),
                        span: *span,
                    });
                }
                
                Ok(target_ty)
            }
            Expr::Range { .. } => Ok(ResolvedType::Unknown),
            Expr::Asm { template, operands, span } => {
                if self.unsafe_depth==0 {return Err(Error::semantic_expected("E2401","unsafe block for inline assembly",*span));}
                crate::asm_template::render(template, operands.iter().map(|op| op.kind), false)
                    .map_err(|message| Error::Semantic { code: "E2402", message, span: *span })?;
                let mut destinations = HashSet::new();
                let mut registers = HashSet::new();
                let mut diverges=false;
                for operand in operands {
                    // One option becomes one constraint. Do not let embedded
                    // delimiters change its operand count or break a CString.
                    if operand.options.is_empty() || operand.options.bytes().any(|b|
                        !b.is_ascii_graphic() || matches!(b, b'"' | b'\\' | b',' | b':')) {
                        return Err(Error::semantic_expected("E2401","one nonempty assembly constraint",*span));
                    }
                    let constraint = operand.options.trim_start_matches(['+', '=', '&']);
                    if matches!(operand.kind, AsmOperandKind::Input | AsmOperandKind::Clobber)
                        && operand.options.starts_with('&') {
                        return Err(Error::semantic_expected("E2401", "early clobber requires an output", *span));
                    }
                    if (matches!(operand.kind, AsmOperandKind::Clobber) ||
                        matches!(constraint, "a" | "b" | "c" | "d" | "S" | "D")) &&
                        !registers.insert(constraint) {
                        return Err(Error::semantic_expected("E2401", "duplicate clobber or fixed register, use inout", *span));
                    }
                    if let Some(expr)=&operand.expr {
                        if matches!(operand.kind, AsmOperandKind::Output | AsmOperandKind::InOut) {
                            if let Expr::Ident(id) = expr {
                                if !destinations.insert(&id.name) {
                                    return Err(Error::semantic_expected("E2401", "duplicate assembly destination", id.span));
                                }
                            }
                        }
                        let ty=self.check_expr(expr)?;
                        diverges |= ty==ResolvedType::NEVER;
                        if matches!(operand.kind,AsmOperandKind::Output|AsmOperandKind::InOut) {self.check_assignable(expr)?;}
                        let reference=matches!(ty,ResolvedType::Reference {..});
                        if reference && !matches!(operand.kind,AsmOperandKind::Input) {return Err(Error::Expected("raw pointer output; assembly cannot establish a reference lifetime".into(),expr.span()));}
                        if !matches!(ty,ResolvedType::Primitive(_)|ResolvedType::Pointer(_)|ResolvedType::Reference {..}|ResolvedType::Vector(..)) {return Err(Error::Expected("scalar or vector assembly operand".into(),expr.span()));}
                    }
                }
                Ok(if diverges {ResolvedType::NEVER}else{ResolvedType::UNIT})
            },
            
            Expr::Closure { span, .. } => Err(Error::closure_position(*span)),
        }
    }

    /// Get the type of a literal
    fn literal_type(&self, lit: &Literal) -> ResolvedType {
        match lit {
            Literal::Int(_, _) => ResolvedType::Primitive(PrimitiveType::I64), // Default to i64
            Literal::Float(_, _) => ResolvedType::F64,
            Literal::String(_, _) => ResolvedType::Pointer(Box::new(ResolvedType::Primitive(PrimitiveType::U8))), // C-style string pointer
            Literal::Char(_, _) => ResolvedType::Primitive(PrimitiveType::Char),
            Literal::Bool(_, _) => ResolvedType::Primitive(PrimitiveType::Bool),
        }
    }


    fn is_integer(ty: &ResolvedType) -> bool {
        matches!(ty, ResolvedType::Primitive(p) if p.is_integer())
    }

    fn is_numeric(ty: &ResolvedType) -> bool {
        matches!(ty, ResolvedType::Primitive(p) if p.is_integer() || p.is_float())
            || matches!(ty, ResolvedType::Vector(_, _))
    }

    fn diagnostic_type(&self, ty: &ResolvedType) -> String {
        match &self.origins {
            Some(names) => names.resolved_type(ty),
            None => format!("{ty:?}"),
        }
    }

    fn require_type(&self, expected: &ResolvedType, got: &ResolvedType, span: Span) -> Result<()> {
        if self.types_compatible(expected, got) { return Ok(()); }
        Err(Error::TypeMismatch { expected: self.diagnostic_type(expected), got: self.diagnostic_type(got), span })
    }

    /// Unsuffixed literals may adopt a context type; typed values never silently narrow.
    fn integer_constant(expr: &Expr) -> Option<i128> {
        match expr {
            Expr::Literal(Literal::Int(value, _)) => Some(*value as i128),
            Expr::Unary { op: UnOp::Neg, expr, .. } => Self::integer_constant(expr)?.checked_neg(),
            Expr::Binary { left, op, right, .. } => {
                let a = Self::integer_constant(left)?;
                let b = Self::integer_constant(right)?;
                match op {
                    BinOp::Add => a.checked_add(b), BinOp::Sub => a.checked_sub(b),
                    BinOp::Mul => a.checked_mul(b), BinOp::Div => a.checked_div(b),
                    BinOp::Mod => a.checked_rem(b), _ => None,
                }
            }
            _ => None,
        }
    }

    // A typed peer determines the width before either branch defaults to
    // i64. A mixed value block still constrains its typed arm, so it wins
    // over an all-literal peer. This ordering never changes IR evaluation.
    fn number_hint(expr: &Expr) -> u8 {
        fn tail(block: &Block) -> u8 {
            match block.stmts.iter().rev().find(|s| !matches!(s, Stmt::Empty { .. })) {
                Some(Stmt::Expr(e)) => SemanticAnalyzer::number_hint(e),
                _ => 0,
            }
        }
        fn join(a: u8, b: u8) -> u8 { if a == b { a } else { 1 } }
        match expr {
            Expr::Literal(Literal::Int(_, _) | Literal::Float(_, _)) => 2,
            Expr::Unary { op: UnOp::Neg | UnOp::BitNot, expr, .. } => Self::number_hint(expr),
            Expr::Binary { left, op: BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Mod | BinOp::BitAnd | BinOp::BitOr | BinOp::BitXor | BinOp::Shl | BinOp::Shr, right, .. } =>
                Self::number_hint(left).min(Self::number_hint(right)),
            Expr::If { then_block, else_block: Some(no), .. } => join(tail(then_block),tail(no)),
            Expr::Block(b) | Expr::Unsafe { body: b, .. } => tail(b),
            Expr::Match { arms, .. } => arms.iter().map(|a| Self::number_hint(&a.body)).reduce(join).unwrap_or(0),
            _ => 0,
        }
    }
    fn contextual_number(expr: &Expr) -> bool { Self::number_hint(expr) == 2 }
    // Existing representable source literals keep normal explicit-cast
    // truncation. An otherwise unrepresentable positive magnitude can obtain
    // its source type from an explicit wide integer/pointer cast.
    fn wide_cast_context(expr: &Expr, target: &ResolvedType) -> Option<ResolvedType> {
        fn requires_wide(expr: &Expr) -> bool {
            match expr {
                Expr::Literal(Literal::Int(value, _)) => *value > i64::MAX as i128 || *value < i64::MIN as i128,
                Expr::Unary { op: UnOp::Neg, expr: operand, .. } if matches!(operand.as_ref(), Expr::Literal(Literal::Int(_, _))) => !SemanticAnalyzer::literal_fits(expr, &ResolvedType::I64),
                Expr::Unary { expr, .. } => requires_wide(expr),
                Expr::Binary { left, right, .. } => requires_wide(left) || requires_wide(right),
                _ => false,
            }
        }
        if requires_wide(expr) && Self::integer_constant(expr).is_some() {
            let context = if matches!(target, ResolvedType::Pointer(_)) { ResolvedType::Primitive(PrimitiveType::U64) } else { target.clone() };
            if Self::is_integer(&context) && Self::literal_fits(expr, &context) { return Some(context); }
        }
        None
    }
    fn literal_fits(expr: &Expr, expected: &ResolvedType) -> bool {
        if let Some(value) = Self::integer_constant(expr) {
            if let ResolvedType::Primitive(primitive) = expected {
                if primitive.is_integer() {
                    let bits = primitive.size_of() * 8;
                    return if primitive.is_signed() {
                        value >= -(1i128 << (bits - 1)) && value < (1i128 << (bits - 1))
                    } else {
                        value >= 0 && value < (1i128 << bits)
                    };
                }
            }
        }
        fn float_constant(expr: &Expr) -> bool {
            match expr {
                Expr::Literal(Literal::Float(_, _)) => true,
                Expr::Unary { op: UnOp::Neg, expr, .. } => float_constant(expr),
                Expr::Binary { left, op: BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div, right, .. } => float_constant(left) && float_constant(right),
                _ => false,
            }
        }
        float_constant(expr) && matches!(expected, ResolvedType::Primitive(PrimitiveType::F32 | PrimitiveType::F64))
    }

    fn common_operand_types(&self, left: &Expr, left_ty: ResolvedType, right: &Expr, right_ty: ResolvedType) -> (ResolvedType, ResolvedType) {
        if left_ty != right_ty {
            if Self::literal_fits(right, &left_ty) { return (left_ty.clone(), left_ty); }
            if Self::literal_fits(left, &right_ty) { return (right_ty.clone(), right_ty); }
        }
        (left_ty, right_ty)
    }

    fn check_expected_expr(&mut self, expr: &Expr, expected: &ResolvedType) -> Result<ResolvedType> {
        let ty=self.check_expected_expr_inner(expr,expected)?;
        self.validate_owned_shape(&ty, true, expr.span())?;
        self.remember_expr_type(expr,&ty);
        Ok(ty)
    }
    fn check_expected_expr_inner(&mut self, expr: &Expr, expected: &ResolvedType) -> Result<ResolvedType> {
        // Resolve integer magnitudes before assigning the default i64 type.
        // The sole signed-minimum exception is the operand of direct unary -.
        if let Expr::Literal(Literal::Int(_, _)) = expr {
            if Self::is_integer(expected) {
                if !Self::literal_fits(expr, expected) { return Err(Error::Expected(format!("integer literal representable as {expected:?}"), expr.span())); }
                return Ok(expected.clone());
            }
        }
        if let Expr::Unary { op: UnOp::Neg, expr: operand, .. } = expr {
            if Self::is_integer(expected) && matches!(operand.as_ref(), Expr::Literal(Literal::Int(_, _))) {
                if !Self::literal_fits(expr, expected) { return Err(Error::Expected(format!("integer literal representable as {expected:?}"), expr.span())); }
                self.remember_expr_type(operand, expected);
                return Ok(expected.clone());
            }
        }
        // Propagate the chosen arithmetic type to every operand. Casting only
        // the result after a signed division would corrupt high u64 literals.
        if Self::is_numeric(expected) {
            match expr {
                Expr::Binary { left, op: BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Mod | BinOp::BitAnd | BinOp::BitOr | BinOp::BitXor | BinOp::Shl | BinOp::Shr, right, .. } => {
                    let left_ty = self.check_expected_expr(left, expected)?;
                    let right_ty = self.check_expected_expr(right, expected)?;
                    if left_ty == ResolvedType::NEVER || right_ty == ResolvedType::NEVER { return Ok(ResolvedType::NEVER); }
                    let Expr::Binary {op,span,..}=expr else {unreachable!()};
                    return self.check_binary_op(&left_ty, *op, &right_ty, *span);
                }
                Expr::Unary { op: UnOp::Neg | UnOp::BitNot, expr: operand, span } => {
                    let ty = self.check_expected_expr(operand, expected)?;
                    if ty == ResolvedType::NEVER { return Ok(ty); }
                    let Expr::Unary{op,..}=expr else {unreachable!()};
                    return self.check_unary_op(*op, &ty, *span);
                }
                _ => {}
            }
        }
        // Propagate context into aggregate elements and branch values.
        match (expr, expected) {
            (Expr::Match { expr: value, arms, span }, _) => {
                self.check_owned_match(value)?;
                return self.check_match(value, arms, *span, Some(expected));
            }
            (Expr::ArrayRepeat {value,count,span},ResolvedType::Array {elem,size}) => {
                let result=self.check_array_repeat(value,count,*span,Some(elem))?;
                if result==ResolvedType::NEVER{return Ok(result);}
                let ResolvedType::Array {size:actual,..}=&result else{unreachable!()};
                if actual!=size{return Err(Error::TypeMismatch{expected:format!("array of length {size}"),got:format!("array of length {actual}"),span:*span});}
                return Ok(result);
            }
            (Expr::Array { elements, span }, ResolvedType::Array { elem, size }) => {
                if elements.len() != *size {
                    return Err(Error::TypeMismatch { expected: format!("array of length {}", size), got: format!("array of length {}", elements.len()), span: *span });
                }
                let mut diverges=false;for value in elements { diverges |= self.check_expected_expr(value, elem)? == ResolvedType::NEVER; }
                return Ok(if diverges {ResolvedType::NEVER}else{expected.clone()});
            }
            (Expr::Tuple { elements, .. }, ResolvedType::Tuple(types)) if elements.len() == types.len() => {
                let mut diverges=false;for (value, ty) in elements.iter().zip(types) { diverges |= self.check_expected_expr(value, ty)? == ResolvedType::NEVER; }
                return Ok(if diverges {ResolvedType::NEVER}else{expected.clone()});
            }
            (Expr::If { cond, then_block, else_block, .. }, _) => {
                return self.check_if(cond, then_block, else_block.as_ref(), Some(expected));
            }
            (Expr::Block(block), _) | (Expr::Unsafe { body: block, .. }, _) => {
                self.symbols.enter_scope();
                let unsafe_block=matches!(expr,Expr::Unsafe {..});
                if unsafe_block {self.unsafe_depth+=1;}
                let result = self.check_value_block(block, expected);
                if unsafe_block {self.unsafe_depth-=1;}
                self.symbols.exit_scope();
                return result;
            }
            _ => {}
        }
        let got = self.check_expr(expr)?;
        if Self::literal_fits(expr, expected) { return Ok(expected.clone()); }
        self.require_type(expected, &got, expr.span())?;
        Ok(got)
    }

    fn check_match(&mut self, expr: &Expr, arms: &[MatchArm], span: Span, expected: Option<&ResolvedType>) -> Result<ResolvedType> {
        let scrutinee = self.check_expr(expr)?;
        if self.facts.owned_success(&scrutinee).is_some() && arms.iter().any(|arm| arm.guard.is_some()) {
            return Err(Error::semantic_expected("E2405", "unguarded arms when moving an owned Option or Result", span));
        }
        let mut result = ResolvedType::NEVER;
        let mut first_value: Option<&Expr> = None;
        for arm in arms {
            self.symbols.enter_scope();
            let arm_result = (|| {
                self.bind_pattern(&arm.pattern, &scrutinee)?;
                if let Some(guard) = &arm.guard { self.check_expected_expr(guard, &ResolvedType::BOOL)?; }
                if let Some(expected) = expected { self.check_expected_expr(&arm.body, expected) }
                else { self.check_expr(&arm.body) }
            })();
            self.symbols.exit_scope();
            let arm_ty = arm_result?;
            if arm_ty == ResolvedType::NEVER { continue; }
            if result == ResolvedType::NEVER {
                result = arm_ty;
                first_value = Some(&arm.body);
            } else {
                let (left, right) = self.common_operand_types(first_value.unwrap(), result, &arm.body, arm_ty);
                self.require_type(&left, &right, arm.span)?;
                result = left;
            }
        }
        if scrutinee != ResolvedType::NEVER {
            self.check_coverage(&scrutinee, arms, span)?;
        }
        Ok(result)
    }

    fn check_branch(&mut self, body: &Block, reachable: bool, expected: Option<&ResolvedType>) -> Result<ResolvedType> {
        let saved = (!reachable).then(|| self.loop_breaks.clone());
        self.symbols.enter_scope();
        // Check names, types and explicit tails even off the live path, but
        // a missing value or a break on that path cannot cause fallthrough.
        let tail = body.stmts.iter().rev().find(|s| !matches!(s, Stmt::Empty { .. }));
        let result = match expected {
            Some(ty) if reachable || matches!(tail, Some(Stmt::Expr(_))) => self.check_value_block(body, ty),
            _ => self.check_block(body),
        };
        self.symbols.exit_scope();
        if let Some(saved) = saved { self.loop_breaks = saved; }
        result
    }

    fn check_if(&mut self, cond: &Expr, yes: &Block, no: Option<&Block>, expected: Option<&ResolvedType>) -> Result<ResolvedType> {
        let condition = self.check_expected_expr(cond, &ResolvedType::BOOL)?;
        if condition == ResolvedType::NEVER {
            self.check_branch(yes, false, None)?;
            if let Some(other) = no { self.check_branch(other, false, None)?; }
            return Ok(condition);
        }
        let fixed = literal_branch(cond);
        let infer = if no.is_some() || fixed == Some(true) { expected } else { None };
        let a = self.check_branch(yes, fixed != Some(false), infer)?;
        let b = if let Some(body) = no {
            let b = self.check_branch(body, fixed != Some(true), expected)?;
            if a != ResolvedType::NEVER && b != ResolvedType::NEVER &&
                !(fixed == Some(true) && b == ResolvedType::UNIT) &&
                !(fixed == Some(false) && a == ResolvedType::UNIT) {
                self.require_type(&a, &b, body.span)?;
            }
            b
        } else { ResolvedType::UNIT };
        let result = match fixed {
            Some(true) => a,
            Some(false) => b,
            None if no.is_none() || a == ResolvedType::NEVER => b,
            None => a,
        };
        if let Some(ty) = expected { self.require_type(ty, &result, yes.span)?; }
        Ok(result)
    }

    fn check_value_block(&mut self, body: &Block, expected: &ResolvedType) -> Result<ResolvedType> {
        if *expected == ResolvedType::UNIT {
            let got = self.check_block(body)?;
            self.require_type(expected, &got, body.span)?; Ok(got)
        } else { self.check_function_body(body, expected) }
    }

    fn check_function_body(&mut self, body: &Block, expected: &ResolvedType) -> Result<ResolvedType> {
        let last = body.stmts.iter().rposition(|stmt| !matches!(stmt, Stmt::Empty { .. }));
        let mut diverges = false;
        let mut last_ty = ResolvedType::UNIT;
        for (index, stmt) in body.stmts.iter().enumerate() {
            let saved = self.loop_breaks.clone();
            let was_diverging = diverges;
            let ty = if !diverges && Some(index) == last && *expected != ResolvedType::UNIT {
                if let Stmt::Expr(expr) = stmt { self.check_expected_expr(expr, expected)? }
                else { self.check_stmt(stmt)? }
            } else { self.check_stmt(stmt)? };
            if was_diverging { self.loop_breaks = saved; }
            if ty == ResolvedType::NEVER { diverges = true; }
            if Some(index) == last { last_ty = ty; }
        }
        if !diverges && *expected != ResolvedType::UNIT {
            self.require_type(expected, &last_ty, body.span)?;
        }
        Ok(if diverges { ResolvedType::NEVER } else { last_ty })
    }

    fn check_loop_body(&mut self, body: &Block) -> Result<bool> {
        self.symbols.enter_scope();
        self.loop_depth += 1;
        self.loop_breaks.push(false);
        let result = self.check_block(body);
        let has_break = self.loop_breaks.pop().unwrap_or(false);
        self.loop_depth -= 1;
        self.symbols.exit_scope();
        result.map(|_| has_break)
    }

    /// Storage qualifiers survive projections/reborrows. Reading a place removes
    /// only its outer qualifier; pointer-valued fields retain their pointee type.
    fn check_place_type(&mut self, expr: &Expr) -> Result<ResolvedType> {
        let ty = self.check_place_type_inner(expr)?;
        self.remember_place(expr, &ty);
        Ok(ty)
    }

    fn check_place_type_inner(&mut self, expr: &Expr) -> Result<ResolvedType> {
        match expr {
            Expr::Deref { expr, span } => match self.check_expr(expr)? {
                ResolvedType::Pointer(inner) | ResolvedType::Reference { inner, .. } => Ok(self.refresh_nominal_type(*inner)),
                ty if ty == ResolvedType::NEVER => Ok(ty),
                _ => Err(Error::CannotDeref { span: *span }),
            },
            Expr::Index { expr, index, span } => {
                let mut base = self.check_place_type(expr)?;
                let index_ty = self.check_expr(index)?;
                if base == ResolvedType::NEVER || index_ty == ResolvedType::NEVER { return Ok(ResolvedType::NEVER); }
                if !Self::is_integer(&index_ty) { return Err(Error::TypeMismatch { expected: "integer".into(), got: self.diagnostic_type(&index_ty), span: index.span() }); }
                // References borrow their collection; raw pointers retain
                // pointer arithmetic semantics (a pointer to an array indexes
                // whole arrays, whereas a reference indexes array elements).
                while let ResolvedType::Reference { inner, .. } = base.unqualified() {
                    base = (**inner).clone();
                }
                match base.unqualified() {
                    ResolvedType::Array { elem, .. } | ResolvedType::Slice(elem) => Ok(self.refresh_nominal_type(if matches!(base, ResolvedType::Volatile(_)) { ResolvedType::Volatile(elem.clone()) } else { (**elem).clone() })),
                    ResolvedType::Pointer(elem) => Ok(self.refresh_nominal_type((**elem).clone())),
                    _ => Err(Error::NotIndexable { span: *span }),
                }
            }
            Expr::Field { expr, field, span } => {
                let mut base = self.check_place_type(expr)?;
                if base == ResolvedType::NEVER { return Ok(base); }
                loop {
                    match base.unqualified() {
                        ResolvedType::Pointer(inner) | ResolvedType::Reference { inner, .. } => base = (**inner).clone(),
                        _ => break,
                    }
                }
                let owned_payload = matches!(base.unqualified(), ResolvedType::Owned(_));
                if let ResolvedType::Owned(inner) = base.unqualified() { base = (**inner).clone(); }
                let volatile = matches!(base, ResolvedType::Volatile(_));
                if let ResolvedType::Tuple(elements) = base.unqualified() {
                    let ty = field.name.parse::<usize>().ok().and_then(|index| elements.get(index)).cloned()
                        .ok_or_else(|| Error::Semantic { code: "E2102", span: field.span,
                            message: format!("tuple field '{}' is out of range; tuple has {} elements", field.name, elements.len()) })?;
                    return Ok(self.refresh_nominal_type(if volatile { ResolvedType::Volatile(Box::new(ty)) } else { ty }));
                }
                let ResolvedType::Struct { name, fields } = base.unqualified() else { return Err(Error::NotAStruct { span: *span }); };
                if self.facts.unions.contains(name) && self.unsafe_depth == 0 { return Err(Error::semantic_expected("E2401","unsafe block for union field access", *span)); }
                let fields = match self.symbols.scopes[0].symbols.get(name) { Some(Symbol { kind: SymbolKind::Struct { fields, .. }, .. }) => fields, _ => fields };
                let ty = fields.iter().find(|(name, _)| *name == field.name).map(|(_, ty)| ty.clone())
                    .ok_or_else(|| Error::UnknownField { field: field.name.clone(), span: field.span })?;
                if owned_payload && self.unsafe_depth == 0 && self.owner_field_has_pointer(&ty) {
                    return Err(Error::semantic_expected("E2405", "unsafe block to expose an owned resource's raw pointer field", field.span));
                }
                Ok(self.refresh_nominal_type(if volatile { ResolvedType::Volatile(Box::new(ty)) } else { ty }))
            }
            _ => self.check_expr(expr),
        }
    }

    fn check_assignable(&mut self, expr: &Expr) -> Result<()> {
        match expr {
            Expr::Ident(ident) => {
                if self.symbols.lookup(&ident.name).is_some_and(|symbol| symbol.mutable || (matches!(symbol.kind, SymbolKind::Variable) && !self.constant_defs.contains_key(&ident.name))) { return Ok(()); }
                Err(Error::Expected(format!("mutable binding for '{}'", ident.name), ident.span))
            }
            Expr::Deref { expr: pointer, span } => match self.check_expr(pointer)? {
                ResolvedType::Pointer(_) | ResolvedType::Reference { mutable: true, .. } => Ok(()),
                _ => Err(Error::Expected("mutable reference or raw pointer".into(), *span)),
            },
            Expr::Field { expr: base, .. } | Expr::Index { expr: base, .. } => {
                let base_type=self.check_expr(base)?;
                let mut payload=&base_type;
                while let ResolvedType::Reference{inner,..}=payload {payload=inner;}
                if matches!(payload,ResolvedType::Owned(_)) && self.unsafe_depth==0 {
                    return Err(Error::semantic_expected("E2405","unsafe block to mutate an owned resource's raw payload",expr.span()));
                }
                match base_type {
                    ResolvedType::Pointer(_) | ResolvedType::Reference { mutable: true, .. } => Ok(()),
                    ResolvedType::Reference { mutable: false, .. } => Err(Error::Expected("mutable reference".into(), expr.span())),
                    _ => self.check_assignable(base),
                }
            }
            _ => Err(Error::Expected("assignable place".into(), expr.span())),
        }
    }

    fn check_binary_op(&self, left: &ResolvedType, op: BinOp, right: &ResolvedType, span: Span) -> Result<ResolvedType> {
        // Raw pointer arithmetic advances by pointee elements, like ptr.add().
        if matches!(left, ResolvedType::Pointer(_)) && Self::is_integer(right)
            && matches!(op, BinOp::Add | BinOp::Sub) {
            return Ok(left.clone());
        }
        let compatible = self.types_compatible(left, right);
        if let ResolvedType::Vector(element, _) = left {
            let floating = matches!(element.as_ref(), ResolvedType::Primitive(p) if p.is_float());
            if compatible && (matches!(op, BinOp::Add | BinOp::Sub | BinOp::Mul) || (op == BinOp::Div && floating)) {
                return Ok(left.clone());
            }
            return Err(Error::semantic_expected("E2100", "matching vector arithmetic operands; use SIMD comparison functions for integer lane masks", span));
        }
        let valid = match op {
            BinOp::And | BinOp::Or => *left == ResolvedType::BOOL && *right == ResolvedType::BOOL,
            BinOp::Eq | BinOp::Ne => compatible && (Self::is_numeric(left) || matches!(left, ResolvedType::Pointer(_) | ResolvedType::Enum { .. }) || *left == ResolvedType::BOOL),
            BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => compatible && Self::is_numeric(left),
            BinOp::BitAnd | BinOp::BitOr | BinOp::BitXor | BinOp::Shl | BinOp::Shr | BinOp::Mod => compatible && Self::is_integer(left),
            BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div => compatible && Self::is_numeric(left),
            _ => false,
        };
        if !valid {
            return Err(Error::TypeMismatch { expected: format!("valid operands for {:?}", op), got: format!("{} and {}", self.diagnostic_type(left), self.diagnostic_type(right)), span });
        }
        if matches!(op, BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge | BinOp::And | BinOp::Or) {
            Ok(ResolvedType::BOOL)
        } else { Ok(left.clone()) }
    }

    fn check_unary_op(&self, op: UnOp, ty: &ResolvedType, span: Span) -> Result<ResolvedType> {
        let valid = match op {
            UnOp::Neg => Self::is_numeric(ty),
            UnOp::Not => *ty == ResolvedType::BOOL,
            UnOp::BitNot => Self::is_integer(ty),
        };
        if !valid { return Err(Error::TypeMismatch { expected: format!("valid operand for {:?}", op), got: self.diagnostic_type(ty), span }); }
        Ok(ty.clone())
    }

    /// Substitute generic type parameters with actual types
    fn substitute_type(&self, ty: &ResolvedType, substitutions: &HashMap<String, ResolvedType>) -> ResolvedType {
        match ty {
            ResolvedType::GenericParam(name) => {
                substitutions.get(name).cloned().unwrap_or_else(|| ty.clone())
            }
            ResolvedType::Pointer(inner) => {
                ResolvedType::Pointer(Box::new(self.substitute_type(inner, substitutions)))
            }
            ResolvedType::Reference { mutable, inner } => {
                ResolvedType::Reference {
                    mutable: *mutable,
                    inner: Box::new(self.substitute_type(inner, substitutions)),
                }
            }
            ResolvedType::Array { elem, size } => {
                ResolvedType::Array {
                    elem: Box::new(self.substitute_type(elem, substitutions)),
                    size: *size,
                }
            }
            ResolvedType::Slice(inner) => {
                ResolvedType::Slice(Box::new(self.substitute_type(inner, substitutions)))
            }
            ResolvedType::Tuple(types) => {
                ResolvedType::Tuple(types.iter().map(|t| self.substitute_type(t, substitutions)).collect())
            }
            ResolvedType::Function { params, ret } => {
                ResolvedType::Function {
                    params: params.iter().map(|p| self.substitute_type(p, substitutions)).collect(),
                    ret: Box::new(self.substitute_type(ret, substitutions)),
                }
            }
            // Other types pass through unchanged
            _ => ty.clone(),
        }
    }

    /// Resolve an AST type to a ResolvedType
    fn resolve_type(&self, ty: &Type) -> Result<ResolvedType> {
        let resolved = self.resolve_type_inner(ty)?;
        self.validate_owned_shape(&resolved, true, ty.span())?;
        Ok(resolved)
    }
    fn resolve_type_inner(&self, ty: &Type) -> Result<ResolvedType> {
        match ty {
            Type::Named(name, span) => {
                if let Some(ty) = ResolvedType::core_builtin(name, self.facts.pointer_width) {
                    return Ok(ty);
                }
                if let Some(symbol) = self.symbols.lookup(name) {
                    match &symbol.kind {
                        SymbolKind::TypeParam => return Ok(ResolvedType::GenericParam(name.clone())),
                        SymbolKind::TypeAlias { target } => return Ok(self.refresh_nominal_type(target.clone())),
                        SymbolKind::Struct { .. } | SymbolKind::Enum { .. } => return Ok(self.refresh_nominal_type(symbol.ty.clone())),
                        _ => {}
                    }
                }
                if let Some(alias) = self.type_aliases.get(name) { return self.resolve_type(alias); }
                self.declared_types.get(name).cloned().ok_or_else(|| Error::UndefinedType { name: name.clone(), span: *span })
            }
            Type::Pointer(inner, _) => {
                Ok(ResolvedType::Pointer(Box::new(self.resolve_type(inner)?)))
            }
            Type::Ref { mutable, inner, .. } => {
                Ok(ResolvedType::Reference {
                    mutable: *mutable,
                    inner: Box::new(self.resolve_type(inner)?),
                })
            }
            Type::Array { elem, size, .. } => {
                Ok(ResolvedType::Array {
                    elem: Box::new(self.resolve_type(elem)?),
                    size: *size,
                })
            }
            Type::ArrayExpr {span,..} => Err(Error::semantic_expected("E2500","a concrete array length after specialization",*span)),
            Type::Slice(_, span) => Err(Error::semantic_expected("E2406",
                "a sized type; use [T; N] or an explicit pointer and length for a dynamic view", *span)),
            Type::Tuple(types, _) => {
                let resolved: Vec<ResolvedType> = types.iter()
                    .map(|t| self.resolve_type(t))
                    .collect::<Result<Vec<_>>>()?;
                Ok(ResolvedType::Tuple(resolved))
            }
            Type::Generic(name, args, span) => {
                self.resolve_type(&Type::Named(name.clone(), *span))?;
                let resolved_args: Vec<ResolvedType> = args.iter()
                    .map(|arg| self.resolve_type(arg))
                    .collect::<Result<Vec<_>>>()?;
                Ok(ResolvedType::Generic(name.clone(), resolved_args))
            }
            Type::GenericWithArgs { name, args, span } => {
                self.resolve_type(&Type::Named(name.clone(), *span))?;
                // Separate type args and const args
                let mut type_args = Vec::new();
                let mut const_args = Vec::new();

                for arg in args {
                    match arg {
                        crate::frontend::ast::GenericArg::Type(ty) => {
                            type_args.push(self.resolve_type(ty)?);
                        }
                        crate::frontend::ast::GenericArg::Const(expr) => {
                            const_args.push(self.eval_const_expr(expr)?);
                        }
                    }
                }

                // If no const args, use regular Generic
                if const_args.is_empty() {
                    Ok(ResolvedType::Generic(name.clone(), type_args))
                } else {
                    Ok(ResolvedType::GenericWithConsts {
                        name: name.clone(),
                        type_args,
                        const_args,
                    })
                }
            }
            Type::Function { span, .. } => Err(Error::function_pointer_type(*span)),
            Type::Unit(_) => Ok(ResolvedType::unit()),
            Type::Never(_) => Ok(ResolvedType::never()),
            Type::Dyn(_,span) => Err(Error::semantic_expected("E2407","dynamic interface lowering before semantic analysis",*span)),
            Type::Infer(span) => Err(Error::Expected("concrete type annotation. Use '_' for a local closure or async value".into(), *span)),
            // Ownership identity survives resolution; flow checks actual transfers.
            Type::Owned { inner, ownership, span } => self.resolve_owned_type(inner, *ownership, *span),
            // Volatile type (Phase 8) - resolve inner type, volatile semantics handled at IR level
            Type::Volatile(inner, _) => {
                Ok(ResolvedType::Pointer(Box::new(ResolvedType::Volatile(Box::new(self.resolve_type(inner)?)))))
            }
        }
    }

    /// Evaluate a const expression to a ConstValue
    fn eval_const_expr(&self, expr: &Expr) -> Result<ConstValue> {
        match expr {
            Expr::Literal(lit) => {
                match lit {
                    Literal::Int(n, span) => i64::try_from(*n).map(ConstValue::Int).map_err(|_| Error::Expected("const generic integer within i64 range".into(), *span)),
                    Literal::Bool(b, _) => Ok(ConstValue::Bool(*b)),
                    _ => Err(Error::TypeMismatch {
                        expected: "integer or boolean constant".to_string(),
                        got: format!("{:?}", lit),
                        span: lit.span(),
                    }),
                }
            }
            Expr::Ident(ident) => {
                // Check if it's a const parameter
                if let Some(sym) = self.symbols.lookup(&ident.name) {
                    if let SymbolKind::ConstParam { .. } = &sym.kind {
                        Ok(ConstValue::Param(ident.name.clone()))
                    } else {
                        Err(Error::TypeMismatch {
                            expected: "const parameter".to_string(),
                            got: format!("{:?}", sym.kind),
                            span: ident.span,
                        })
                    }
                } else {
                    // Assume it's a const parameter reference
                    Ok(ConstValue::Param(ident.name.clone()))
                }
            }
            Expr::Binary { op, left, right, .. } => {
                let lhs = self.eval_const_expr(left)?;
                let rhs = self.eval_const_expr(right)?;
                let const_op = match op {
                    BinOp::Add => ConstBinOp::Add,
                    BinOp::Sub => ConstBinOp::Sub,
                    BinOp::Mul => ConstBinOp::Mul,
                    BinOp::Div => ConstBinOp::Div,
                    BinOp::Mod => ConstBinOp::Mod,
                    _ => return Err(Error::TypeMismatch {
                        expected: "arithmetic operator".to_string(),
                        got: format!("{:?}", op),
                        span: expr.span(),
                    }),
                };
                Ok(ConstValue::BinOp {
                    op: const_op,
                    lhs: Box::new(lhs),
                    rhs: Box::new(rhs),
                })
            }
            _ => Err(Error::TypeMismatch {
                expected: "const expression".to_string(),
                got: format!("{:?}", expr),
                span: expr.span(),
            }),
        }
    }

    /// Check if two types are compatible (Strict Type System: no implicit conversions)
    fn types_compatible(&self, expected: &ResolvedType, got: &ResolvedType) -> bool {
        if *got == ResolvedType::NEVER { return true; }
        // Unknown types remain limited to unresolved generic/method paths.
        if matches!(expected, ResolvedType::Unknown) || matches!(got, ResolvedType::Unknown) {
            return true;
        }
        
        // Strict equality - no implicit conversions between numeric types
        match (expected, got) {
            (ResolvedType::Primitive(a), ResolvedType::Primitive(b)) => a == b,
            (ResolvedType::Pointer(a), ResolvedType::Pointer(b)) => self.types_compatible(a, b),
            (ResolvedType::Volatile(a), ResolvedType::Volatile(b)) => self.types_compatible(a, b),
            (ResolvedType::Owned(a), ResolvedType::Owned(b)) => Self::types_identical(a,b),
            (ResolvedType::Reference { mutable: ma, inner: ia, .. }, 
             ResolvedType::Reference { mutable: mb, inner: ib, .. }) => {
                // Mutable reference can be used where immutable is expected
                (!*ma || *mb) && self.types_compatible(ia, ib)
            }
            (ResolvedType::Array { elem: ea, size: sa, .. },
             ResolvedType::Array { elem: eb, size: sb, .. }) => {
                sa == sb && self.types_compatible(ea, eb)
            }
            (ResolvedType::Tuple(a), ResolvedType::Tuple(b)) => {
                a.len() == b.len() && a.iter().zip(b.iter()).all(|(x, y)| self.types_compatible(x, y))
            }
            (ResolvedType::Struct { name: na, .. }, ResolvedType::Struct { name: nb, .. }) => na == nb,
            (a, b) => a == b,
        }
    }
}

impl Default for SemanticAnalyzer {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::frontend::lexer::Lexer;
    use crate::frontend::parser::Parser;

    fn analyze(source: &str) -> Result<()> {
        let lexer = Lexer::new(source, 0);
        let mut parser = Parser::new(lexer);
        let program = parser.parse_program()?;
        let mut analyzer = SemanticAnalyzer::new();
        analyzer.analyze(&program)
    }

    #[test]
    fn foreign_variadic_tail_requires_scalar_or_pointer_values() {
        let enumeration = include_str!("../../tests/regressions/bootstrap/invalid_variadic_enum.aeth");
        assert!(matches!(analyze(enumeration), Err(Error::Semantic { code: "E2407", .. })));
        let declarations = r#"extern "C" {fn consume(n:i32, ...)->i32;} struct Pair{x:i32,y:i32}"#;
        for argument in ["p", "[7;3]", "()"] {
            let source = format!("{declarations} fn main()->i32{{let p:Pair=Pair{{x:1,y:2}};consume(0,{argument})}}");
            assert!(matches!(analyze(&source), Err(Error::Semantic { code: "E2407", .. })), "{argument}");
        }
        analyze(&format!("{declarations} fn main()->i32{{let p:Pair=Pair{{x:1,y:2}};consume(0,&p,true,7 as u8,1.5 as f32)}}")).unwrap();
    }

    #[test]
    fn static_c_abi_definitions_validate_kind_type_and_mutability() {
        for (declaration, definition) in [
            ("extern \"C\" { static mut ABI:i64; }", "#[no_mangle] static mut ABI:i32=1;"),
            ("extern \"C\" { static mut ABI:i64; }", "#[no_mangle] static ABI:i64=1;"),
            ("extern \"C\" { fn ABI(); }", "#[no_mangle] static mut ABI:i64=1;"),
            ("extern \"C\" { static mut ABI:i64; }", "#[no_mangle] fn ABI() {}"),
        ] {
            for source in [format!("{declaration} {definition}"), format!("{definition} {declaration}")] {
                let error = analyze(&source).unwrap_err();
                assert!(error.to_string().contains("conflicting foreign declarations or definition"), "{error}");
            }
        }
        assert!(analyze("#[no_mangle] static mut ABI:i64=1; #[no_mangle] static mut ABI:i64=2;").is_err());
        for source in ["#[volatile] static mut ABI:i64=1;", "@volatile static mut ABI:i64=1;"] {
            let error = analyze(source).unwrap_err();
            let Error::Semantic { code, message, span } = error else {
                panic!("expected a static ABI diagnostic, got {error}");
            };
            assert_eq!(code, "E2202");
            assert_eq!(&source[span.start..span.end], "volatile");
            assert_eq!(message, "static definitions only accept #[no_mangle], found function attribute 'volatile'");
        }
    }

    #[test]
    fn unresolved_imports_never_create_placeholder_symbols() {
        for source in ["use span::Span; fn main() {}", "use nonexistent::*; fn main() {}"] {
            let error = analyze(source).unwrap_err();
            assert!(matches!(error, Error::Semantic { code: "E2000", .. }));
            assert!(error.to_string().contains("unresolved import"));
        }
    }

    #[test]
    fn recursive_nominal_projections_and_reference_casts_share_identity() {
        let declarations = "struct Children { data: *Node, len: u64 } struct Node { number: i32, children: Children } type Alias = Node;";
        analyze(&format!("{declarations} fn child(node: *Node) -> *Alias {{ &node.children.data[0] as *Alias }} fn number(node: *Node) -> i32 {{ node.children.data[0].number }}")).unwrap();
        let bad = format!("{declarations} struct Other {{ number: i32, children: Children }} fn bad(node: *Node) -> *Other {{ &node.children.data[0] as *Other }}");
        assert!(matches!(analyze(&bad), Err(Error::TypeMismatch { .. })));
        let missing = format!("{declarations} fn bad(node: *Node) -> i32 {{ node.children.data[0].missing }}");
        assert!(matches!(analyze(&missing), Err(Error::UnknownField { .. })));
        let mutable = format!("{declarations} fn bad(node: *Node) {{ let value: &mut Node = &node.children.data[0]; }}");
        assert!(matches!(analyze(&mutable), Err(Error::TypeMismatch { .. })));
    }

    #[test]
    fn nominal_fields_are_shared_across_repeated_pointers_and_expr_facts() {
        // A linear declaration graph with two pointers per node. Deep-copying
        // layouts on every type occurrence expands this graph exponentially.
        let mut source = String::from("struct Leaf { value:i32 }\n");
        let mut prev = "Leaf".to_string();
        for n in 0..18 {
            source.push_str(&format!("struct P{n} {{ left:*{prev}, right:*{prev} }}\n"));
            prev = format!("P{n}");
        }
        source.push_str("fn pick(p:*P17)->*P16 { p.left }");
        let program = Parser::new(Lexer::new(&source, 0)).parse_program().unwrap();
        let mut sem = SemanticAnalyzer::new();
        sem.analyze(&program).unwrap();
        let outer = sem.symbols.lookup("P17").unwrap();
        let ResolvedType::Struct { fields, .. } = &outer.ty else { panic!() };
        let SymbolKind::Struct { fields: decl, .. } = &outer.kind else { panic!() };
        assert!(std::sync::Arc::ptr_eq(fields, decl));
        fn layout(ty: &ResolvedType) -> &StructFields {
            let ResolvedType::Pointer(p) = ty else { panic!() };
            let ResolvedType::Struct { fields, .. } = p.as_ref() else { panic!() };
            fields
        }
        assert!(std::sync::Arc::ptr_eq(layout(&fields[0].1), layout(&fields[1].1)));
        let shared = fields.clone();
        let fields = &shared;
        let facts = sem.into_facts();
        let (params, ret) = &facts.signatures["pick"];
        assert!(std::sync::Arc::ptr_eq(layout(&params[0]), fields));
        assert!(std::sync::Arc::ptr_eq(layout(ret), layout(&fields[0].1)));
        assert!(facts.expr_types.values().any(|ty| matches!(ty,
            ResolvedType::Pointer(p) if matches!(p.as_ref(),
                ResolvedType::Struct { fields: inner, .. } if std::sync::Arc::ptr_eq(inner, fields)))));
    }

    #[test]
    fn exact_type_identity_ignores_nominal_snapshots_but_retains_wrappers() {
        let forward = ResolvedType::Struct { name: "Node".into(), fields: StructFields::default() };
        let complete = ResolvedType::Struct { name: "Node".into(), fields: vec![("number".into(), ResolvedType::I32)].into() };
        let reference = |ty, mutable| ResolvedType::Reference { mutable, inner: Box::new(ty) };
        let array = |ty| ResolvedType::Array { elem: Box::new(ty), size: 2 };
        assert!(SemanticAnalyzer::types_identical(&reference(array(forward.clone()), false), &reference(array(complete.clone()), false)));
        assert!(!SemanticAnalyzer::types_identical(&reference(forward.clone(), false), &reference(complete.clone(), true)));
        assert!(!SemanticAnalyzer::types_identical(&ResolvedType::Pointer(Box::new(forward.clone())), &ResolvedType::Pointer(Box::new(ResolvedType::Volatile(Box::new(complete.clone()))))));
        assert!(!SemanticAnalyzer::types_identical(&forward, &ResolvedType::Struct { name: "Other".into(), fields: vec![("number".into(), ResolvedType::I32)].into() }));
    }

    #[test]
    fn c_abi_declaration_and_unique_body_share_a_signature_in_either_order() {
        let declaration = r#"extern "C" { fn callback(input: i32) -> i32; }"#;
        let definition = "#[no_mangle] fn callback(value: i32) -> i32 { value + 1 }";
        for source in [format!("{declaration} {definition}"), format!("{definition} {declaration}")] {
            analyze(&format!("{source} fn main() -> i32 {{ callback(1) - 2 }}")).unwrap();
        }
        for definition in [
            "#[no_mangle] fn callback(value: i64) -> i32 { 1 }",
            "#[no_mangle] fn callback(value: i32) -> i64 { 1 }",
            "#[no_mangle] fn callback() -> i32 { 1 }",
        ] {
            for source in [format!("{declaration} {definition}"), format!("{definition} {declaration}")] {
                assert!(matches!(analyze(&source), Err(Error::Semantic { code: "E2202", .. })), "{source}");
            }
        }
        assert!(matches!(analyze(&format!("{declaration} {definition} {definition}")), Err(Error::DuplicateDefinition { .. })));
    }

    #[test]
    fn character_scalar_casts_are_explicit_and_one_way() {
        assert!(analyze(r#"const CODE: u32 = '\u{10ffff}' as u32;
            const LOW: i8 = '\u{10ffff}' as i8;
            fn code(c: char) -> u32 { c as u32 }
            fn main() -> i32 { code('\x1b') as i32 }"#).is_ok());
        for source in ["fn main() { let c: char = 65 as char; }",
            "const BAD: char = 55296 as char; fn main() {}",
            "fn main() { let n: u32 = 'A'; }"] {
            assert!(analyze(source).is_err(), "{source}");
        }
    }

    #[test]
    fn test_simple_function() {
        let result = analyze("fn main() {}");
        assert!(result.is_ok());
    }

    #[test]
    fn test_variable_definition() {
        // P5.1: AetherLang requires explicit type annotations
        let result = analyze("fn main() { let x: i32 = 42 }");
        assert!(result.is_ok());
    }

    #[test]
    fn test_undefined_variable() {
        let result = analyze("fn main() { return y }");
        assert!(result.is_err());
    }
    fn accepts(source: &str) {
        assert!(analyze(source).is_ok(), "unexpected rejection: {:?}\n{}", analyze(source), source);
    }

    fn rejects(source: &str) {
        assert!(analyze(source).is_err(), "unexpected acceptance: {}", source);
    }

    #[test]
    fn calls_check_parameter_types_and_variadic_prefix() {
        accepts("fn id(x: i32) -> i32 { x } fn main() { id(12); }");
        rejects("fn id(x: i32) -> i32 { x } fn main() { id(true); }");
        accepts("extern \"C\" { fn log(fmt: *u8, ...) -> i32; } fn main() { log(\"x\", 1, true); }");
        rejects("extern \"C\" { fn log(fmt: *u8, ...) -> i32; } fn main() { log(); }");
        rejects("extern \"C\" { fn log(fmt: *u8, ...) -> i32; } fn main() { log(true); }");
        rejects("extern \"C\" { fn printf(x: i32); } fn main() { printf(1, 2); }");
        rejects("extern \"C\" { fn log(fmt: *u8, ...) -> i32; } fn main() { log(\"x\", missing); }");
    }

    #[test]
    fn return_values_and_fallthrough_follow_function_signature() {
        accepts("fn f() -> i32 { return 7; }");
        accepts("fn f() -> i32 { 1 + 2 }");
        accepts("fn f(b: bool) -> i32 { if b { return 1; } else { return 2; } }");
        accepts("fn f(b: bool) -> i32 { if b { 1 } else { 2 } }");
        accepts("fn f() -> i32 { loop {} }");
        rejects("fn f() -> i32 { return true; }");
        rejects("fn f() -> i32 { return; }");
        rejects("fn f() { return 1; }");
        rejects("fn f() { return { 1 }; }");
        rejects("fn f() { return if true { 1 } else { 2 }; }");
        rejects("fn f() -> i32 { 1; }");
        rejects("fn f() -> i32 { let x: i32 = 1; }");
        rejects("fn f(b: bool) -> i32 { if b { return 1; } }");
        rejects("fn f() -> i32 { loop { break; } }");
    }

    #[test]
    fn integer_literals_adopt_context_without_narrowing_variables() {
        accepts("fn f() { let x: u8 = 255; let y: i8 = -128; let z: usize = 3; }");
        accepts("fn f() { let x: i32 = 1 + 2; let y: i32 = x + 4; let z: i32 = 4 + x; }");
        rejects("fn f() { let x: u8 = 256; }");
        rejects("fn f() { let x: u8 = -1; }");
        rejects("fn f() { let x: i8 = -129; }");
        rejects("fn f() { let x: i64 = 1; let y: i32 = x; }");
        rejects("fn f() { let x: i32 = 1; let y: u32 = x; }");
        accepts("fn f() { let x: i64 = 1; let y: i32 = x as i32; }");
    }

    #[test]
    fn full_width_literals_have_context_before_defaulting_or_lowering() {
        for source in [
            "fn f()->i64{-9223372036854775808}",
            "fn f()->u64{18446744073709551615}",
            "fn f()->u64{18446744073709551615/3}",
            "fn f()->u64{18446744073709551615+1}",
            "fn f(x:u64)->bool{18446744073709551615==x && x>=9223372036854775808}",
            "fn f()->u64{18446744073709551615 as u64}",
            "fn f()->*u8{18446744073709551615 as *u8}",
            "fn f()->u64{(-(-9223372036854775808)) as u64}",
            "fn f(x:u64)->i32{match x {18446744073709551615=>1,_=>0}}",
            "fn f(x:i64)->i32{match x {-9223372036854775808=>1,_=>0}}",
        ] { accepts(source); }
        for source in [
            "fn f(){18446744073709551615;}",
            "fn f()->i64{9223372036854775808}",
            "fn f()->i64{-9223372036854775809}",
            "fn f()->u64{-1}",
            "fn f()->u32{4294967296}",
            "fn f(x:i64)->bool{x==18446744073709551615}",
            "fn f()->u8{18446744073709551615 as u8}",
        ] { rejects(source); }
        let source="const MIN:i64=-9223372036854775808;const MAX:u64=18446744073709551615;const Q:u64=18446744073709551615/3;const EQ:bool=18446744073709551615==MAX;const LOW:u8=(18446744073709551615 as u64) as u8;";
        let program=Parser::new(Lexer::new(source,0)).parse_program().unwrap();
        let mut analyzer=SemanticAnalyzer::new();analyzer.analyze(&program).unwrap();
        for (name, expected) in [("MIN",i64::MIN),("MAX",-1),("Q",6148914691236517205),("LOW",255)] {
            assert!(matches!(analyzer.facts.constants[name].value,ScalarConstant::Int(value) if value==expected), "{name}");
        }
        assert!(matches!(analyzer.facts.constants["EQ"].value,ScalarConstant::Bool(true)));
        rejects("const BAD:i64=-(-9223372036854775808);");
        rejects("const BAD:i8=-(127+1);");
        rejects("const BAD:u64=18446744073709551615+1;");
    }

    #[test]
    fn operators_require_valid_compatible_operands() {
        rejects("fn f() { let x: bool = true + false; }");
        rejects("fn f() { let x: bool = 1 && 2; }");
        rejects("fn f() { let x: bool = 1 == true; }");
        rejects("fn f() { let x: bool = !1; }");
        rejects("fn f() { let x: bool = -true; }");
        accepts("fn f() { let x: bool = !false && true; let y: i32 = 1; let z: bool = y < 2; }");
        accepts("fn f() { let x: f64 = -1.5; let y: f64 = x + 2.5; let z: f64 = 1.5 + 2.5; }");
        rejects("fn f() { let x: f32 = 1.5; let y: f64 = x; }");
        accepts("fn f() { let x: f32 = 1.5; let y: f64 = x as f64; }");
    }

    #[test]
    fn assignments_require_mutable_places_and_matching_values() {
        accepts("fn f() { let mut x: i32 = 1; x = 2; x += 3; }");
        rejects("fn f() { let x: i32 = 1; x = 2; }");
        rejects("fn f() { let mut x: i32 = 1; x = true; }");
        rejects("fn f() { 1 = 2; }");
        rejects("fn f() { let mut x: bool = true; x += false; }");
        accepts("fn f(p: *i32) { *p = 2; let q: *i32 = p + 1; let mut r: *i32 = q; r -= 1; }");
        rejects("fn f(p: &i32) { *p = 2; }");
        accepts("fn f(p: &mut i32) { *p = 2; }");
    }

    #[test]
    fn references_preserve_mutability_direction() {
        accepts("fn f(p: &mut i32) { let q: &i32 = p; }");
        rejects("fn f(p: &i32) { let q: &mut i32 = p; }");
        rejects("fn f() { let x: i32 = 1; let p: &mut i32 = &mut x; }");
        accepts("fn f() { let mut x: i32 = 1; let p: &mut i32 = &mut x; }");
    }

    #[test]
    fn arrays_and_structs_check_each_element_or_field() {
        accepts("fn f() { let mut a: [i32; 2] = [1, 2]; let i: u64 = 1; a[i] = 3; }");
        rejects("fn f() { let a: [i32; 2] = [1, true]; }");
        rejects("fn f() { let a: [i32; 2] = [1]; }");
        rejects("fn f() { let a: [i32; 2] = [1, 2]; a[true]; }");
        rejects("struct S { x: i32 } fn f() { let s: S = S { x: true }; }");
        rejects("struct S { x: i32, y: i32 } fn f() { let s: S = S { x: 1 }; }");
        rejects("struct S { x: i32 } fn f() { let s: S = S { x: 1, x: 2 }; }");
        accepts("struct S { x: i32 } fn f() { let s: S = S { x: 1 }; }");
        accepts("struct S { p: &mut i32 } fn f() { let mut x: i32 = 1; let s: S = S { p: &mut x }; }");
    }

    #[test]
    fn loop_control_and_ranges_are_checked() {
        rejects("fn f() { break; }");
        rejects("fn f() { continue; }");
        accepts("fn f() { loop { break; } while false { continue; } for i in 0..2 { let x: i64 = i; } }");
        rejects("fn f() { for i in false..true {} }");
        accepts("fn f(n: u64) { for i in 0..n { let x: u64 = i; } }");
    }

    #[test]
    fn declarations_do_not_silently_replace_functions_or_types() {
        rejects("fn f() {} fn f() {}");
        rejects("const X: bool = 1;");
        accepts("extern \"C\" { fn puts(s: *u8) -> i32; } fn main() { puts(\"ok\"); }");
    }

    #[test]
    fn scalar_matches_check_guards_bindings_and_exhaustiveness() {
        accepts("fn f(x: i32) -> i32 { match x { 0 => 1, n if n > 0 => n, _ => 2 } }");
        accepts("fn f(x: bool) -> i32 { match x { true => 1, false => 0 } }");
        rejects("fn f(x: i32) -> i32 { match x { 0 => 1 } }");
        rejects("fn f(x: bool) -> i32 { match x { true if false => 1, false => 0 } }");
        rejects("fn f(x: i32) -> i32 { match x { _ if 1 => 2, _ => 3 } }");
        rejects("fn f(x: i32) -> i32 { match x { true => 1, _ => 0 } }");
        rejects("fn f(x: i32) -> i32 { match x { 0 => true, _ => 1 } }");
        rejects("fn f(x: i32) { match x { n => n }; let y: i32 = n; }");
    }

    #[test]
    fn named_types_are_declared_and_forward_pointer_recursion_is_valid() {
        rejects("fn f(x: Missing) {}");
        rejects("fn f(x: T) {}");
        rejects("fn f() { let x: i32 = 1; let y: x = 2; }");
        rejects("struct S { field: Missing }");
        accepts("fn f(x: *Node) -> i32 { x.next.value } struct Node { next: *Node, value: i32 }");
        accepts("struct A { b: *B } struct B { a: *A } fn f(a: *A) -> *A { a.b.a }");
        accepts("fn id<Value>(value: Value) -> Value { value } fn f() -> i32 { id(7 as i32) }");
        rejects("struct A { a: A }");
        rejects("struct A { b: B } struct B { a: A }");
        rejects("type A = B; type B = A;");
        accepts("type Count = i64; fn f(x: Count) -> Count { x }");
    }

    #[test]
    fn unresolved_types_and_conflicting_canonical_foreign_declarations_fail() {
        rejects("fn f(x: _) {}");
        rejects("fn f() { let x: _ = 1; }");
        rejects("fn f() -> _ { 1 }");
        accepts("type Count = i64; extern \"C\" { fn count(x: Count) -> Count; } extern \"C\" { fn count(y: i64) -> i64; }");
        rejects("extern \"C\" { fn count(x: i32); } extern \"C\" { fn count(x: i64); }");
    }

    #[test]
    fn typed_constants_share_canonical_facts_and_reject_invalid_evaluation() {
        let source = "type Count = i32; const A: Count = 20 + 2; const B: Count = A * 2; const F: f64 = 1.5 + 0.25; fn f() -> Count { B }";
        let program = Parser::new(Lexer::new(source, 0)).parse_program().unwrap();
        let mut analyzer = SemanticAnalyzer::new();
        analyzer.analyze(&program).unwrap();
        assert_eq!(analyzer.facts().aliases["Count"], ResolvedType::I32);
        assert!(matches!(analyzer.facts().constants["B"].value, ScalarConstant::Int(44)));
        assert_eq!(analyzer.facts().constants["B"].ty, ResolvedType::I32);
        assert!(matches!(analyzer.facts().constants["F"].value, ScalarConstant::Float(value) if value == 1.75));
        accepts("const A: i32 = B + 1; const B: i32 = 4; fn f() -> i32 { A }");
        rejects("const A: i32 = B; const B: i32 = A;");
        rejects("const A: i32 = 1 / 0;");
        rejects("const A: i8 = 127 + 1;");
        rejects("const A: i64 = 9223372036854775807 + 1;");
        rejects("const A: i64 = (-9223372036854775807 - 1) % -1;");
        rejects("fn f() -> i32 { 1 } const A: i32 = f();");
        accepts("const A: u8 = 257 as u8;");
    }

    #[test]
    fn native_main_has_a_defined_process_abi() {
        accepts("fn main() -> i32 { 0 }");
        accepts("fn main(argc: i32, argv: **u8) -> i32 { 0 }");
        rejects("fn main() -> f64 { 0.0 }");
        rejects("fn main() -> void {}");
        rejects("fn main(argc: i64) -> i32 { 0 }");
        accepts("#![no_main] fn main() -> f64 { 0.0 }");
    }

}

#[path = "semantic_arrays.rs"]
mod arrays;
