//! Checked lowering of Aether Script into Aether Core.
//!
//! Script locals are mutable and function-scoped. Definite assignment is
//! checked before lowering, so a branch/zero-iteration loop cannot expose an
//! uninitialized local. The generated program then uses the normal Core pipeline.

use std::collections::{BTreeMap, HashMap, HashSet};
use super::ast::*;
use super::token::Span;

// Keep the innermost failing AST node across inference, nested statements
// and temporary lambda contexts. Render text only at the public boundary.
#[derive(Clone, Debug)]
struct LowerError {
    code: &'static str,
    message: String,
    span: Option<Span>,
}

impl LowerError {
    fn new(code: &'static str, message: String) -> Self {
        Self { code, message, span: None }
    }

    fn unknown(kind: &str, name: &str) -> Self {
        Self::new("E2001", format!("unknown {kind} '{name}'"))
    }

    fn at(mut self, span: Span) -> Self {
        self.span.get_or_insert(span);
        self
    }
}

impl From<String> for LowerError {
    fn from(message: String) -> Self { Self::new("E1101", message) }
}

impl From<&str> for LowerError {
    fn from(message: &str) -> Self { Self::from(message.to_owned()) }
}

impl std::fmt::Display for LowerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if let Some(span) = self.span {
            write!(f, "line {}:{}: ", span.line, span.column)?;
        }
        f.write_str(&self.message)
    }
}

type Result<T> = std::result::Result<T, LowerError>;
#[path = "transpiler_types.rs"]
mod types;
#[path="transpiler_closures.rs"]
mod closures;
#[path="transpiler_imports.rs"]
mod imports;
use imports::ImportedApi;
#[path = "transpiler_generics.rs"]
mod generics;
#[path="transpiler_async.rs"]
mod async_tasks;
use types::{ScriptType, Dimension};

pub struct Transpiler {
    imported:ImportedApi,
    output: String,
    pub source_lines: Vec<usize>,
    pub(crate) error_code: &'static str,
    pub(crate) error_span: Option<Span>,
    source_line: usize,
    indent: usize,
    source_file: Option<String>,
    functions: HashMap<String, ScriptType>,
    locals: BTreeMap<String, ScriptType>,
    assigned: HashSet<String>,
    return_type: ScriptType,
    is_main: bool,
    current_async: bool,
    async_declarations: BTreeMap<String, String>,
    async_helpers: HashMap<String,String>,
    loop_depth: usize,
    temporary: usize,
    reserved_names: HashSet<String>,
    definitions: HashMap<String, FunctionDef>,
    const_parameters: HashMap<String, ScriptType>,
}

impl Transpiler {
    pub fn new() -> Self {
        Self { imported:ImportedApi::default(), output: String::new(), source_lines: Vec::new(), error_code: "E1101", error_span: None, source_line: 1, indent: 0, source_file: None,
            functions: HashMap::new(), locals: BTreeMap::new(), assigned: HashSet::new(),
            return_type: "void".into(), is_main: false, current_async:false, async_declarations:BTreeMap::new(), async_helpers:HashMap::new(), loop_depth: 0, temporary: 0, reserved_names: HashSet::new(), definitions: HashMap::new(), const_parameters: HashMap::new() }
    }

    pub fn with_source_file(mut self, path: &str) -> Self {
        self.source_file = Some(path.into());
        self
    }

    pub fn transpile(&mut self, module: &ScriptModule) -> std::result::Result<String, String> {
        self.error_code = "E1101";
        self.error_span = None;
        self.lower(module).map_err(|error| {
            self.error_code = error.code;
            self.error_span = error.span;
            error.to_string()
        })
    }

    fn lower(&mut self, module: &ScriptModule) -> Result<String> {
        self.output.clear();
        self.source_lines.clear();
        self.source_line = 1;
        self.indent = 0;
        self.functions.clear();
        self.functions.extend(self.imported.functions.iter().map(|(n,(_,r))|(n.clone(),r.clone())));
        self.definitions.clear();
        self.async_helpers.clear();
        self.temporary = 0;
        self.reserved_names.clear();
        self.reserve_source_names(module);
        for statement in &module.stmts {
            if matches!(statement,Stmt::Import(_)) {continue;}
            let Stmt::FunctionDef(function) = statement else {
                return Err(LowerError::from("Script top-level statements must be function definitions").at(statement.span()));
            };
            Self::validate_signature(function).map_err(|e| e.at(function.span))?;
            if function.is_async {
                if function.name=="main" || !function.const_params.is_empty(){return Err(LowerError::from("Script async def requires a non-generic, non-main function").at(function.span));}
                let helper=self.fresh_name("block_on");self.async_helpers.insert(function.name.clone(),helper);
            }
            self.definitions.insert(function.name.clone(),function.clone());
            let ret = if let Some(hint) = &function.return_type { Self::map_type(hint)? }
                else if function.name == "main" { "i32".into() } else { "void".into() };
            if self.functions.insert(function.name.clone(), ret).is_some() {
                return Err(LowerError::from(format!("duplicate Script function '{}'", function.name)).at(function.span));
            }
        }
        self.register_async_imports();
        self.line("// Generated Aether Core; source semantics checked before lowering.");
        if let Some(source) = self.source_file.clone() {
            self.line(&format!("// Source: {}", source.replace(['\n', '\r'], " ")));
        }
        for statement in &module.stmts {if let Stmt::Import(import)=statement {
            self.source_line=import.span.line;
            for (name,alias) in &import.names {self.line(&format!("use {}::{} as {};",import.path.join("::"),name,alias));}
        }}
        self.line("extern \"C\" {");
        self.line("    fn puts(s: *u8) -> i32;");
        self.line("    fn printf(fmt: *u8, ...) -> i32;");
        self.line("}");
        for statement in &module.stmts {
            if let Stmt::FunctionDef(function) = statement { self.function(function).map_err(|e| e.at(function.span))?; }
        }
        self.emit_async_helpers()?;
        Ok(std::mem::take(&mut self.output))
    }

    /// Reserve the whole source inventory before emitting any hidden binder.
    /// Later assignments, nested loops and function names must be protected too,
    /// not just locals discovered before a particular lowering operation.
    fn reserve_source_names(&mut self, module: &ScriptModule) {
        let mut statements: Vec<&Stmt> = module.stmts.iter().collect();
        let mut expressions: Vec<&Expr> = Vec::new();
        while let Some(statement) = statements.pop() {
            match statement {
                Stmt::FunctionDef(function) => {
                    self.reserved_names.insert(function.name.clone());
                    for parameter in function.params.iter().chain(&function.const_params) { self.reserved_names.insert(parameter.name.clone()); }
                    statements.extend(&function.body);
                }
                Stmt::Assign(assignment) => { expressions.push(&assignment.target); expressions.push(&assignment.value); }
                Stmt::Expr(expr) => expressions.push(expr),
                Stmt::Return(ret) => { if let Some(expr) = &ret.value { expressions.push(expr); } }
                Stmt::If(branch) => {
                    expressions.push(&branch.condition); statements.extend(&branch.then_block);
                    if let Some(other) = &branch.else_block { statements.extend(other); }
                }
                Stmt::While(loop_) => { expressions.push(&loop_.condition); statements.extend(&loop_.body); }
                Stmt::For(loop_) => {
                    self.reserved_names.insert(loop_.var.clone());
                    expressions.push(&loop_.iterable); statements.extend(&loop_.body);
                }
                Stmt::Import(import)=>{for (_,name) in &import.names {self.reserved_names.insert(name.clone());}},
                Stmt::Pass(_) | Stmt::Break(_) | Stmt::Continue(_) => {},
            }
        }
        while let Some(expr) = expressions.pop() {
            match expr {
                Expr::Lambda {params,body,..} => {for p in params {self.reserved_names.insert(p.name.clone());}expressions.push(body);},
                Expr::Identifier { name, .. } => { self.reserved_names.insert(name.clone()); }
                Expr::Unary { expr, .. } => expressions.push(expr),
                Expr::Binary { left, right, .. } => { expressions.push(left); expressions.push(right); }
                Expr::Call { func, args, .. } => { expressions.push(func); expressions.extend(args); }
                Expr::FieldAccess { target, field, .. } => { expressions.push(target); self.reserved_names.insert(field.clone()); }
                Expr::List { elements, .. } => expressions.extend(elements),
                Expr::Index {target,index,..} => {expressions.push(target);expressions.push(index);},
                Expr::Integer { .. } | Expr::Boolean { .. } | Expr::Float { .. } | Expr::String { .. } => {},
            }
        }
    }

    fn fresh_name(&mut self, role: &str) -> String {
        loop {
            self.temporary += 1;
            let name = format!("__aeth_script_{}_{}", role, self.temporary);
            if self.reserved_names.insert(name.clone()) { return name; }
        }
    }

    fn function(&mut self, function: &FunctionDef) -> Result<()> {
        self.source_line = function.span.line;
        self.current_async=function.is_async;
        self.async_declarations.clear();
        self.locals.clear();
        self.assigned.clear();
        self.const_parameters.clear();
        let mut generic_parameters = Vec::new();
        for parameter in &function.const_params {
            let ty = Self::map_type(parameter.type_hint.as_ref().ok_or("const parameter needs an integer or bool type")?)?;
            if !matches!(ty.as_str(),"i8"|"u8"|"i16"|"u16"|"i32"|"u32"|"i64"|"u64"|"isize"|"usize"|"bool") {
                return Err("const parameters require integer or bool types".into());
            }
            if self.const_parameters.insert(parameter.name.clone(), ty.clone()).is_some() {
                return Err(LowerError::from(format!("duplicate const parameter '{}'", parameter.name)).at(parameter.span));
            }
            self.assigned.insert(parameter.name.clone());
            generic_parameters.push(format!("const {}: {}",parameter.name,ty));
        }
        if function.name == "main" && !generic_parameters.is_empty() { return Err("main cannot have const parameters".into()); }
        self.loop_depth = 0;
        self.is_main = function.name == "main";
        self.return_type = self.functions[&function.name].clone();
        let mut parameters = Vec::new();
        let mut copies = Vec::new();
        for param in &function.params {
            let hint = param.type_hint.as_ref().ok_or_else(|| {
                LowerError::from(format!("Script parameter '{}' needs a type annotation", param.name)).at(param.span)
            })?;
            let mut ty = Self::map_type(hint)?;
            if let ScriptType::Callable {core,..} = &mut ty {
                let name=self.fresh_name("callback_type");
                *core=Some(name.clone());generic_parameters.push(name);
            }
            if self.const_parameters.contains_key(&param.name) || self.locals.insert(param.name.clone(), ty.clone()).is_some() {
                return Err(LowerError::new("E2003", format!("duplicate parameter '{}'", param.name)).at(param.span));
            }
            self.assigned.insert(param.name.clone());
            let internal = self.fresh_name("arg");
            parameters.push(format!("{}: {}", internal, ty));
            copies.push(if function.is_async {format!("let mut {}: {} = {};",param.name,ty,internal)} else {format!("{} = {};", param.name, internal)});
        }
        if matches!(self.return_type, ScriptType::Callable {..}) {
            let candidates=function.params.iter().filter_map(|p|self.locals.get(&p.name)).filter(|t|t.same_callable_signature(&self.return_type)).cloned().collect::<Vec<_>>();
            if candidates.len()!=1 {return Err("a Script Callable return needs exactly one matching Callable parameter to preserve its concrete type".into());}
            self.return_type=candidates[0].clone();
        }
        let outer_output = std::mem::take(&mut self.output);
        let outer_lines = std::mem::take(&mut self.source_lines);
        self.indent = 1;
        for copy in copies { self.line(&copy); }
        self.statements(&function.body)?;
        if self.is_main && !Self::ends_in_return(&function.body) { self.line("return 0;"); }
        let body = std::mem::replace(&mut self.output, outer_output);
        let body_lines = std::mem::replace(&mut self.source_lines, outer_lines);
        self.source_line = function.span.line;
        self.indent = 0;
        let generics = if generic_parameters.is_empty() {String::new()} else {format!("<{}>",generic_parameters.join(", "))};
        self.line(&format!("{}fn {}{}({}) -> {} {{",if function.is_async{"async "}else{""}, function.name, generics, parameters.join(", "), self.return_type));
        self.indent = 1;
        if !function.is_async {
            for (name, ty) in self.locals.clone() {
                if !ty.anonymous_callable() {self.line(&format!("let mut {}: {};", name, ty));}
            }
        }
        for declaration in std::mem::take(&mut self.async_declarations).into_values() {
            self.line(&declaration);
        }
        self.output.push_str(&body);
        self.source_lines.extend(body_lines);
        self.indent = 0;
        self.line("}");
        Ok(())
    }

    fn ends_in_return(statements: &[Stmt]) -> bool {
        match statements.last() {
            Some(Stmt::Return(_)) => true,
            Some(Stmt::If(branch)) => branch.else_block.as_ref().is_some_and(|other|
                Self::ends_in_return(&branch.then_block) && Self::ends_in_return(other)),
            _ => false,
        }
    }

    fn statements(&mut self, statements: &[Stmt]) -> Result<()> {
        for statement in statements { self.statement(statement)?; }
        Ok(())
    }

    fn statement(&mut self, statement: &Stmt) -> Result<()> {
        let span = statement.span();
        self.source_line = span.line;
        self.statement_inner(statement).map_err(|error| error.at(span))
    }

    fn statement_inner(&mut self, statement: &Stmt) -> Result<()> {
        match statement {
            Stmt::Assign(assignment) => {
                if let Some(op) = assignment.compound {
                    if !matches!(&assignment.target, Expr::Identifier {..} | Expr::Index {..}) {
                        return Err("compound assignment requires an initialized local or indexed place".into());
                    }
                    let target = self.expression(&assignment.target)?;
                    let value = self.expression(&assignment.value)?;
                    self.line(&format!("{} {} {};", target, op.spelling(), value));
                    return Ok(());
                }
                if matches!(&assignment.target, Expr::Index {..}|Expr::FieldAccess{..}) {
                    let target = self.expression(&assignment.target)?;
                    let value = self.expression(&assignment.value)?;
                    self.line(&format!("{} = {};", target, value));
                    return Ok(());
                }
                let Expr::Identifier { name, .. } = &assignment.target else {
                    return Err("Script assignment currently requires a local variable".into());
                };
                if self.const_parameters.contains_key(name) {return Err(format!("cannot assign to const parameter '{}'",name).into());}
                let value = self.expression(&assignment.value)?;
                let ty = self.infer_type(&assignment.value)?;
                if ty == "void" { return Err(format!("cannot assign a void result to '{}'", name).into()); }
                let first=!self.locals.contains_key(name);
                if self.current_async && first {
                    if self.indent == 1 {
                        self.line(&format!("let mut {name}: {ty} = {value};"));
                    } else {
                        // Definite assignment is still checked with the Script control flow.
                        // Initialize scalar storage before branching so both arms share it.
                        let initial = match ty.as_str() {
                            "bool" => "false",
                            "f32" | "f64" => "0.0",
                            "i8" | "i16" | "i32" | "i64" | "isize" |
                            "u8" | "u16" | "u32" | "u64" | "usize" => "0",
                            _ => return Err("initialize this async Script local at function scope".into()),
                        };
                        self.async_declarations.insert(name.clone(),format!("let mut {name}: {ty} = {initial};"));
                        self.line(&format!("{name} = {value};"));
                    }
                } else if ty.anonymous_callable() && first {
                    if self.indent != 1 {return Err("a closure's first Script binding must be at function scope, outside a branch or loop".into());}
                    self.line(&format!("let mut {}: _ = {};",name,value));
                } else {
                    if let Some(previous)=self.locals.get(name) {
                        if (previous.anonymous_callable() || ty.anonymous_callable()) && previous != &ty {
                            return Err("a Script closure variable keeps its concrete environment type; assign a copy of the same closure".into());
                        }
                    }
                    self.line(&format!("{} = {};", name, value));
                }
                self.locals.entry(name.clone()).or_insert(ty);
                self.assigned.insert(name.clone());
            }
            Stmt::Expr(expr) => { let value = self.expression(expr)?; self.line(&format!("{};", value)); }
            Stmt::Return(ret) => {
                if let Some(value) = &ret.value {
                    if self.return_type == "void" { return Err("a Script function returning a value needs a return type annotation".into()); }
                    self.check_callable_argument(&self.return_type,value)?;
                    let code = self.expression(value)?;
                    // Script int is i64; the native process exit ABI is i32.
                    if self.is_main && self.return_type == "i32" && self.infer_type(value)? == "i64" {
                        self.line(&format!("return ({}) as i32;", code));
                    } else { self.line(&format!("return {};", code)); }
                } else { self.line("return;"); }
            }
            Stmt::If(branch) => {
                let condition = self.expression(&branch.condition)?;
                let before = self.assigned.clone();
                self.line(&format!("if {} {{", condition)); self.indent += 1;
                self.statements(&branch.then_block)?;
                let after_then = self.assigned.clone();
                self.indent -= 1;
                self.assigned = before;
                if let Some(other) = &branch.else_block {
                    self.line("} else {"); self.indent += 1;
                    self.statements(other)?; self.indent -= 1;
                }
                self.assigned = if Self::ends_in_return(&branch.then_block) {
                    self.assigned.clone()
                } else if branch.else_block.as_ref().is_some_and(|other| Self::ends_in_return(other)) {
                    after_then
                } else { after_then.intersection(&self.assigned).cloned().collect() };
                self.line("}");
            }
            Stmt::While(loop_) => {
                let condition = self.expression(&loop_.condition)?;
                let before = self.assigned.clone();
                self.line(&format!("while {} {{", condition)); self.indent += 1; self.loop_depth += 1;
                self.statements(&loop_.body)?;
                self.loop_depth -= 1; self.indent -= 1; self.line("}");
                self.assigned = before;
            }
            Stmt::For(loop_) => {
                if self.const_parameters.contains_key(&loop_.var) {return Err(format!("cannot assign to const parameter '{}'",loop_.var).into());}
                let Expr::Call { func, args, .. } = &loop_.iterable else { return Err("Script for requires range(stop) or range(start, stop)".into()); };
                if !matches!(func.as_ref(), Expr::Identifier { name, .. } if name == "range") || !(1..=2).contains(&args.len()) {
                    return Err("Script for requires range(stop) or range(start, stop)".into());
                }
                let start = if args.len() == 2 { self.expression(&args[0])? } else { "0".into() };
                let end = self.expression(args.last().unwrap())?;
                let ty = self.infer_type(args.last().unwrap())?;
                let before = self.assigned.clone();
                if self.current_async && !self.locals.contains_key(&loop_.var) {
                    if self.indent!=1{return Err("first async Script loop bindings must be at function scope".into());}
                    self.line(&format!("let mut {}: {} = 0;",loop_.var,ty));
                }
                self.locals.entry(loop_.var.clone()).or_insert(ty);
                self.assigned.insert(loop_.var.clone());
                let internal = self.fresh_name("iter");
                self.line(&format!("for {} in {}..{} {{", internal, start, end));
                self.indent += 1; self.loop_depth += 1;
                self.line(&format!("{} = {};", loop_.var, internal));
                self.statements(&loop_.body)?;
                self.loop_depth -= 1; self.indent -= 1; self.line("}");
                self.assigned = before;
            }
            Stmt::Break(_) | Stmt::Continue(_) => {
                if self.loop_depth == 0 { return Err("Script break/continue requires an enclosing loop".into()); }
                self.line(if matches!(statement, Stmt::Break(_)) { "break;" } else { "continue;" });
            }
            Stmt::Pass(_) => {},
            Stmt::Import(_) => return Err("Core imports must be at Script module scope".into()),
            Stmt::FunctionDef(_) => return Err("nested Script functions are not implemented".into()),
        }
        Ok(())
    }

    fn infer_type(&self, expr: &Expr) -> Result<ScriptType> {
        self.infer_type_inner(expr).map_err(|error| error.at(expr.diagnostic_span()))
    }

    fn infer_type_inner(&self, expr: &Expr) -> Result<ScriptType> {
        if let Some((ty,_))=self.async_expression(expr)?{return Ok(ty);}
        Ok(match expr {
            Expr::Lambda {params,ret_type,body,span} => self.lambda_parts(params,ret_type.as_ref(),body,*span)?.0,
            Expr::Integer { .. } => "i64".into(), Expr::Float { .. } => "f64".into(),
            Expr::Boolean { .. } => "bool".into(), Expr::String { .. } => "*u8".into(),
            Expr::Identifier { name, .. } => self.locals.get(name).or_else(||self.const_parameters.get(name)).or_else(||self.imported.values.get(name)).cloned().ok_or_else(|| LowerError::unknown("value name", name))?,
            Expr::Unary { op: UnaryOp::Not, .. } => "bool".into(),
            Expr::Unary { expr, .. } => self.infer_type(expr)?,
            Expr::Binary { op: BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge | BinOp::And | BinOp::Or, .. } => "bool".into(),
            Expr::Binary { left, .. } => self.infer_type(left)?,
            Expr::Call { func, args, .. } => {
                if let Some((ty,_))=self.unary_builtin(func,args)? {return Ok(ty);}
                if let Expr::FieldAccess{target,field,..}=func.as_ref() {
                    if let Some((params,ret))=self.imported_method(target,field)? {
                        if params.len()!=args.len(){return Err("dynamic method argument count mismatch".into());}
                        return Ok(ret);
                    }
                }
                if let Some(result)=self.callable_result(func,args)? {return Ok(result);}
                let Expr::Identifier { name, .. } = func.as_ref() else { return Err("Script calls require a named function or closure".into()); };
                if name == "print" && !self.functions.contains_key(name) { "i32".into() }
                else if name == "repeat" && !self.functions.contains_key(name) { self.repeat_type(args)? }
                else { self.call_result_type(name,args)? }
            }
            Expr::List {elements,..} => {
                let first = elements.first().ok_or("empty Script arrays need an explicit element type; use a typed Core constructor")?;
                let ty = self.infer_type(first)?;
                for element in &elements[1..] {
                    if self.infer_type(element)? != ty {
                        return Err(LowerError::from("fixed array elements must have one type").at(element.span()));
                    }
                }
                ScriptType::Array(Box::new(ty),Dimension::Value(elements.len() as u64))
            }
            Expr::Index {target,..} => match self.infer_type(target)? {
                ScriptType::Array(element,_) => *element,
                _ => return Err("Script indexing requires a fixed array".into()),
            },
            Expr::FieldAccess {target,field,..} => self.imported_field(target,field)?,
        })
    }

    fn expression(&self, expr: &Expr) -> Result<String> {
        self.expression_inner(expr).map_err(|error| error.at(expr.diagnostic_span()))
    }

    fn expression_inner(&self, expr: &Expr) -> Result<String> {
        if let Some((_,code))=self.async_expression(expr)?{return Ok(code);}
        Ok(match expr {
            Expr::Lambda {params,ret_type,body,span} => self.lambda_parts(params,ret_type.as_ref(),body,*span)?.1,
            Expr::Identifier { name, .. } => {
                if !self.assigned.contains(name) && !self.imported.values.contains_key(name) {
                    if !self.locals.contains_key(name) { return Err(LowerError::unknown("value name", name)); }
                    return Err(format!("Script variable '{}' may be used before assignment", name).into());
                }
                name.clone()
            }
            Expr::Integer { value, .. } => value.to_string(),
            Expr::Float { value, .. } => format!("{:?}", value),
            Expr::Boolean { value, .. } => value.to_string(),
            Expr::String { value, .. } => format!("\"{}\"", Self::escape_string(value)),
            Expr::Unary { op, expr, .. } => {
                let operator = match op {
                    UnaryOp::Not => "!",
                    UnaryOp::Neg => "-",
                    UnaryOp::BitNot => "~",
                };
                format!("({}{})", operator, self.expression(expr)?)
            }
            Expr::Binary { left, op, right, .. } => {
                let operator = match op {
                    BinOp::Add => "+", BinOp::Sub => "-", BinOp::Mul => "*", BinOp::Div => "/", BinOp::Mod => "%",
                    BinOp::Eq => "==", BinOp::Ne => "!=", BinOp::Lt => "<", BinOp::Le => "<=", BinOp::Gt => ">", BinOp::Ge => ">=",
                    BinOp::And => "&&", BinOp::Or => "||",
                    BinOp::BitAnd => "&", BinOp::BitOr => "|", BinOp::BitXor => "^", BinOp::Shl => "<<", BinOp::Shr => ">>",
                };
                format!("({} {} {})", self.expression(left)?, operator, self.expression(right)?)
            }
            Expr::Call { func, args, .. } => {
                if let Some((_, builtin)) = self.unary_builtin(func, args)? {
                    return Ok(builtin.render(self.expression(&args[0])?));
                }
                if let Expr::FieldAccess{target,field,..}=func.as_ref() {
                    if let Some((params,_))=self.imported_method(target,field)? {
                        if params.len()!=args.len(){return Err("dynamic method argument count mismatch".into());}
                        return Ok(format!("({}).{}({})",self.expression(target)?,field,args.iter().map(|a|self.expression(a)).collect::<Result<Vec<_>>>()?.join(", ")));
                    }
                }
                if self.callable_result(func,args)?.is_some() {
                    return Ok(format!("({})({})",self.expression(func)?,args.iter().map(|arg|self.expression(arg)).collect::<Result<Vec<_>>>()?.join(", ")));
                }
                let Expr::Identifier { name, .. } = func.as_ref() else { return Err("Script calls require a named function or closure".into()); };
                let values = args.iter().map(|arg| self.expression(arg)).collect::<Result<Vec<_>>>()?;
                if name == "repeat" && !self.functions.contains_key(name) {
                    self.repeat_type(args)?;
                    return Ok(format!("[{}; {}]",values[0],values[1]));
                }
                if name == "print" && !self.functions.contains_key(name) {
                    if args.len() != 1 { return Err("Script print takes exactly one argument".into()); }
                    let ty = self.infer_type(&args[0])?;
                    match ty.as_str() {
                        "*u8" => format!("puts({})", values[0]),
                        "f32" | "f64" => format!("printf(\"%g\\n\", ({}) as f64)", values[0]),
                        "bool" => format!("printf(\"%d\\n\", ({}) as i32)", values[0]),
                        "u8"|"u16"|"u32"|"u64"|"usize" => format!("printf(\"%llu\\n\", ({}) as u64)", values[0]),
                        "i8"|"i16"|"i32"|"i64"|"isize" => format!("printf(\"%lld\\n\", ({}) as i64)", values[0]),
                        _ => return Err("Script print requires a scalar value".into()),
                    }
                } else {
                    if !self.functions.contains_key(name) { return Err(LowerError::unknown("function", name)); }
                    self.check_named_callbacks(name,args)?;
                    format!("{}({})", name, values.join(", "))
                }
            }
            Expr::List {elements,..} => format!("[{}]",elements.iter().map(|e|self.expression(e)).collect::<Result<Vec<_>>>()?.join(", ")),
            Expr::Index {target,index,..} => format!("({})[{}]",self.expression(target)?,self.expression(index)?),
            Expr::FieldAccess {target,field,..} => {self.imported_field(target,field)?;format!("({}).{}",self.expression(target)?,field)},
        })
    }

    fn escape_string(value: &str) -> String {
        let mut escaped = String::new();
        for c in value.chars() {
            match c { '\\' => escaped.push_str("\\\\"), '"' => escaped.push_str("\\\""), '\n' => escaped.push_str("\\n"),
                '\r' => escaped.push_str("\\r"), '\t' => escaped.push_str("\\t"), '\0' => escaped.push_str("\\0"), _ => escaped.push(c) }
        }
        escaped
    }

    fn line(&mut self, text: &str) {
        self.source_lines.push(self.source_line);
        self.output.push_str(&"    ".repeat(self.indent));
        self.output.push_str(text); self.output.push('\n');
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::script::parser::Parser;

    fn lower(source: &str) -> std::result::Result<String, String> {
        let module = Parser::new(source).parse()?;
        Transpiler::new().transpile(&module)
    }

    #[test]
    fn nested_reference_inference_does_not_render_the_operand() {
        // Exercise lowering independently of the Core parser's depth guard.
        let depth = 12;
        let inner = format!("{}x{}", "deref(ref(".repeat(depth), "))".repeat(depth));
        let core = lower(&format!("def main():\n    x = 21\n    y = {inner}\n    return y - 21\n")).unwrap();
        assert_eq!(core.matches("(*").count(), depth);
        assert_eq!(core.matches("(&").count(), depth);
    }

    #[test]
    fn script_mutation_arithmetic_and_range_reach_core_semantics() {
        let source = "def square(x: int) -> int:\n    return x * x\ndef main():\n    total = 0\n    for i in range(1, 5):\n        total = total + square(i)\n    print(total)\n    return total - 30\n";
        let core = lower(source).unwrap();
        let mut parser = crate::frontend::parser::Parser::new(crate::frontend::lexer::Lexer::new(&core, 0));
        let program = parser.parse_program().unwrap();
        crate::frontend::semantic::SemanticAnalyzer::new().analyze(&program).unwrap();
        assert_eq!(core.matches("let mut total:").count(), 1);
        assert!(core.contains("fn square("));
    }

    #[test]
    fn definite_assignment_rejects_zero_iteration_and_one_sided_branches() {
        assert!(lower("def main():\n    if True:\n        x = 1\n    return x\n").is_err());
        assert!(lower("def main():\n    while False:\n        x = 1\n    return x\n").is_err());
        assert!(lower("def main():\n    if True:\n        x = 1\n    else:\n        x = 2\n    return x\n").is_ok());
    }

    #[test]
    fn script_elif_chain_boolean_and_escaping_lower_correctly() {
        let source = "def main():\n    x = 2\n    if x < 1:\n        return 1\n    elif x == 1:\n        return 2\n    elif not x > 2 and True:\n        print(\"a\\\"b\\n\")\n        return 0\n    else:\n        return 3\n";
        let core = lower(source).unwrap();
        let mut parser = crate::frontend::parser::Parser::new(crate::frontend::lexer::Lexer::new(&core, 0));
        let program = parser.parse_program().unwrap();
        crate::frontend::semantic::SemanticAnalyzer::new().analyze(&program).unwrap();
    }
    #[test]
    fn generated_binders_avoid_every_source_identifier() {
        let source = "def f(x: int) -> int:\n    __aeth_script_arg_x = 3\n    __aeth_script_arg_1 = 5\n    for i in range(2):\n        __aeth_script_iter_2 = 7\n    return x + __aeth_script_arg_x + __aeth_script_arg_1\ndef main():\n    __aeth_script_iter_1 = 100\n    total = 0\n    for i in range(3):\n        total = total + __aeth_script_iter_1\n    return total + f(4) - 312\n";
        let core = lower(source).unwrap();
        let program = crate::frontend::parser::Parser::new(crate::frontend::lexer::Lexer::new(&core, 0)).parse_program().unwrap();
        crate::frontend::semantic::SemanticAnalyzer::new().analyze(&program).unwrap();
        // Every generated parameter/iteration binder must be disjoint from the
        // source inventory, including an assignment first seen inside a loop.
        let module = Parser::new(source).parse().unwrap();
        let mut inventory = Transpiler::new(); inventory.reserve_source_names(&module);
        for item in &program.items {
            if let crate::frontend::ast::Item::Function(function) = item {
                for parameter in &function.params { assert!(!inventory.reserved_names.contains(&parameter.name.name)); }
            }
        }
        for line in core.lines().filter(|line| line.trim_start().starts_with("for ")) {
            let binder = line.split_whitespace().nth(1).unwrap();
            assert!(!inventory.reserved_names.contains(binder), "{line}");
        }
    }

    #[test]
    fn error_location_tracks_the_leaf_and_resets_on_reuse() {
        let mut transpiler = Transpiler::new();
        for (bad, token) in [
            ("def calc() -> int:\n    名 = 3\n    return 名 + 缺失\n", "缺失"),
            ("def calc() -> int:\n    return int(1 + absent)\n", "absent"),
            ("def calc() -> int:\n    return (\n        missing * 2)\n", "missing"),
            ("def calc() -> int:\n    f = lambda (x: int): x + unknown\n    return f(3)\n", "unknown"),
        ] {
            let module = Parser::new(bad).parse().unwrap();
            let message = transpiler.transpile(&module).unwrap_err();
            let span = transpiler.error_span.unwrap();
            let (start, end) = span.byte_range(bad);
            assert_eq!(&bad[start..end], token);
            assert!(message.starts_with(&format!("line {}:{}: ", span.line, span.column)));
            let good = Parser::new("def calc() -> int:\n    return 1\n").parse().unwrap();
            transpiler.transpile(&good).unwrap();
            assert_eq!(transpiler.error_span, None);
        }
    }

    #[test]
    fn fresh_names_and_source_mapping_are_repeatable_on_reuse() {
        let source = "def f(x: int) -> int:\n    for i in range(2):\n        x = x + i\n    return x\ndef main():\n    return f(3) - 4\n";
        let module = Parser::new(source).parse().unwrap();
        let mut transpiler = Transpiler::new();
        let first = transpiler.transpile(&module).unwrap();
        let lines = transpiler.source_lines.clone();
        assert_eq!(transpiler.transpile(&module).unwrap(), first);
        assert_eq!(transpiler.source_lines, lines);
        assert_eq!(first.lines().count(), lines.len());
    }

}
