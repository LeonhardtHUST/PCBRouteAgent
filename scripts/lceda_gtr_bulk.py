"""Zero-bias passive sensitivity for the PS-GTR 47 uF part.

Use Poppler pdfimages with the pinned local Murata sheet. Page 1 lists D and J
packaging. The first three plots on page 2 name their common base part.
"""

import subprocess
import tempfile
from pathlib import Path

import numpy as np
from scipy.optimize import brentq, least_squares, minimize_scalar

from . import prepare_lceda_rfsoc as source
from .lceda_coupon_sim import require

PART = "GRM188C80E476ME05D"
PDF_SHA256 = "0964e6ad3c22eb2669185a6809037c3516e22ac797004a8fcdbfddd9dba410a8"
BAND = (1e4, 8e7)
REPRODUCTION_PIXELS = 2
# RGB samples in page order, excluding PPM headers. Calibration is image-specific.
_RASTERS = (
    "0e122f192806c665da099ab4aa61ae355986b5795e949631efbe4f5fb3a857c0",
    "5b953211ee3874fae428c1d1bdae3575ef7a34bd2c771d3a342d14dcab9062b2",
    "1ca1a1e54ca8b29438402295c6adf913094587f575dedcec4d2457db3e9a0feb",
)


def _images(pdf):
    raw = pdf.read_bytes()
    require(source.digest(raw) == PDF_SHA256, "unverified Murata PDF")
    with tempfile.TemporaryDirectory() as tmp:
        # Decode only the bytes just checked, even if the caller replaces the file.
        subprocess.run(["pdfimages", "-f", "2", "-l", "2", "-", str(Path(tmp)/"plot")], input=raw, check=True)
        images = []
        for i, expected in enumerate(_RASTERS):
            ppm = (Path(tmp)/f"plot-{i:03d}.ppm").read_bytes()
            header, _, rgb = ppm.partition(b"\n255\n")
            require(header == b"P6\n456 354" and source.digest(rgb) == expected, "wrong Murata plot or calibration")
            images.append(np.frombuffer(rgb, np.uint8).reshape(354, 456, 3))
    return images


def _trace(image, x):
    # Gray grid and labels cancel. Blue minus red tracks ink coverage on the grid.
    rgb = image[54:272, x].astype(float)
    weight = rgb[:, :, 2]-rgb[:, :, 0]
    require(np.all(weight >= 0) and np.all(weight.sum(0) > 0), "missing or foreign Murata trace")
    return np.arange(54, 272) @ weight / weight.sum(0)


def _bias(image):
    # (47,54) = (0 V,50 uF), (431,271) = (3 V,10 uF). Trace ends at 2.5 V.
    def capacitance(y):
        return (50-40*(y-54)/217)*1e-6

    x = np.arange(47, 368)
    c = capacitance(_trace(image, x))
    effective, stroke = {}, {}
    for v in (.85, 1.8):
        effective[str(v)] = float(np.interp(v, (x-47)/128, c))
        left = int(47+128*v)
        rgb = image[54:272, left:left+2]
        rows = 54+np.where(rgb[:, :, 2] > rgb[:, :, 0])[0]
        stroke[str(v)] = [float(capacitance(rows.max()+.5)), float(capacitance(rows.min()-.5))]
    return dict(ambientC=25, acVrms=.5, frequencyHz=None, effectiveF=effective, strokeRangeF=stroke,
                note="Stroke covers blue pixels in both bracketing columns. Bias-dependent complex Z is unknown.")


def _parameters(values):
    r, l, c, r1, c1, r2, c2, r3, l3, r4, l4, r5, c5, l5 = values.tolist()
    return dict(series=dict(R=r, L=l, C=c),
                parallel=[dict(R=r1, C=c1), dict(R=r2, C=c2), dict(R=r3, L=l3),
                          dict(R=r4, L=l4), dict(R=r5, C=c5, L=l5)])


def _impedance(f, parameters):
    s = 2j*np.pi*f
    p = parameters["series"]
    z = p["R"] + s*p["L"] + 1/(s*p["C"])
    for p in parameters["parallel"]:
        y = 1/p["R"] + s*p.get("C", 0)
        if "L" in p:
            y += 1/(s*p["L"])
        z += 1/y
    return z


def _fit(f, magnitude, esr):
    # Every positive series/parallel RLC realization is passive. Minimize vertical
    # pixel distances on both log plots, which span five and three decades.
    def residual(log_values):
        z = _impedance(f, _parameters(np.exp(log_values)))
        return 217*np.r_[np.log10(abs(z)/magnitude)/5, np.log10(z.real/esr)/3]

    initial = [2e-3, .2e-9, 31e-6, .02, .002, .002, .002, .007, .55e-9, .03, .16e-9, .003, 40e-6, .16e-9]
    result = least_squares(residual, np.log(initial))
    values = np.exp(result.x)
    require(result.success and np.isfinite(values).all() and np.all(values > 0), "invalid Murata passive fit")
    return _parameters(values)


def _errors(f, z, magnitude, esr):
    def compare(ratio, decades):
        relative = abs(ratio-1)
        pixels = abs(np.log10(ratio))*217/decades
        require(pixels.max() <= REPRODUCTION_PIXELS, "Murata model exceeds two pixels on pinned plot")
        return dict(rmsRelative=float(np.sqrt(np.mean(relative**2))), maxRelative=float(relative.max()),
                    worstHz=float(f[relative.argmax()]), maxPixels=float(pixels.max()))

    return dict(samples=len(f), magnitude=compare(abs(z)/magnitude, 5), esr=compare(z.real/esr, 3))


def _resonance(f, magnitude, parameters):
    # Keep the zero of reactance separate from the minimum of |Z| with variable ESR.
    def z(hz):
        return _impedance(hz, parameters)

    low, high = f[0], f[-1]
    minimum = minimize_scalar(lambda hz: abs(z(hz)), bounds=(low, high), method="bounded")
    k = magnitude.argmin()
    require(minimum.success and 0 < k < len(f)-1 and z(low).imag < 0 < z(high).imag,
            "unresolved Murata resonance")
    near = f[magnitude <= magnitude[k]*10**(5/217)]
    return dict(chartMinimumHz=float(f[k]), chartMinimumOhm=float(magnitude[k]), modelMinimumHz=float(minimum.x),
                chartWithinOnePixelHz=[float(near[0]), float(near[-1])],
                modelMinimumOhm=float(minimum.fun), zeroReactanceHz=brentq(lambda hz: z(hz).imag, low, high),
                relativeHz=float(minimum.x/f[k]-1), relativeOhm=float(minimum.fun/magnitude[k]-1))


def load(pdf: Path, frequencies):
    """Return one 0 V model impedance per frequency in Hz and separate bias readings."""
    freq = np.asarray(frequencies)
    require(freq.ndim == 1 and freq.dtype.kind in "iuf" and len(freq) and np.all(freq[1:] > freq[:-1])
            and BAND[0] <= freq[0] and freq[-1] <= BAND[1], "unsorted or out-of-band frequency")
    mag_plot, esr_plot, bias_plot = _images(pdf)
    # Both log plots run from 100 Hz at x=63 to 10 GHz at x=431. Include the
    # first column beyond 80 MHz to bracket the requested band.
    x = np.arange(155, 336)
    f = 100*10**((x-63)/46)
    magnitude = 10**(2-5*(_trace(mag_plot, x)-54)/217)
    esr = 10**(-3*(_trace(esr_plot, x)-54)/217)
    centers = [166, 212, 247, 281, 316]
    train = np.all(abs(x[:, None]-centers) > 4, axis=1)
    parameters = _fit(f[train], magnitude[train], esr[train])
    z = _impedance(f, parameters)

    def check(mask):
        return _errors(f[mask], z[mask], magnitude[mask], esr[mask])

    valley = abs(x-247) <= 4
    info = dict(partNumber=PART, chartPart=PART[:-1], nominalF=47e-6, package="0603", sha256=PDF_SHA256,
                url="https://www.allelcoelec.jp/datasheets.ed/"+PART+".pdf", date="2019-09-13", page=2,
                bandHz=list(BAND), digitizedHz=[float(f[0]), float(f[-1])], usedHz=[float(freq[0]), float(freq[-1])],
                ambientC=25, sweepBiasV=0, sweepAcVrms=None, biasApplied=False, bias=_bias(bias_plot),
                model="Series RLC plus five parallel sections in series. R, L and C in ohms, H and F.",
                parameters=parameters, fit=check(train), holdout=check(~train), holdoutColumns=[[i-4, i+4] for i in centers],
                resonance=dict(_resonance(f[valley], magnitude[valley], parameters), errors=check(valley)),
                reproductionTolerancePixels=REPRODUCTION_PIXELS,
                pixelUncertainty=dict(frequencyFactor=10**(1/46), magnitudeFactor=10**(5/217), esrFactor=10**(3/217),
                                      dcV=1/128, capacitanceF=40e-6/217,
                                      note="One-pixel scales. All pixel checks describe plot reproduction only."),
                limitations=["Typical curves. Page 1 restricts use to mobile devices.",
                             "Phase depends on the fitted circuit. The plots do not determine a unique phase.",
                             "Holdout columns share the same plots. Fixture, AC sweep amplitude and mounting are unknown."],
                productAcceptance=None)
    return _impedance(freq.astype(float), parameters), info
