"""Run inside an already installed, explicitly selected Aer or QDK environment."""
import json
from importlib.metadata import version
from pathlib import Path
import sys


def aer(root):
    from qiskit import qasm3
    from qiskit_aer import AerSimulator

    simulator = AerSimulator(method="statevector", device="CPU", precision="double",
                             max_parallel_threads=1)
    report = {"qiskit": version("qiskit"), "aer": version("qiskit-aer")}
    for name in ("symbolic", "bound"):
        program = qasm3.loads((root / f"{name}.qasm").read_text())
        if len(program.parameters) != (name == "symbolic"):
            raise AssertionError(name)
        if program.parameters:
            program = program.assign_parameters([1.5707963267948966])
        result = simulator.run(program, seed_simulator=731, shots=4096).result()
        counts = result.get_counts()
        # For balanced outputs, Hoeffding's two-sided bound at 4096 shots
        # gives < 1e-7 false alarms at 0.05 for each independent test.
        if set(counts) != {"00", "01"} or abs(counts["01"] / 4096 - 0.5) > 0.05:
            raise AssertionError(counts)
        report[name] = counts
    return report


def qdk(root):
    import pyqir

    report = {"pyqir": version("pyqir")}
    for name in ("base", "adaptive"):
        text = (root / f"{name}.ll").read_text()
        module = pyqir.Module.from_ir(pyqir.Context(), text)
        entries = [f for f in module.functions if pyqir.is_entry_point(f)]
        ver = [pyqir.qir_major_version(module), pyqir.qir_minor_version(module)]
        if module.verify() is not None or ver != [2, 0] or len(entries) != 1 or entries[0].name != "aether_entry":
            raise AssertionError((name, ver, entries))
        if f'"qir_profiles"="{name}_profile"' not in text or '"irreversible"' not in text:
            raise AssertionError(name)
        report[name] = {"entry": entries[0].name, "version": ver, "llvm_verified": True}
    return report


if __name__ == "__main__":
    print(json.dumps({"aer": aer, "qdk": qdk}[sys.argv[1]](Path(sys.argv[2]))))
