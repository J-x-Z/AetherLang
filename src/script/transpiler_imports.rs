//! A typed boundary to the ordinary Core module resolver. Imported declarations
//! are inspected, not reimplemented; final checking still consumes the same AST.
use super::*;
use crate::frontend::ast as core;

#[derive(Clone, Default)]
pub(super) struct ImportedApi {
    pub parameters: HashMap<String, Vec<String>>,
    pub functions: HashMap<String, (Vec<ScriptType>, ScriptType)>,
    pub async_functions: HashSet<String>,
    pub values: HashMap<String, ScriptType>,
    // Core records may contain storage types that Script never names.
    // Keep the conversion error local to the field that requires that import.
    pub fields: HashMap<(String, String), Result<ScriptType>>,
    pub methods: HashMap<(String, String), (Vec<ScriptType>, ScriptType)>,
}
struct Reader<'a> {
    parameters: Vec<String>,
    names: HashMap<String, String>,
    aliases: HashMap<String, &'a core::Type>,
    constants: HashMap<String, core::ConstDef>,
    width: crate::types::PointerWidth,
}
impl Reader<'_> {
    fn template(&mut self, params: &[core::GenericParam], legacy: &[core::Ident]) -> Result<()> {
        if params.iter().any(|p| matches!(p, core::GenericParam::Const{..})) {
            return Err("imported templates with const parameters require a concrete Core adapter".into());
        }
        self.parameters = legacy.iter().map(|p| p.name.clone()).collect();
        Ok(())
    }
    fn public_name(&self, name: &str) -> Result<String> {
        self.names.get(name).cloned().ok_or_else(|| {
            "imported API exposes a private or unsupported type; provide a public Core adapter".into()
        })
    }
    fn ty(&self, ty: &core::Type, depth: usize) -> Result<ScriptType> {
        if depth > 64 {
            return Err("finite imported type alias expansion".into());
        }
        Ok(match ty {
            core::Type::Named(name,_)=>{
                if self.parameters.contains(name) {return Ok(ScriptType::Parameter(name.clone()));}
                if let Some(alias)=self.aliases.get(name) {return self.ty(alias,depth+1);}
                match name.as_str() {
                    "void"|"bool"|"char"|"i8"|"u8"|"i16"|"u16"|"i32"|"u32"|"i64"|"u64"|"isize"|"usize"|"f32"|"f64"=>name.clone().into(),
                    _=>self.public_name(name)?.into(),
                }
            }
            core::Type::Generic(name, args, _) => ScriptType::Applied(
                self.public_name(name)?, args.iter().map(|a|self.ty(a,depth+1)).collect::<Result<_>>()?,
            ),
            core::Type::GenericWithArgs {name,args,..} => ScriptType::Applied(
                self.public_name(name)?, args.iter().map(|a|match a {
                    core::GenericArg::Type(t)=>self.ty(t,depth+1),
                    core::GenericArg::Const(_)=>Err("imported constant type arguments require a concrete Core adapter".into()),
                }).collect::<Result<_>>()?,
            ),
            core::Type::Ref{mutable,inner,..}=>match inner.as_ref() {
                core::Type::Dyn(name,_)=>ScriptType::BorrowedInterface {name:self.names.get(name).ok_or("dynamic interface must be publicly reachable")?.clone(),mutable:*mutable},
                _=>ScriptType::Reference{mutable:*mutable,inner:Box::new(self.ty(inner,depth+1)?)},
            },
            core::Type::Array{elem,size,..}=>ScriptType::Array(Box::new(self.ty(elem,depth+1)?),Dimension::Value(*size as u64)),
            core::Type::ArrayExpr{elem,size,..}=>{
                let aliases=self.aliases.iter().map(|(n,t)|(n.clone(),(**t).clone())).collect();
                let (_,_,_,value)=crate::frontend::semantic::SemanticAnalyzer::specialization_constant(self.width,&self.constants,&aliases,size,None).map_err(|e|e.to_string())?;
                let maximum=if self.width==crate::types::PointerWidth::W32 {u32::MAX as i128}else{u64::MAX as i128};
                let value=value.filter(|n|*n>=0&&*n<=maximum).ok_or("imported array length must be a nonnegative target usize constant")?;
                ScriptType::Array(Box::new(self.ty(elem,depth+1)?),Dimension::Value(value as u64))
            },
            core::Type::Pointer(inner,_)=>{
                let inner=self.ty(inner,depth+1)?;
                if !matches!(inner,ScriptType::Scalar(_)|ScriptType::Parameter(_)|ScriptType::Applied(..)) {
                    return Err("imported raw pointers require a named scalar or record pointee".into());
                }
                ScriptType::pointer(inner)
            }
            core::Type::Unit(_)=>"void".into(),
            core::Type::Never(_)=>"!".into(),
            _=>return Err("typed Script imports support named values, type templates, fixed arrays, references and borrowed dynamic interfaces".into()),
        })
    }
}
impl ImportedApi {
    fn load(
        program: &core::Program,
        bindings: &HashMap<String, String>,
        requested: &HashSet<String>,
        width: crate::types::PointerWidth,
    ) -> Result<Self> {
        let mut reader = Reader {
            parameters: Vec::new(),
            names: HashMap::new(),
            aliases: HashMap::new(),
            constants: program
                .items
                .iter()
                .filter_map(|i| {
                    if let core::Item::Const(c) = i {
                        Some((c.name.name.clone(), c.clone()))
                    } else {
                        None
                    }
                })
                .collect(),
            width,
        };
        let mut bindings = bindings.iter().collect::<Vec<_>>();
        bindings.sort_by_key(|(name, _)| (name.len(), (*name).clone()));
        for (name, target) in &bindings {
            reader
                .names
                .entry((*target).clone())
                .or_insert_with(|| (*name).clone());
        }
        for item in &program.items {
            if let core::Item::TypeAlias(alias) = item {
                if alias.type_params.is_empty() {
                    reader.aliases.insert(alias.name.name.clone(), &alias.ty);
                }
            }
        }
        // A dependency graph can contain many public record and enum types.
        // Each is unique, unlike repeated extern declarations. Avoid a full
        // program walk per inferred nominal binding.
        let nominals: HashMap<_, _> = program.items.iter().filter_map(|item| match item {
            core::Item::Struct(s) => Some((s.name.name.as_str(), item)),
            core::Item::Enum(e) => Some((e.name.name.as_str(), item)),
            _ => None,
        }).collect();
        let mut result = Self::default();
        for (name, target) in bindings {
            reader.parameters.clear();
            let mut found = false;
            let inspected = (|| -> Result<()> {
                let items = match nominals.get(target.as_str()) {
                    Some(&item) => std::slice::from_ref(item),
                    None => program.items.as_slice(),
                };
                for item in items {
                    match item {
                        core::Item::Function(f) if f.name.name == *target => {
                            found = true;
                            reader.template(&f.generic_params, &f.type_params)?;
                            if !reader.parameters.is_empty() {
                                if f.annotations.iter().any(|a| a.name.name == "async") {
                                    return Err("imported async templates require a concrete Core adapter".into());
                                }
                                result.parameters.insert(name.clone(),reader.parameters.clone());
                            }
                            let params = f
                                .params
                                .iter()
                                .map(|p| reader.ty(&p.ty, 0))
                                .collect::<Result<Vec<_>>>()?;
                            let ret = f
                                .ret_type
                                .as_ref()
                                .map(|t| reader.ty(t, 0))
                                .transpose()?
                                .unwrap_or_else(|| "void".into());
                            result.functions.insert(name.clone(), (params, ret));
                            if requested.contains(name)
                                && f.annotations.iter().any(|a| a.name.name == "async")
                            {
                                result.async_functions.insert(name.clone());
                            }
                        }
                        core::Item::Struct(s) if s.name.name == *target => {
                            found = true;
                            reader.template(&s.generic_params, &s.type_params)?;
                            if !reader.parameters.is_empty() {
                                result.parameters.insert(name.clone(),reader.parameters.clone());
                            }
                            for field in &s.fields {
                                result.fields.insert(
                                    (name.clone(), field.name.name.clone()),
                                    reader.ty(&field.ty, 0),
                                );
                            }
                        }
                        core::Item::Enum(e) if e.name.name == *target => {
                            found = true;
                            // The original Core enum owns the payload and layout.
                            reader.template(&e.generic_params, &e.type_params)?;
                        }
                        core::Item::Trait(t) | core::Item::Interface(t)
                            if t.name.name == *target =>
                        {
                            found = true;
                            for method in &t.methods {
                                let params = method
                                    .params
                                    .iter()
                                    .skip(1)
                                    .map(|p| reader.ty(&p.ty, 0))
                                    .collect::<Result<Vec<_>>>()?;
                                let ret = method
                                    .ret_type
                                    .as_ref()
                                    .map(|t| reader.ty(t, 0))
                                    .transpose()?
                                    .unwrap_or_else(|| "void".into());
                                result.methods.insert(
                                    (name.clone(), method.name.name.clone()),
                                    (params, ret),
                                );
                            }
                        }
                        core::Item::Const(c) if c.name.name == *target => {
                            found = true;
                            result.values.insert(
                                name.clone(),
                                reader.ty(
                                    c.ty.as_ref()
                                        .ok_or("imported constants require an explicit type")?,
                                    0,
                                )?,
                            );
                        }
                        core::Item::Static(s) if s.name.name == *target => {
                            found = true;
                            result.values.insert(name.clone(), reader.ty(&s.ty, 0)?);
                        }
                        core::Item::TypeAlias(a) if a.name.name == *target => {
                            found = true;
                            reader.ty(&a.ty, 0)?;
                        }
                        core::Item::Extern(block) => {
                            for foreign in &block.items {
                                match foreign {
                                    core::ForeignItem::Fn {
                                        name: foreign,
                                        params,
                                        ret_type,
                                        variadic,
                                        ..
                                    } if foreign.name == *target => {
                                        found = true;
                                        if *variadic {
                                            return Err(
                                                "variadic Core imports require a concrete wrapper"
                                                    .into(),
                                            );
                                        }
                                        result.functions.insert(
                                            name.clone(),
                                            (
                                                params
                                                    .iter()
                                                    .map(|p| reader.ty(&p.ty, 0))
                                                    .collect::<Result<Vec<_>>>()?,
                                                ret_type
                                                    .as_ref()
                                                    .map(|t| reader.ty(t, 0))
                                                    .transpose()?
                                                    .unwrap_or_else(|| "void".into()),
                                            ),
                                        );
                                    }
                                    _ => {}
                                }
                            }
                        }
                        _ => {}
                    }
                }
                if !found {
                    return Err("this imported declaration kind is not exposed in Script".into());
                }
                Ok(())
            })();
            if requested.contains(name) {
                inspected.map_err(|e| format!("Core import '{name}': {e}"))?;
            }
        }
        Ok(result)
    }
}
impl Transpiler {
    pub fn import_prelude(module: &ScriptModule) -> (String, HashSet<String>) {
        let mut lines = Vec::new();
        let mut names = HashSet::new();
        for statement in &module.stmts {
            if let Stmt::Import(import) = statement {
                for (name, alias) in &import.names {
                    names.insert(alias.clone());
                    lines.push(format!(
                        "use {}::{} as {};",
                        import.path.join("::"),
                        name,
                        alias
                    ));
                }
            }
        }
        (lines.join("\n"), names)
    }
    pub fn with_core_imports(
        mut self,
        program: &core::Program,
        bindings: &HashMap<String, String>,
        requested: &HashSet<String>,
        width: crate::types::PointerWidth,
    ) -> std::result::Result<Self, String> {
        self.imported = ImportedApi::load(program, bindings, requested, width).map_err(|e| e.to_string())?;
        Ok(self)
    }
    pub(super) fn imported_method(
        &self,
        target: &Expr,
        method: &str,
    ) -> Result<Option<(Vec<ScriptType>, ScriptType)>> {
        let mut ty = self.infer_type(target)?;
        while let ScriptType::Reference { inner, .. } = ty {
            ty = *inner;
        }
        let ScriptType::BorrowedInterface { name, .. } = ty else {
            return Ok(None);
        };
        Ok(self.imported.methods.get(&(name, method.into())).cloned())
    }
    pub(super) fn imported_field(&self, target: &Expr, field: &str) -> Result<ScriptType> {
        let mut ty = self.infer_type(target)?;
        while let ScriptType::Reference { inner, .. } = ty {
            ty = *inner;
        }
        let (name,args) = match ty {
            ScriptType::Scalar(name) => (name.strip_prefix('*').unwrap_or(&name).to_owned(), vec![]),
            ScriptType::Applied(name, args) => (name, args),
            ScriptType::Pointer(inner) => match *inner {
                ScriptType::Applied(name,args) => (name,args),
                _ => return Err("field access requires an imported Core record".into()),
            },
            _ => return Err("field access requires an imported Core record".into()),
        };
        let ty = self.imported
            .fields
            .get(&(name.clone(), field.into()))
            .ok_or_else(|| format!("unknown imported record field '{field}'"))?
            .as_ref()
            .map_err(|message| format!("field '{field}' requires its Core type to be imported: {message}"))?;
        let Some(params) = self.imported.parameters.get(&name) else {return Ok(ty.clone());};
        if params.len() != args.len() {return Err(format!("missing type arguments for '{name}'").into());}
        ty.bind_types(&params.iter().cloned().zip(args).collect())
    }
    // Inference must never render the operand. Calling expression() here
    // used to re-walk nested deref(ref(...)) trees exponentially.
    pub(super) fn unary_builtin(
        &self,
        func: &Expr,
        args: &[Expr],
    ) -> Result<Option<(ScriptType, UnaryBuiltin)>> {
        let Expr::Identifier { name, .. } = func else {
            return Ok(None);
        };
        if self.functions.contains_key(name) || self.locals.contains_key(name)
            || self.imported.values.contains_key(name)
            || !matches!(name.as_str(), "ref" | "ref_mut" | "deref" | "float" | "int")
        {
            return Ok(None);
        }
        let [value] = args else {
            return Err(format!("{name} requires one value").into());
        };
        let ty = self.infer_type(value)?;
        if name == "int" || name == "float" {
            if !matches!(ty.as_str(), "i8" | "i16" | "i32" | "i64" | "isize" |
                        "u8" | "u16" | "u32" | "u64" | "usize" | "f32" | "f64") {
                return Err(LowerError::from(format!("{name} requires a numeric value")).at(value.span()));
            }
            let target = if name == "int" { "i64" } else { "f64" };
            return Ok(Some((target.into(), UnaryBuiltin::Cast(target))));
        }
        if name == "deref" {
            let ScriptType::Reference { inner, .. } = ty else {
                return Err(LowerError::from("deref requires a safe reference").at(value.span()));
            };
            Ok(Some((*inner, UnaryBuiltin::Deref)))
        } else {
            let mutable = name == "ref_mut";
            Ok(Some((
                ScriptType::Reference { inner: Box::new(ty), mutable },
                UnaryBuiltin::Borrow(mutable),
            )))
        }
    }
}

pub(super) enum UnaryBuiltin {
    Borrow(bool),
    Deref,
    Cast(&'static str),
}

impl UnaryBuiltin {
    pub(super) fn render(self, value: String) -> String {
        match self {
            Self::Borrow(mutable) => format!("(&{}{value})", if mutable { "mut " } else { "" }),
            Self::Deref => format!("(*{value})"),
            Self::Cast(target) => format!("({value} as {target})"),
        }
    }
}
