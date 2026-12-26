//! Nominal bounds are obligations even if a body never calls a method.
use super::*;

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
