// AWP1. An invocation owns BOTH amplitudes in one pair. In particular,
// SWAP touches only indices with control=1 and target=0. Every cross-group
// dependency ends at a dispatch boundary.
@group(0) @binding(0) var<storage,read> plan: array<u32>;
@group(0) @binding(1) var<storage,read_write> psi: array<vec2f>;
@group(0) @binding(2) var<storage,read_write> partial: array<vec2f>;
@group(0) @binding(3) var<uniform> stage: vec4u;
var<workgroup> scratch: array<vec2f,64>;
fn insertBit(i:u32,bit:u32)->u32 { return i + (i & ~(bit-1u)); }
fn complexMul(a:vec2f,b:vec2f)->vec2f {
    return vec2f(a.x*b.x-a.y*b.y,a.x*b.y+a.y*b.x);
}
fn entry(i:u32)->vec2f {
    return vec2f(bitcast<f32>(plan[i]),bitcast<f32>(plan[i+1u]));
}
@compute @workgroup_size(64)
fn initialize(@builtin(workgroup_id) group:vec3u,@builtin(local_invocation_index) lane:u32) {
    let width=1u<<plan[1];
    let groups=plan[4];
    let item=group.x/groups;
    let start=item*width;
    let basis=(plan[8]+item)&(width-1u);
    for(var j=(group.x%groups)*64u+lane;j<width;j+=groups*64u) {
        psi[start+j]=vec2f(select(0.0,1.0,j==basis),0.0);
    }
}
@compute @workgroup_size(64)
fn gate(@builtin(workgroup_id) group:vec3u,@builtin(local_invocation_index) lane:u32) {
    let width=1u<<plan[1];
    let groups=plan[4];
    let start=(group.x/groups)*width;
    let base=16u+12u*stage.x;
    let bit=plan[base];
    let ctrl=plan[base+1u];
    let toggle=plan[base+2u];
    let a=entry(base+4u); let b=entry(base+6u);
    let c=entry(base+8u); let d=entry(base+10u);
    for(var j=(group.x%groups)*64u+lane;j<width/2u;j+=groups*64u) {
        let i=insertBit(j,bit);
        if ((i&ctrl)==ctrl) {
            let u=start+i; let v=start+(i^toggle);
            let x=psi[u]; let y=psi[v];
            psi[u]=complexMul(a,x)+complexMul(b,y);
            psi[v]=complexMul(c,x)+complexMul(d,y);
        }
    }
}
@compute @workgroup_size(64)
fn probability(@builtin(workgroup_id) group:vec3u,@builtin(local_invocation_index) lane:u32) {
    let width=1u<<plan[1];
    let groups=plan[4];
    let start=(group.x/groups)*width;
    let mask=plan[5];
    var totals=vec2f(0.0);
    for(var j=(group.x%groups)*64u+lane;j<width/2u;j+=groups*64u) {
        let i=start+insertBit(j,mask);
        let a=psi[i]; let b=psi[i+mask];
        totals+=vec2f(dot(a,a),dot(b,b));
    }
    scratch[lane]=totals;
    workgroupBarrier();
    for(var stride=32u;stride>0u;stride>>=1u) {
        if(lane<stride){ scratch[lane]+=scratch[lane+stride]; }
        workgroupBarrier();
    }
    if(lane==0u) { partial[group.x]=scratch[0]; }
}
