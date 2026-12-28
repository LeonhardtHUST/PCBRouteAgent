"""Conditional input-amplitude screen for a floating, differentially terminated clock."""

import argparse
import json
from pathlib import Path

import numpy as np

from . import lceda_board_sweep_compare as sweep
from . import prepare_lceda_rfsoc as source
from .lceda_coupon_sim import digest, require

# U9 is labelled XCZU47. These are clock inputs in the frozen design, not VOUT.
PORTS = (("/fpga___DACs/SSMP_DAC_CONN_P", "J14.1", "U9.N5", "DAC_CLK_P_230_N5_N5"),
         ("/fpga___DACs/SSMP_DAC_CONN_N", "J15.1", "U9.N4", "DAC_CLK_N_230_N4_N4"))
ADC_PORTS = (("/fpga___ADCs/SSMP_ADC_CONN_P", "J9.1", "U9.AD5", "ADC_CLK_P_225_AD5_AD5"),
             ("/fpga___ADCs/SSMP_ADC_CONN_N", "J13.1", "U9.AD4", "ADC_CLK_N_225_AD4_AD4"))
# DS889 table 6 lists only Dual ADC tiles for the board's ZU47DR.
INPUTS = {"dac": (PORTS, 500e6, 10e9), "adc-dual": (ADC_PORTS, 1e9, 5e9)}
DS926 = "https://docs.amd.com/r/en-US/ds926-zynq-ultrascale-plus-rfsoc/RF-Converters-Clocking-Characteristics"


def differential(positive, negative):
    """Matched sources, unit differential incident voltage and 100 ohms between the two outputs.

    A 100-ohm bridge on two 50-ohm lines reflects only common mode.
    Solve that feedback before taking the terminal voltage difference.
    """
    p, n = (np.asarray(x, complex) for x in (positive, negative))
    require(p.shape == n.shape and p.shape[-1:] == (4,) and np.isfinite([p, n]).all(), "invalid S pair")
    den = 2 - p[..., 3] - n[..., 3]
    require(np.all(abs(den) > 1e-10), "singular common mode")
    reflected = .5 * (p[..., 1] - n[..., 1]) / den
    return .5 * (p[..., 1] + n[..., 1]) + (p[..., 3] - n[..., 3]) * reflected


def aperture(hz, gain):
    """Necessary incident differential peak-to-peak range under a sinusoidal excitation."""
    require(np.all(np.isfinite(hz) & (hz > 0)) and np.all(np.isfinite(gain) & (gain > 0)), "invalid frequency or gain")
    # DS926 table 3, ZU4xDR. Peak derivative bounds any measured edge slew from above.
    return np.maximum(.9, 4e9 / (np.pi * hz)) / gain, 2.8 / gain


def screen(folder, expected, mode="dac"):
    report = folder / "report.json"
    require(digest(report) == expected, "unreviewed sweep")
    pcb = source.frozen(source.SOURCE / "bpm_dfe.kicad_pcb", source.PCB_HASH)
    board, models, checks = sweep.load(folder)
    require(not board["board"]["ratlines"] and not board["board"]["drcCategories"], "unclean snapshot")
    legs = []
    ports, lower, upper = INPUTS[mode]
    for net, start, end, function in ports:
        label = f'(pinfunction "{function}")'
        require(pcb.count(label) == 1 and f'(net "{net}")' in pcb.split(label)[0].rsplit('(pad "', 1)[1],
                "unconfirmed clock pin function")
        key = net, "signal", (start, end)
        require(key in models and len(board["nets"][net]["models"]) == 1, "unconfirmed clock endpoints")
        legs.append(models[key][2])
    fs = sweep.circuit.FS
    mask = (fs >= lower) & (fs <= upper)
    require(mask.any(), "no samples in clock input range")
    h = differential(*legs)[:, mask]
    low, high = aperture(fs[mask], abs(h))
    rows = []
    for k, f in enumerate(fs[mask]):
        rows.append(dict(hz=float(f), gain=float(abs(h[0, k])), minIncidentVpp=float(low[0, k]),
                         maxIncidentVpp=float(high[0, k]), emptyInterval=bool(low[0, k] > high[0, k])))
    return dict(inputs=board["evidence"], sweep=expected, source=source.PCB_HASH, ports=ports,
                mode=mode, bypassRangeHz=[lower, upper],
                spec=DS926, table=3, samples=rows, checks=checks,
                maxGainComplexDifference=float(max(abs(h[0]-h[2]))),
                refinement=float(max(abs(h[1]-h[2]))), productAcceptance=None,
                assumptions=["ZU4xDR clock input, PLL bypass. No inference of actual clock frequency or speed grade.",
                             "50 ohm sources, ideal external AC coupling, floating 100 ohm differential on-die load.",
                             "Plane models of two uncoupled legs. No package, jitter, DC bias or connector model.",
                             "0.9 to 2.8 Vpp differential. Sinusoidal peak slope >= 4 V/ns is necessary only."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sweep", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--mode", choices=INPUTS, default="dac")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    data = screen(args.sweep, args.sha256, args.mode)
    with args.out.open("x") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
