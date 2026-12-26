cbuffer Region : register(b0) { uint count; }
StructuredBuffer<uint> a : register(t0);
StructuredBuffer<uint> b : register(t1);
RWStructuredBuffer<uint> dst : register(u0);
[numthreads(64,1,1)]
void main(uint3 tid : SV_DispatchThreadID) {
    uint i = tid.x;
    if (i < count) {
        uint large = 0u - 1u;
        dst[i] = ((a[i] ^ large) + (b[i] << 3u)) % 13u;
    }
}
