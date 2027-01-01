"""Independent ngspice AC sweep of two uncoupled, ordered pi ladders."""

import math
import subprocess
from numbers import Integral, Real
from pathlib import Path

import numpy as np

if __package__:
    from .lceda_ladder import _series
else:
    from lceda_ladder import _series


def _value(value):
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value) or value < 0:
        raise ValueError("expected a finite, nonnegative passive component value")
    return float(value)


def _path(deck, sections, prefix, start):
    a = start
    for i, section in enumerate(sections, 1):
        if not isinstance(section, dict):
            raise ValueError("expected a pi section")
        r, l, c = (_value(section.get(key)) for key in ("resistanceOhm", "inductanceH", "capacitanceF"))
        if not (r or l):
            raise ValueError("missing series impedance")
        b = f"{prefix}{i}"
        _series(deck, b, a, b, r, l)
        if c:
            deck.extend([f"C{b}a {a} 0 {c / 2}", f"C{b}b {b} 0 {c / 2}"])
        a = b
    return a


def solve(out: Path, signal: list[dict], power: list[dict], device: dict, *, source_ohm: float, source_h: float) -> dict:
    """Sweep two 50-ohm ports and the PDN load impedance in a new directory.

    Power sections run from load to source. The optional device stub runs
    from the specified power node (0 at load) to the bypass capacitor.
    The exact 30 MHz PDN cutoff is sampled separately. Only the signal
    results are applicable above that frequency for the biased device.
    """
    if not all(isinstance(path, list) and path for path in (signal, power)) or not isinstance(device, dict):
        raise ValueError("expected nonempty signal and power paths and a device")
    tap, stub = device.get("tapIndex", 0), device.get("stub", [])
    if isinstance(tap, bool) or not isinstance(tap, Integral) or not 0 <= tap <= len(power) or not isinstance(stub, list):
        raise ValueError("invalid bypass tap or stub")
    esr, esl, cap = (_value(device.get(key)) for key in ("esrOhm", "eslH", "capacitanceF"))
    if not cap:
        raise ValueError("expected a positive bypass capacitance")

    deck = ["* Signal and PDN sweep", "Vdrive drive 0 DC 0 AC 1", "Rdrive drive s0 50"]
    end = _path(deck, signal, "s", "s0")
    deck.extend([f"Rload {end} 0 50", "Itest 0 p0 DC 0 AC 1"])
    source = _path(deck, power, "p", "p0")
    _series(deck, "source", source, "0", _value(source_ohm), _value(source_h))
    bypass = _path(deck, stub, "b", f"p{int(tap)}")
    _series(deck, "dev", bypass, "dev", esr, esl)
    write = f"wrdata result.dat v(s0) v({end}) v(p0)"
    deck.extend([
        f"Cdev dev 0 {cap}", ".control", "set numdgt=16", "set wr_singlescale", "ac dec 20 10000 1e9", write,
        "set appendwrite", "ac lin 1 30e6 30e6", write, "quit", ".endc", ".end",
    ])
    out.mkdir(parents=True, exist_ok=False)
    (out / "ladder.cir").write_text("\n".join(deck) + "\n")
    with (out / "ngspice.log").open("w") as log:
        subprocess.run(["ngspice", "-n", "-b", "ladder.cir"], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=30)

    # ngspice can exit successfully on a failed control command.
    rows = np.loadtxt(out / "result.dat", comments=None)
    if rows.shape != (102, 7) or not np.isfinite(rows).all() or rows[-1, 0] != 30e6:
        raise ValueError(f"invalid ngspice sweep or missing 30 MHz sample in {out}")
    if not np.allclose(rows[:-1, 0], np.logspace(4, 9, 101), rtol=1e-12, atol=0):
        raise ValueError(f"invalid ngspice sweep in {out}")
    rows = rows[rows[:, 0].argsort()]
    first, last, load = (rows[:, 1::2] + 1j * rows[:, 2::2]).T
    with np.errstate(over="raise", invalid="raise"):
        return dict(hz=rows[:, 0], s11=2 * first - 1, s21=2 * last, z=load)
