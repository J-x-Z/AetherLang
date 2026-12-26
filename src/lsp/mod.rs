//! Stdio LSP using the same resolver, checker, source maps and symbol index as CLI.
use std::{collections::{BTreeMap, HashMap, HashSet}, io::{self, BufRead, Write}, path::{Path,PathBuf}};
use serde_json::{json,Value};
use crate::frontend::{resolve::{ModuleSearch,Resolver}, session::{Diagnostic,Location,Session}, symbols::SymbolIndex};

mod members;
mod annotations;

struct Document { text: String, version: i64 }
struct Server { llvm_backend: bool, indexes: BTreeMap<PathBuf,SymbolIndex>, target: String, documents: BTreeMap<PathBuf,Document>, search: ModuleSearch, published: HashSet<String>, shutdown: bool }

pub fn serve(search: ModuleSearch, target: String, llvm_backend: bool) -> Result<(),String> {
    crate::types::PointerWidth::for_target(&target)?;
    let stdin=io::stdin();let stdout=io::stdout();
    let mut input=stdin.lock();let mut output=stdout.lock();
    let mut server=Server {llvm_backend,indexes:BTreeMap::new(),target,documents:BTreeMap::new(),search,published:HashSet::new(),shutdown:false};
    while let Some(message)=read_message(&mut input)? {
        if message.get("method").and_then(Value::as_str)==Some("exit") { return if server.shutdown {Ok(())}else{Err("LSP exited without shutdown".into())}; }
        for reply in server.handle(message) {write_message(&mut output,&reply)?;}
    }
    Ok(())
}
fn read_message(input:&mut impl BufRead)->Result<Option<Value>,String>{
    let mut size=None;let mut read_any=false;
    loop {
        let mut line=String::new();
        if input.read_line(&mut line).map_err(|e|e.to_string())?==0 {return if read_any {Err("truncated LSP header".into())}else{Ok(None)};}
        read_any=true;
        if line=="\r\n" || line=="\n" {break;}
        if let Some((key,value))=line.split_once(':') {if key.eq_ignore_ascii_case("Content-Length") {size=Some(value.trim().parse::<usize>().map_err(|_|"invalid Content-Length")?);}}
    }
    let size=size.ok_or("missing Content-Length")?;
    if size>16*1024*1024{return Err("LSP message exceeds 16 MiB".into());}
    let mut bytes=vec![0;size];input.read_exact(&mut bytes).map_err(|e|e.to_string())?;
    serde_json::from_slice(&bytes).map(Some).map_err(|e|e.to_string())
}
fn write_message(output:&mut impl Write,value:&Value)->Result<(),String>{
    let body=serde_json::to_vec(value).map_err(|e|e.to_string())?;
    write!(output,"Content-Length: {}\r\n\r\n",body.len()).map_err(|e|e.to_string())?;
    output.write_all(&body).and_then(|_|output.flush()).map_err(|e|e.to_string())
}
fn path_from_uri(uri:&str)->Option<PathBuf>{
    let (host, tail) = uri.strip_prefix("file://")?.split_once('/')?;
    let local = host.is_empty() || host.eq_ignore_ascii_case("localhost");
    #[cfg(windows)]
    let encoded = if local { tail.to_owned() } else { format!("//{host}/{tail}") };
    #[cfg(not(windows))]
    let encoded = if local { format!("/{tail}") } else { return None; };
    let mut bytes=Vec::new();let input=encoded.as_bytes();let mut i=0;
    while i<input.len(){if input[i]==b'%' {let pair=std::str::from_utf8(input.get(i+1..i+3)?).ok()?;bytes.push(u8::from_str_radix(pair,16).ok()?);i+=3;}else{bytes.push(input[i]);i+=1;}}
    let path=String::from_utf8(bytes).ok()?;
    Some(Resolver::source_path(Path::new(&path)))
}
// Windows canonicalize returns extended-length drive or UNC paths. A file URI
// uses the DOS drive spelling, or the server as its authority for a share.
#[cfg(any(windows, test))]
fn windows_uri_path(path: &str) -> String {
    let path = path.replace('\\', "/");
    if let Some(share) = path.strip_prefix("//?/UNC/") {
        return share.to_owned();
    }
    let path = path.strip_prefix("//?/").unwrap_or(&path);
    if let Some(share) = path.strip_prefix("//") {
        return share.to_owned();
    }
    format!("/{path}")
}
fn uri_from_path(path:&str)->String{
    let mut uri=String::from("file://");
    #[cfg(windows)]
    let path = windows_uri_path(path);
    for byte in path.bytes(){if byte.is_ascii_alphanumeric() || b"/-_.~:".contains(&byte){uri.push(byte as char);}else{uri.push_str(&format!("%{:02X}",byte));}}
    uri
}
fn range(loc:&Location)->Value{json!({"start":{"line":loc.line-1,"character":loc.utf16_column},"end":{"line":loc.end_line-1,"character":loc.end_utf16_column}})}
fn location(loc:&Location)->Value{json!({"uri":uri_from_path(&loc.file),"range":range(loc)})}
fn byte_at(text:&str,pos:&Value)->Option<usize>{
    let line=usize::try_from(pos["line"].as_u64()?).ok()?;
    let character=usize::try_from(pos["character"].as_u64()?).ok()?;
    let start=if line==0 {0} else {text.match_indices('\n').nth(line-1)?.0+1};
    let mut units=0;
    for (i,c) in text[start..].char_indices(){
        if units==character {return Some(start+i);}
        if c=='\n'|| (c=='\r' && text[start+i..].starts_with("\r\n")) {return None;}
        units+=c.len_utf16();
        if units>character {return None;}
    }
    (units==character).then_some(text.len())
}
fn changed_text(doc:&Document, changes:&[Value])->Option<String>{
    let mut text=doc.text.clone();
    for change in changes {
        let value=change["text"].as_str()?;
        if let Some(r)=change.get("range") {
            let a=byte_at(&text,&r["start"])?;
            let b=byte_at(&text,&r["end"])?;
            if a>b {return None;}
            text.replace_range(a..b,value);
        }else{text=value.into();}
    }
    Some(text)
}
impl Server {
    fn session(&self,path:&Path)->Result<Session,Diagnostic>{
        let source=match self.documents.get(path){Some(doc)=>doc.text.clone(),None=>std::fs::read_to_string(path).map_err(|e|Diagnostic::message("E9001",e.to_string()))?};
        self.session_text(path,source)
    }
    fn session_text(&self,path:&Path,source:String)->Result<Session,Diagnostic>{
        let mut overlays=self.documents.iter().map(|(p,d)|(p.clone(),d.text.clone())).collect::<HashMap<_,_>>();
        overlays.insert(path.to_path_buf(),source.clone());
        Session::parse_for_target(path,source,self.search.clone(),overlays,&self.target,true)
    }
    fn diagnostics(&mut self)->Vec<Value>{
        self.indexes.clear();
        let mut diagnostics:BTreeMap<String,Vec<Value>>=BTreeMap::new();
        for path in self.documents.keys(){
            let uri=uri_from_path(&path.to_string_lossy());diagnostics.entry(uri.clone()).or_default();
            let result = self.session(path).and_then(|session| {
                let checked = session.check(&self.target, self.llvm_backend);
                self.indexes.insert(path.clone(), annotations::index(&session, checked.as_ref().ok()));
                checked.map(|_| ())
            });
            if let Err(d)=result {
                let target=d.location.as_ref().map(|l|uri_from_path(&l.file)).unwrap_or(uri);
                let position=d.location.as_ref().map(range).unwrap_or(json!({"start":{"line":0,"character":0},"end":{"line":0,"character":0}}));
                let value=json!({"range":position,"severity":1,"code":d.code,"source":"aethc","message":d.message});
                let entries=diagnostics.entry(target).or_default();if !entries.contains(&value){entries.push(value);}
            }
        }
        for uri in &self.published{diagnostics.entry(uri.clone()).or_default();}
        self.published=diagnostics.keys().cloned().collect();
        diagnostics.into_iter().map(|(uri,values)|json!({"jsonrpc":"2.0","method":"textDocument/publishDiagnostics","params":{"uri":uri,"diagnostics":values}})).collect()
    }
    fn handle(&mut self,message:Value)->Vec<Value>{
        let method=message["method"].as_str().unwrap_or("");let params=&message["params"];let id=message.get("id").cloned();
        let reply=|result:Value|vec![json!({"jsonrpc":"2.0","id":id.clone().unwrap_or(Value::Null),"result":result})];
        let error=|code:i64,text:&str|if let Some(id)=&id{vec![json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":text}})]}else{vec![]};
        if self.shutdown{return error(-32600,"server has shut down");}
        match method {
            "initialize"=>{
                if let Some(path)=params["rootUri"].as_str().and_then(path_from_uri){self.search.paths.push(path);}
                reply(json!({"capabilities":{"positionEncoding":"utf-16","textDocumentSync":{"openClose":true,"change":1},"hoverProvider":true,"definitionProvider":true,"referencesProvider":true,"documentSymbolProvider":true,"completionProvider":{"triggerCharacters":[":","."]}},"serverInfo":{"name":"aethc","version":env!("CARGO_PKG_VERSION")}}))
            }
            "initialized"|"$/cancelRequest"|"$/setTrace"=>vec![],
            "shutdown"=>{self.shutdown=true;reply(Value::Null)}
            "textDocument/didOpen"=>{
                if let Some(path)=params["textDocument"]["uri"].as_str().and_then(path_from_uri){self.documents.insert(path,Document{text:params["textDocument"]["text"].as_str().unwrap_or("").into(),version:params["textDocument"]["version"].as_i64().unwrap_or(0)});}
                self.diagnostics()
            }
            "textDocument/didChange"=>{
                if let Some(path)=params["textDocument"]["uri"].as_str().and_then(path_from_uri){
                    if let Some(doc)=self.documents.get_mut(&path){let version=params["textDocument"]["version"].as_i64().unwrap_or(doc.version.saturating_add(1));
                        // Commit all edits together. Reject stale versions and ranges
                        // in the middle of a surrogate pair without changing the buffer.
                        if version>doc.version {
                            if let Some(text)=params["contentChanges"].as_array().and_then(|v|changed_text(doc,v)) {
                                doc.text=text;doc.version=version;
                            }
                        }
                    }
                }self.diagnostics()
            }
            "textDocument/didClose"=>{if let Some(path)=params["textDocument"]["uri"].as_str().and_then(path_from_uri){self.documents.remove(&path);}self.diagnostics()}
            "textDocument/didSave"=>self.diagnostics(),
            "textDocument/hover"|"textDocument/definition"|"textDocument/references"|"textDocument/documentSymbol"|"textDocument/completion"=>{
                let Some(path)=params["textDocument"]["uri"].as_str().and_then(path_from_uri)else{return error(-32602,"expected file URI");};
                let disk_text;
                let text=if let Some(doc)=self.documents.get(&path) { &doc.text } else { disk_text=std::fs::read_to_string(&path).unwrap_or_default(); &disk_text };
                let byte=if params.get("position").is_some() {
                    let Some(offset)=byte_at(text,&params["position"]) else {return reply(Value::Null);};
                    offset
                } else {0};
                if method=="textDocument/completion" {
                    if let Some(result)=members::complete(self,&path,text,byte) {return reply(result);}
                }
                let disk_index;
                let index = if let Some(open) = self.indexes.get(&path) { open }
                    else if let Ok(session) = self.session(&path) {
                        disk_index = annotations::index(&session, session.check(&self.target, self.llvm_backend).as_ref().ok());
                        &disk_index
                    } else { return reply(Value::Null); };
                let file=path.to_string_lossy();
                if method=="textDocument/documentSymbol"{
                    return reply(Value::Array(index.symbols.iter().filter(|s|s.definition.file==file).map(|s|json!({"name":s.name,"detail":s.type_name,"kind":match s.kind.as_str(){"function"|"method"|"extern function"=>12,"struct"|"union"=>23,"enum"=>10,"variant"=>22,"constant"=>14,_=>13},"range":range(&s.definition),"selectionRange":range(&s.definition)})).collect()));
                }
                if method=="textDocument/completion"{
                    let prefix=&text[text[..byte].trim_end_matches(members::identifier).len()..byte];
                    let mut labels=members::Labels::new();
                    if path.extension().is_some_and(|x|x=="aeth") {
                        if let Ok(session)=self.session(&path) {
                            members::bindings(&session,"",prefix,&mut labels);
                        }
                    } else {
                        for symbol in &index.symbols {
                            if labels.len()>=4096 {break;}
                            if symbol.definition.file==file && symbol.name.starts_with(prefix) {
                                labels.insert(symbol.name.clone(),if symbol.kind.contains("function"){3}else{6});
                            }
                        }
                    }
                    let items=labels.into_iter().map(|(label,kind)|json!({"label":label,"kind":kind})).collect::<Vec<_>>();
                    return reply(json!({"isIncomplete":false,"items":items}));
                }
                let Some(symbol)=index.at(&file,byte)else{return reply(Value::Null);};
                match method{
                    "textDocument/hover"=>reply(json!({"contents":{"kind":"plaintext","value":format!("{}: {}",symbol.name,symbol.type_name)}})),
                    "textDocument/definition"=>reply(location(&symbol.definition)),
                    _ => {
                        let definition = &symbol.definition;
                        let mut hits = BTreeMap::new();
                        for candidate in self.indexes.values().chain(std::iter::once(index)) {
                            for reference in &candidate.references {
                                let target = &candidate.symbols[reference.symbol];
                                if target.definition.file == definition.file && target.definition.start == definition.start &&
                                    target.definition.end == definition.end && target.kind == symbol.kind {
                                    let loc = &reference.location;
                                    hits.insert((&loc.file, loc.start, loc.end), location(loc));
                                }
                            }
                        }
                        if params["context"]["includeDeclaration"].as_bool().unwrap_or(false) {
                            hits.insert((&definition.file, definition.start, definition.end), location(definition));
                        }
                        reply(Value::Array(hits.into_values().collect()))
                    }
                }
            }
            _=>error(-32601,"method not supported"),
        }
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn utf16_position_and_file_uri_round_trip() {
        assert_eq!(byte_at("a😀中x", &json!({"line":0,"character":3})), Some(5));
        let name = format!("aether-lsp-{}-你好 😀%.aeth", std::process::id());
        let path = std::env::temp_dir().join(name);
        let file = std::fs::OpenOptions::new().write(true).create_new(true).open(&path).unwrap();
        drop(file);
        let canonical = std::fs::canonicalize(&path).unwrap();
        let uri = uri_from_path(canonical.to_str().unwrap());
        let decoded = path_from_uri(&uri);
        std::fs::remove_file(path).unwrap();
        assert!(uri.ends_with("%E4%BD%A0%E5%A5%BD%20%F0%9F%98%80%25.aeth"), "{uri}");
        assert!(!uri.starts_with("file://///%3F/"), "{uri}");
        assert_eq!(decoded.as_deref(), Some(canonical.as_path()));
    }

    #[cfg(unix)]
    #[test]
    fn a_backslash_in_a_unix_filename_is_percent_encoded() {
        let path = std::env::temp_dir().join(r"hello\world.aeth");
        let uri = uri_from_path(path.to_str().unwrap());
        assert!(uri.ends_with("/hello%5Cworld.aeth"));
        assert_eq!(path_from_uri(&uri), Some(Resolver::source_path(&path)));
    }

    #[test]
    fn windows_drive_and_unc_uri_spellings() {
        for drive in [r"C:\src\a.aeth", r"\\?\C:\src\a.aeth"] {
            assert_eq!(windows_uri_path(drive), "/C:/src/a.aeth");
        }
        for share in [r"\\server\share\a.aeth", r"\\?\UNC\server\share\a.aeth"] {
            assert_eq!(windows_uri_path(share), "server/share/a.aeth");
        }
    }
    #[test]fn frames_use_byte_length(){let value=json!({"text":"你好"});let mut bytes=vec![];write_message(&mut bytes,&value).unwrap();assert_eq!(read_message(&mut io::Cursor::new(bytes)).unwrap().unwrap(),value);}
}
