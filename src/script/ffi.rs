//! Exercise the ABI declarations actually consumed by Script. The old
//! header splitter guessed unknown types and target-dependent C long widths.
use super::{parser::Parser as ScriptParser, transpiler::Transpiler};
use crate::frontend::{
    ast::{ForeignItem, Item, Program, Type},
    lexer::Lexer,
    parser::Parser,
};
use crate::types::PointerWidth;
use std::collections::{HashMap, HashSet};

fn declarations() -> Program {
    let source = r#"extern "C" {
        fn printf(format: *u8, ...) -> i32;
        fn exit(code: i32);
    }"#;
    Parser::new(Lexer::new(source, 0)).parse_program().unwrap()
}

#[test]
fn test_parse_function_decl() {
    let program = declarations();
    let Item::Extern(block) = &program.items[0] else { panic!("expected C declarations") };
    assert_eq!(block.abi.as_deref(), Some("C"));
    let ForeignItem::Fn { name, ret_type, variadic, .. } = &block.items[0] else { panic!() };
    assert_eq!(name.name, "printf");
    assert!(matches!(ret_type, Some(Type::Named(t, _)) if t == "i32"));
    assert!(variadic);
    let result = Transpiler::new().with_core_imports(
        &program,
        &HashMap::from([("output".into(), "printf".into())]),
        &HashSet::from(["output".into()]),
        PointerWidth::default(),
    );
    assert!(matches!(result, Err(e) if e.contains("variadic")));
}

#[test]
fn test_generate_extern_block() {
    let program = declarations();
    let Item::Extern(block) = &program.items[0] else { panic!() };
    let ForeignItem::Fn { name, params, variadic, .. } = &block.items[1] else { panic!() };
    assert_eq!(name.name, "exit");
    assert!(!variadic);
    assert_eq!(params.len(), 1);
    assert_eq!(params[0].name.name, "code");
    assert!(matches!(&params[0].ty, Type::Named(t, _) if t == "i32"));
    let module = ScriptParser::new("from c_api import exit as stop\ndef main():\n    stop(0)\n")
        .parse().unwrap();
    let (prelude, requested) = Transpiler::import_prelude(&module);
    assert_eq!(prelude, "use c_api::exit as stop;");
    let mut script = Transpiler::new().with_core_imports(
        &program, &HashMap::from([("stop".into(), "exit".into())]),
        &requested, PointerWidth::default(),
    ).unwrap();
    assert!(script.transpile(&module).unwrap().contains("stop("));
}
