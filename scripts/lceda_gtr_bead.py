"""Check the zero-bias MPZ1608S221ATA00 model for the two RF24 GTR input beads.

Run with the benchmark Python and ngspice. RF24 establishes part identities
and terminals only. Each impedance describes one isolated two-terminal part.
"""

import argparse
import json
import subprocess
from pathlib import Path

import numpy as np

from . import lceda_gtr_pins as pins
from . import lceda_gtr_supply as gtr
from . import lceda_transition_supply as supply
from .lceda_coupon_sim import digest, require

PART = "MPZ1608S221ATA00"
TDK = "https://product.tdk.com/system/files/dam/"
MODEL = TDK + "technicalsupport/tvcl/pdf/emc_beads_com_power_mpz1608_ecm.pdf#page=1"
CATALOG = TDK + "doc/product/emc/emc/beads/catalog/beads_commercial_power_mpz1608_en.pdf#page=2"
R1, L1, C1, R2 = 260., 1e-6, .58e-12, .039
GRID = np.r_[gtr.GRID, 100e6]  # Add the catalogue test point to the bypass sweep.


def bind(parts, folder):
    """Keep the regulator and feedback conflicts found by the full pin audit."""
    audit = pins.audit(parts, folder)
    beads = {}
    for regulator, branch in audit["regulators"].items():
        ref = branch["inputBead"]
        part = parts[ref]
        pads = sorted(part["pads"], key=lambda p: p["number"])
        require(part["footprint"] == "my-footprints:FB0603" and part["properties"] == {
            "MFG.#1": "TDK", "PART_NUMBER": PART, "Value": "MPZ1608S221AT",
            "ALTIUM_VALUE": "220 OHMS/100MHz", "Description": "MPZ1608S221AT 220 OHMS/100MHz",
            "PART DESC": "Ferite Bead 220 Ohms/100 MHZ 2.2A Type 0603",
        } and part["excluded"] == "no supported passive model" and part["nominalSI"] is None
            and [(p["layer"], p["pinFunction"]) for p in pads] == [(1, "1_1"), (1, "2_2")],
            "unverified TDK input bead at " + ref)
        beads[ref] = dict(regulator=regulator, pads=pads, footprint=part["footprint"], properties=part["properties"])
    ids = [p["id"] for b in beads.values() for p in b["pads"]]
    require(all(ids) and len(set(ids)) == 4, "ambiguous bead terminals")
    return beads, audit


def impedance(hz):
    """R2 in series with the parallel R1, L1 and C1. Include the DC limit."""
    s = 2j*np.pi*hz
    return R2 + s*L1/(1+s*L1*(1/R1+s*C1))


def compare(table):
    require(table.shape == (len(GRID), 3) and np.isfinite(table).all()
            and np.allclose(table[:, 0], GRID, rtol=1e-12, atol=0), "invalid bead sweep")
    z = impedance(GRID)
    spice = table[:, 1] + 1j*table[:, 2]
    error = float(abs(spice/z-1).max())
    require(error < supply.SPICE_TOLERANCE, "bead impedance mismatch")
    magnitude = float(abs(z[-1]))
    require(GRID[-1] == 100e6 and 220*.75 <= magnitude <= 220*1.25 and 0 < impedance(0).real <= .050,
            "model outside TDK catalogue values")
    return dict(ngspicePoints=len(GRID), maxNgspiceRelative=error, magnitude100MHzOhm=magnitude,
                modelDcOhm=impedance(0).real)


def sweep(out):
    # Independent SPICE transcription in the published units. AC 1 A is a
    # normalization, with terminal 2 used as the voltage datum.
    deck = """* MPZ1608S221ATA00, isolated small-signal model
Itest 0 port DC 0 AC 1
L1 port mid 1u
R1 port mid 260
C1 port mid 0.5800p
R2 mid 0 0.039
.control
set numdgt=16
set wr_singlescale
foreach f """ + " ".join(map(str, GRID)) + """
ac lin 1 $f $f
wrdata bead.dat v(port)
set appendwrite
end
quit
.endc
.end
"""
    out.mkdir(parents=True, exist_ok=False)
    (out/"bead.cir").write_text(deck)
    with (out/"ngspice.log").open("w") as log:
        subprocess.run(["ngspice", "-n", "-b", "bead.cir"], cwd=out, stdout=log,
                       stderr=subprocess.STDOUT, check=True, timeout=60)
    return compare(np.loadtxt(out/"bead.dat"))


def simulate(root, folder, out):
    geometry = supply.load.geometry
    modules = (pins, gtr, supply, supply.load, supply.source, supply.native, geometry, geometry.native, geometry.readback)
    programs = [Path(__file__), *(Path(m.__file__) for m in modules)]
    hashes = {p.name: digest(p) for p in programs}
    text, raw, inputs = supply.stage(root, None, None)
    data, stack, order, _, proof = geometry.extract(text.decode(), json.loads(raw))
    require(inputs["pcb"] == proof["pcb"] and not proof["ratlines"] and not proof["drcCategories"],
            "unverified RF24 readback")
    parts = supply.load.bind(supply.source.source_board(), text.decode(), data, stack, order)
    beads, audit = bind(parts, folder)
    summary = sweep(out)
    z = impedance(GRID)
    require(supply.stage(root, None, None) == (text, raw, inputs) and hashes == {p.name: digest(p) for p in programs},
            "changed RF24 evidence or programs")
    report = dict(inputs=inputs, programs=hashes, beads=beads, audit=audit,
                  model=dict(partNumber=PART, url=MODEL, date="2026-02-27", topology="(L1 || R1 || C1) + R2",
                             R1Ohm=R1, L1H=L1, C1F=C1, R2Ohm=R2, biasA=0),
                  catalogue=dict(url=CATALOG, date="2026-11-30", nominal100MHzOhm=220, tolerancePercent=25,
                                 maxDcOhm=.050, ratedCurrentA=2.2, deratingFromProductTemperatureC=85),
                  ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
                  relativeTolerance=supply.SPICE_TOLERANCE, summary=summary,
                  frequenciesHz=GRID.tolist(), realOhm=z.real.tolist(), imagOhm=z.imag.tolist(),
                  outputs={name: digest(out/name) for name in ("bead.cir", "bead.dat", "ngspice.log")},
                  operatingCurrentA=None, productAcceptance=None,
                  limitations=[
                      "TDK table and indexed circuit description transcribed manually. No archived PDF or image check.",
                      "One isolated zero-bias model. No measured error bound, bias, mounting or thermal response.",
                      "No FB9/FB10, active regulator, board or load model. U6 and U2 conflicts remain open."])
    (out/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "folder", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    print(simulate(**vars(parser.parse_args())))
