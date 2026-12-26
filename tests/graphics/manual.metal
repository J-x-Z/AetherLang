#include <metal_stdlib>
using namespace metal;
// Independent hand-written reference for a packed BGRA foreground with an
// exact gamma-2 transfer, nearest 2x expansion, premultiplication and over.
kernel void aether_main(device const uint *p [[buffer(0)]],
                        device const uchar4 *src [[buffer(1)]],
                        device const uchar4 *base [[buffer(2)]],
                        device uchar4 *dst [[buffer(3)]],
                        device uint *meta [[buffer(4)]], uint i [[thread_position_in_grid]]) {
    if (i>=p[10]*p[11]) return;
    const uint x=i%p[10]+p[8], y=i/p[10]+p[9];
    const uint4 fg=uint4(src[(y/2)*p[3]+x/2].bgra);
    const uint4 bg=uint4(base[y*p[7]+x]);
    const uint3 linear=(fg.rgb*fg.rgb+127)/255;
    const uint4 premul=uint4((linear*fg.a+127)/255,fg.a);
    const uint4 result=premul+(bg*(255-fg.a)+127)/255;
    dst[y*p[6]+x]=uchar4(min(result,255u));
}
