OPENQASM 3.0;
include "stdgates.inc";
input float[64] p0;
bit[2] c;
qubit[3] q;
ry(p0) q[0];
cx q[0], q[2];
c[0] = measure q[0];
if (c[0]) {
    x q[2];
    ry(-p0) q[1];
    if (c[0] == 1) {
        rz(pi/4) q[1];
    }
}
reset q[0];
c[1] = measure q[2];
