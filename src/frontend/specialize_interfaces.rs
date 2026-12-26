//! Nominal bounds are obligations even if a body never calls a method.
use super::*;

// Names in a default body are resolved in the declaring module before
// copying. Concrete copies go through the ordinary method, effect, ownership
// and receiver checks, and retain the declaration's diagnostic location.
pub(super) fn inherit_methods(mut program: Program) -> Program {
    let defaults: HashMap<_,_> = program.items.iter().filter_map(|item| match item {
        Item::Interface(d) | Item::Trait(d) if !d.default_methods.is_empty() =>
            Some((d.name.name.clone(), (d.is_pub, d.default_methods.clone()))),
        _ => None,
    }).collect();
    if defaults.is_empty() { return program; }
    for item in &mut program.items {
        let Item::Impl(block) = item else { continue };
        let Some(contract) = &block.interface else { continue };
        let Some((public, methods)) = defaults.get(&contract.name) else { continue };
        for method in methods {
            if block.methods.iter().any(|m| m.name.name == method.name.name) { continue; }
            let mut copy = method.clone();
            copy.is_pub = *public;
            block.methods.push(copy);
        }
    }
    program
}

impl Specializer {
    pub(super) fn validate_bounds(&self, params: &[GenericParam]) -> Result<()> {
        for param in params {
            let GenericParam::Bound { bounds, .. } = param else { continue };
            let mut seen = HashSet::new();
            for bound in bounds {
                if !self.dynamic_interfaces.contains_key(&bound.name) {
                    return Err(Error::Semantic {
                        code: "E2104",
                        span: bound.span,
                        message: format!("'{}' is not an interface bound", bound.name),
                    });
                }
                if !seen.insert(&bound.name) {
                    return Err(Error::DuplicateDefinition {
                        name: bound.name.clone(),
                        span: bound.span,
                    });
                }
            }
        }
        Ok(())
    }

    pub(super) fn check_bounds(&mut self, template: &Function, bindings: &Bindings, span: Span) -> Result<()> {
        for param in &template.generic_params {
            let GenericParam::Bound { name, bounds } = param else { continue };
            let actual = &bindings[&name.name];
            for bound in bounds {
                let mut implemented = false;
                for block in self.dynamic_implementations.get(&bound.name).cloned().unwrap_or_default() {
                    let target = self.ty(&named(&block.target.name, block.target.span), &Bindings::new())?;
                    if type_key(&target) == type_key(actual) {
                        implemented = true;
                        break;
                    }
                }
                if !implemented {
                    return Err(Error::Semantic {
                        code: "E2104", span,
                        message: format!("argument for '{}' does not implement '{}'", name.name, bound.name),
                    });
                }
            }
        }
        Ok(())
    }
}
