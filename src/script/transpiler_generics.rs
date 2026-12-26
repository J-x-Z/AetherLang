//! Infer just the type needed to declare a Script local. Calls still lower
//! to ordinary Core calls, where specialization checks every argument, the
//! visibility of each symbol, and all bounds. Nothing here selects a body.
use super::*;

impl ScriptType {
    pub(super) fn pointer(inner: Self) -> Self {
        match inner {
            // Preserve Script's existing str representation.
            Self::Scalar(n) => Self::Scalar(format!("*{n}")),
            ty => Self::Pointer(Box::new(ty)),
        }
    }

    fn collect_types(&self, actual: &Self, bindings: &mut HashMap<String, ScriptType>) {
        match (self, actual) {
            (Self::Parameter(name), ty) => {
                // The first binding supplies the context for subsequent
                // literals, e.g. result_or(Result<u32,E>, 0). Core diagnoses
                // mismatches, including conflicting non-literal arguments.
                bindings.entry(name.clone()).or_insert_with(|| ty.clone());
            }
            (Self::Applied(n, params), Self::Applied(m, args))
                if n == m && params.len() == args.len() =>
            {
                for (param, arg) in params.iter().zip(args) {
                    param.collect_types(arg, bindings);
                }
            }
            (Self::Array(p, _), Self::Array(a, _))
            | (Self::Reference { inner: p, .. }, Self::Reference { inner: a, .. })
            | (Self::Pointer(p), Self::Pointer(a)) => p.collect_types(a, bindings),
            (Self::Pointer(p), Self::Scalar(name)) => {
                if let Some(inner) = name.strip_prefix('*') {
                    p.collect_types(&Self::from(inner), bindings);
                }
            }
            _ => {}
        }
    }

    pub(super) fn bind_types(&self, bindings: &HashMap<String, ScriptType>) -> Result<Self> {
        self.expand_types(bindings, 0, &mut 4096)
    }

    // Bound the expanded tree, including copies of argument types. Repeated
    // pair(x, x) must fail before an exponentially large Core type is printed.
    fn expand_types(
        &self,
        bindings: &HashMap<String, ScriptType>,
        depth: usize,
        left: &mut usize,
    ) -> Result<Self> {
        if *left == 0 || depth > 64 {
            return Err("Script import type exceeds expansion limit".into());
        }
        *left -= 1;
        Ok(match self {
            Self::Parameter(name) => {
                let ty = bindings
                    .get(name)
                    .ok_or_else(|| format!("cannot infer imported type parameter '{name}'"))?;
                ty.expand_types(&HashMap::new(), depth + 1, left)?
            }
            Self::Applied(name, args) => Self::Applied(
                name.clone(),
                args.iter()
                    .map(|a| a.expand_types(bindings, depth + 1, left))
                    .collect::<Result<_>>()?,
            ),
            Self::Reference { mutable, inner } => Self::Reference {
                mutable: *mutable,
                inner: Box::new(inner.expand_types(bindings, depth + 1, left)?),
            },
            Self::Pointer(inner) => Self::pointer(inner.expand_types(bindings, depth + 1, left)?),
            Self::Array(inner, n) => Self::Array(
                Box::new(inner.expand_types(bindings, depth + 1, left)?),
                n.clone(),
            ),
            _ => self.clone(),
        })
    }
}

impl Transpiler {
    pub(super) fn imported_result(
        &self,
        name: &str,
        params: &[ScriptType],
        result: &ScriptType,
        args: &[Expr],
    ) -> Result<ScriptType> {
        let Some(names) = self.imported.parameters.get(name) else {
            return Ok(result.clone());
        };
        if args.len() != params.len() {
            return Err(format!(
                "wrong number of arguments to imported template '{name}'"
            ).into());
        }
        let mut bindings = HashMap::new();
        for (param, arg) in params.iter().zip(args) {
            param.collect_types(&self.infer_type(arg)?, &mut bindings);
        }
        for variable in names {
            if !bindings.contains_key(variable) {
                return Err(format!(
                    "cannot infer type parameter '{variable}' of '{name}' from its arguments"
                ).into());
            }
        }
        result.bind_types(&bindings)
    }
}
