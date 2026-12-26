/* The compiler owns names, nesting rules and protocol semantics. Expat only
 * handles XML syntax. No DTD, custom entities, filesystem or network access. */
#include <expat.h>
#include <stdint.h>
#include <string.h>

extern const char *aw_xml_begin(void *, const char *, const char **, uint32_t);
extern const char *aw_xml_end(void *);

typedef struct {
    XML_Parser parser;
    void *context;
    const char *issue;
    int text;
} Reader;

static void stop(Reader *r, const char *reason) {
    if (!r->issue) r->issue = reason;
    XML_StopParser(r->parser, XML_FALSE);
}
static void XMLCALL begin(void *opaque, const char *tag, const char **attrs) {
    Reader *r = opaque;
    if (r->issue) return;
    const char *issue = aw_xml_begin(r->context,tag,attrs,(uint32_t)XML_GetCurrentLineNumber(r->parser));
    if (issue) { stop(r, issue); return; }
    r->text = !strcmp(tag,"copyright") || !strcmp(tag,"description");
}
static void XMLCALL end(void *opaque, const char *tag) {
    Reader *r = opaque;
    (void)tag;
    if (r->issue) return;
    r->text = 0;
    const char *issue = aw_xml_end(r->context);
    if (issue) stop(r, issue);
}
static void XMLCALL characters(void *opaque, const char *text, int size) {
    Reader *r = opaque;
    if (r->text || r->issue) return;
    for (int i=0; i<size; ++i) {
        if (text[i]!=' ' && text[i]!='\t' && text[i]!='\r' && text[i]!='\n') {
            stop(r, "unexpected text in protocol"); return;
        }
    }
}
static void XMLCALL doctype(void *r, const char *name, const char *sys, const char *pub, int subset) {
    (void)name; (void)sys; (void)pub; (void)subset;
    stop(r, "DOCTYPE is not supported");
}
const char *aw_read_xml(void *opaque, const char *input, uint32_t bytes, uint32_t *line) {
    Reader r = {XML_ParserCreate("UTF-8"),opaque,NULL,0};
    if (!r.parser) return "cannot allocate XML parser";
    XML_SetUserData(r.parser,&r);
    XML_SetElementHandler(r.parser,begin,end);
    XML_SetCharacterDataHandler(r.parser,characters);
    XML_SetStartDoctypeDeclHandler(r.parser,doctype);
    if (XML_Parse(r.parser,input,(int)bytes,XML_TRUE)!=XML_STATUS_OK && !r.issue)
        r.issue=XML_ErrorString(XML_GetErrorCode(r.parser));
    *line=(uint32_t)XML_GetCurrentLineNumber(r.parser);
    XML_ParserFree(r.parser);
    return r.issue;
}
