//! Structural contracts for the two supported propagation families.
//! Neither the source type name nor variant declaration order fixes the tag.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct TryShape {
    pub success: usize,
    pub failure: usize,
    pub has_error: bool,
}

impl TryShape {
    pub fn classify<'a>(variants: impl IntoIterator<Item = (&'a str, usize)>) -> Option<Self> {
        let mut variants = variants.into_iter();
        let first = variants.next()?;
        let second = variants.next()?;
        if variants.next().is_some() {
            return None;
        }
        let (success, has_error) = match (first, second) {
            (("Ok", 1), ("Err", 1)) => (0, true),
            (("Err", 1), ("Ok", 1)) => (1, true),
            (("Some", 1), ("None", 0)) => (0, false),
            (("None", 0), ("Some", 1)) => (1, false),
            _ => return None,
        };
        Some(Self { success, failure: 1 - success, has_error })
    }
}
