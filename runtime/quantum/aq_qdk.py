"""Only generated Q# is evaluated. Never take an expression from the wire."""

from qdk import qsharp as qs
import pyqir
from portable import ROTATION, angle, checked, fields, histogram, integer, pure, require, unitary


def probe():
    qs.init()


def body(c):
    lines = []
    ops = dict(
        h="H",
        x="X",
        y="Y",
        z="Z",
        s="S",
        sdg="Adjoint S",
        rx="Rx",
        ry="Ry",
        rz="Rz",
        cx="CNOT",
        cz="CZ",
        swap="SWAP",
        reset="Reset",
    )
    for g in c["gates"]:
        wires = [f"q[{w}]" for w in g["q"]]
        if g["op"] == "mz":
            line = f"let b{g['bit']} = M({wires[0]});"
        else:
            if g["op"] in ROTATION:
                wires.insert(0, format(angle(g, c), ".17e"))
            line = f"{ops[g['op']]}({', '.join(wires)});"
        if "when" in g:
            bit, value = g["when"]
            line = f"if b{bit} == {['Zero', 'One'][value]} {{ {line} }}"
        lines.append(line)
    return "\n".join(lines)


def source(c, base=False):
    n = c["qubits"]
    op = body(c)
    if c["bits"]:
        result = [f"b{i}" for i in range(c["bits"])]
        op += "\nResetAll(q);"
    else:
        measure = "M" if base else "MResetZ"
        result = [f"{measure}(q[{i}])" for i in range(n)]
    return f"operation Main() : Result[] {{\nuse q = Qubit[{n}];\n{op}\nreturn [{', '.join(result)}];\n}}"


def readback(n):
    # Allocation order is most-significant first in StateDump.
    dense = qs.dump_machine().as_dense_state()
    require(len(dense) == 1 << n, "QDK state length", 44)
    return [dense[int(format(i, f"0{n}b")[::-1], 2)] for i in range(1 << n)]


def prepare(c):
    unitary(c)
    n = c["qubits"]
    qs.init()
    qs.eval("operation Bound(q : Qubit[]) : Unit is Adj + Ctl {\n" + body(c) + "\n}")
    qs.eval(f"use r = Qubit[{n}];")

    def evaluate():
        qs.eval("ResetAll(r); Bound(r);")
        return readback(n)

    return evaluate


def sample(c, shots, seed):
    qs.init()
    qs.eval(source(c))
    rows = qs.run("Main()", shots, type="sparse", seed=seed)
    return histogram([[int(b == qs.Result.One) for b in row] for row in rows], c["bits"] or c["qubits"])


def extension(x, m):
    if x["extension"] == "qdk.qir.v1":
        fields(x, ["extension", "program"], ["profile"])
        require(x.get("profile", "base") == "base", "only the Base profile is supported", 42)
        c = checked(x["program"], m)
        unitary(c)
        qs.init(target_profile=qs.TargetProfile.Base)
        text = source(c, base=True)
        qs.eval(text)
        ir = str(qs.compile("Main()"))
        module = pyqir.Module.from_ir(pyqir.Context(), ir)
        require(
            module.verify() is None
            and sum(pyqir.is_entry_point(f) for f in module.functions) == 1
            and pyqir.qir_major_version(module) == 1
            and "__quantum__qis__m__body" in ir,
            "invalid QIR output",
            44,
        )
        return dict(
            kind="qir",
            profile="base",
            qsharp=text,
            verified=True,
            version=[pyqir.qir_major_version(module), pyqir.qir_minor_version(module)],
        ), ir.encode()
    fields(x, ["extension", "program", "adjoint", "controlled"])
    c = checked(x["program"], m)
    unitary(c)
    require(type(x["adjoint"]) is bool and type(x["controlled"]) is bool, "invalid functor flags")
    n = c["qubits"]
    width = integer(n + int(x["controlled"]), 1, 16, "transformed width")
    qs.init()
    definition = "operation Body(q : Qubit[]) : Unit is Adj + Ctl {\n" + body(c) + "\n}"
    qs.eval(definition)
    call = ("Adjoint " if x["adjoint"] else "") + "Body"
    setup = f"use r = Qubit[{width}]; "
    if x["controlled"]:
        command = f"H(r[{n}]); Controlled {call}([r[{n}]],r[0..{n - 1}]);"
    else:
        command = f"{call}(r);"
    qs.eval(setup + command)
    return dict(
        kind="pure", dtype="<c16", shape=[1 << width], qsharp=definition + "\n" + setup + command
    ), pure(readback(width), width)
