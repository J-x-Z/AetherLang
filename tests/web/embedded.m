// Minimum macOS host. A fresh, non-persistent WebView for each page.
// clang -fobjc-arc -framework AppKit -framework WebKit tests/web/embedded.m -o "$OUT"
// "$OUT" http://127.0.0.1:8000/ /absolute/dir/offline
#import <AppKit/AppKit.h>
#import <WebKit/WebKit.h>
#include <stdio.h>

static void pump(double seconds) {
    NSDate *until=[NSDate dateWithTimeIntervalSinceNow:seconds];
    while([until timeIntervalSinceNow]>0) {
        NSEvent *event=[NSApp nextEventMatchingMask:NSEventMaskAny untilDate:until
                                    inMode:NSDefaultRunLoopMode dequeue:YES];
        if(event) [NSApp sendEvent:event];
        [NSApp updateWindows];
    }
}
static id js(WKWebView *view,NSString *code) {
    __block BOOL completed=NO;
    __block id value=nil;
    [view evaluateJavaScript:code completionHandler:^(id v,NSError *error) {
        if(!error)value=v;
        completed=YES;
    }];
    for(int i=0;i<100 && !completed;i++)pump(.02);
    return value;
}
static BOOL run(NSWindow *window,NSString *name,NSURL *url) {
    WKWebViewConfiguration *cfg=[WKWebViewConfiguration new];
    cfg.websiteDataStore=WKWebsiteDataStore.nonPersistentDataStore;
    if (@available(macOS 14.0,*)) cfg.preferences.inactiveSchedulingPolicy=WKInactiveSchedulingPolicyNone;
    WKWebView *view=[[WKWebView alloc] initWithFrame:window.contentView.bounds configuration:cfg];
    [window.contentView addSubview:view];
    if(url.isFileURL) [view loadFileURL:url allowingReadAccessToURL:url];
    else [view loadRequest:[NSURLRequest requestWithURL:url]];
    NSDictionary *keys=@{@"fit":@"slope",@"lab":@"probability",@"mote":@"ticks"};
    NSDictionary *actions=@{
        @"fit":@"document.getElementById('down').click()",
        @"lab":@"(()=>{const t=document.getElementById('theta');t.value=0;t.dispatchEvent(new Event('input'));})()",
        @"mote":@"document.querySelector('[data-form=\"1\"]').click()"};
    NSString *read=[NSString stringWithFormat:@"document.getElementById('%@')?.textContent",keys[name]];
    NSString *first=nil,*after=nil;
    const BOOL fit=[name isEqual:@"fit"], lab=[name isEqual:@"lab"];
    BOOL changed=NO;
    for(int i=0;i<100;i++) {
        pump(.1);
        NSString *value=js(view,read);
        if(![value isKindOfClass:NSString.class]||!value.length||[value isEqual:@"—"]||[value isEqual:@"0"])continue;
        if(!first){
            first=value;
            js(view,actions[name]);
            continue;
        }
        after=value;
        changed=fit ? (first.doubleValue>0 && after.doubleValue<0) :
            lab ? (first.doubleValue>70 && fabs(after.doubleValue-50)<.002) :
            (after.integerValue>first.integerValue &&
             [js(view,@"document.getElementById('shape').textContent") isEqual:@"月兔"]);
        if(changed)break;
    }
    NSString *problem=js(view,@"document.getElementById('problem')?.textContent");
    BOOL passed=changed && !problem.length && [js(view,@"document.visibilityState") isEqual:@"visible"];
    NSDictionary *row=@{@"name":name,@"mode":url.scheme,@"first":first?:@"",@"after":after?:@"",
        @"error":problem?:@"",@"passed":@(passed),
        @"occlusion":@(window.occlusionState),@"visible":js(view,@"document.visibilityState")?:@"", @"ua":js(view,@"navigator.userAgent")?:@""};
    NSData *data=[NSJSONSerialization dataWithJSONObject:row options:0 error:nil];
    fwrite(data.bytes,1,data.length,stdout);fputc('\n',stdout);fflush(stdout);
    [view stopLoading];[view removeFromSuperview];
    return passed;
}
int main(int argc,char **argv) {
    @autoreleasepool {
        if(argc!=3)return 2;
        NSApplication *app=[NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyAccessory];
        [app finishLaunching];
        NSWindow *window=[[NSWindow alloc] initWithContentRect:NSMakeRect(0,0,390,780)
            styleMask:NSWindowStyleMaskBorderless backing:NSBackingStoreBuffered defer:NO];
        // A fully occluded page must leave the fixed-step simulation asleep.
        window.level=NSFloatingWindowLevel;
        window.ignoresMouseEvents=YES;
        [window setFrameOrigin:NSScreen.mainScreen.visibleFrame.origin];
        [window orderFrontRegardless];
        NSURL *host=[NSURL URLWithString:@(argv[1])];
        NSURL *folder=[NSURL fileURLWithPath:@(argv[2]) isDirectory:YES];
        if(![host.host isEqual:@"127.0.0.1"] || ![host.scheme isEqual:@"http"])return 2;
        int failures=0;
        for(NSString *key in @[@"fit",@"lab",@"mote"]){
            @autoreleasepool {
                NSURL *url=[NSURL URLWithString:[key stringByAppendingString:@"/?baseline"] relativeToURL:host];
                if(!run(window,key,url.absoluteURL))failures++;
                NSURL *file=[folder URLByAppendingPathComponent:[key stringByAppendingString:@".html"]];
                if(!run(window,key,file))failures++;
            }
        }
        [window orderOut:nil];
        return failures?1:0;
    }
}
