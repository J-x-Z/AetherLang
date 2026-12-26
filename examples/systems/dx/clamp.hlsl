cbuffer Region : register(b0) { uint count; uint ceiling; }
StructuredBuffer<uint> data : register(t0);
RWStructuredBuffer<uint> dst : register(u0);
[numthreads(64,1,1)]
void main(uint3 tid : SV_DispatchThreadID) {
    if (tid.x >= count) return;
    dst[tid.x] = min(ceiling, data[tid.x] / 7u);
}
