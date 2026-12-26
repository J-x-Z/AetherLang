// Linear dispatch over 32-bit structured buffers. Constant slot 0 is the count.
cbuffer Params : register(b0) {
    uint count;
    uint gain;
    uint bias;
    uint mask;
};
StructuredBuffer<uint> foreground : register(t0);
StructuredBuffer<uint> background : register(t1);
RWStructuredBuffer<uint> result : register(u0);

[numthreads(64, 1, 1)]
void main(uint3 tid : SV_DispatchThreadID) {
    uint i = tid.x;
    if (i < count) {
        const uint shift = 2u + 1u;
        uint value = foreground[i] * gain + bias;
        uint bits = (value ^ background[i]) & mask;
        result[i] = (bits >> shift) + i * 1u;
    }
}
