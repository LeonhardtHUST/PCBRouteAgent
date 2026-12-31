"""PCB first-order estimates. See references for applicability and PDF page numbers."""
from cmath import isfinite as finite_complex
from math import isfinite, log, pi, sqrt


def _positive(*values: float) -> None:
    if any(isinstance(v, bool) or not isfinite(v) or v <= 0 for v in values):
        raise ValueError("expected finite positive physical inputs")


def microstrip_ohm(w_mm: float, t_mm: float, h_mm: float, dk: float) -> float:
    """TL 13.2. Rectangular surface trace with air above."""
    _positive(w_mm, t_mm, h_mm, dk)
    z = 87 * log(5.98 * h_mm / (0.8 * w_mm + t_mm)) / sqrt(dk + 1.41)
    _positive(z)
    return z


def stripline_ohm(w_mm: float, t_mm: float, h_mm: float, dk: float) -> float:
    """TL 14.2. Equal dielectric thickness h on EACH side."""
    _positive(w_mm, t_mm, h_mm, dk)
    z = 60 * log(4 * (2 * h_mm + t_mm) / (0.67 * pi * (0.8 * w_mm + t_mm))) / sqrt(dk)
    _positive(z)
    return z


def delay_ps(length_mm: float, er_eff: float) -> float:
    """TL 2.2, 11.1. One-way delay in a uniform section."""
    _positive(length_mm, er_eff)
    return length_mm * sqrt(er_eff) / 0.299792458


def crosstalk_ratios(coupled_ps: float, rise_ps: float, cm_over_c: float, lm_over_l: float) -> tuple[float, float]:
    """SI 10.17, 10.20–22. NEXT and signed FEXT for weak coupling and matched lines."""
    _positive(coupled_ps, rise_ps)
    if not (0 <= cm_over_c < 1 and 0 <= lm_over_l < 1):
        raise ValueError("expected nonnegative coupling ratios below unity")
    td_over_tr = coupled_ps / rise_ps
    near = (cm_over_c + lm_over_l) * min(1, 2 * td_over_tr) / 4
    far = (cm_over_c - lm_over_l) * td_over_tr / 2
    return near, far


def target_mohm(noise_mv: float, step_a: float) -> float:
    """P1 1.1. Use the transient budget left after DC drop and regulation."""
    _positive(noise_mv, step_a)
    return noise_mv / step_a


def ccm_buck_capacitive_vpp(ripple_pp_a: float, period_s: float, effective_f: float) -> float:
    """POWER.RIPPLE.BUCK.001. Ideal capacitor only, triangular ripple, steady CCM."""
    _positive(ripple_pp_a, period_s, effective_f)
    ripple = ripple_pp_a * period_s / (8 * effective_f)
    _positive(ripple)
    return ripple


def srf_mhz(loop_nh: float, effective_nf: float) -> float:
    """P2 2.18. Series resonance of one mounted RLC branch."""
    _positive(loop_nh, effective_nf)
    return 1000 / (2 * pi * sqrt(loop_nh * effective_nf))


def shunt_ohm(s21: complex) -> complex:
    """P3 3.25. Linear complex S21, shunt-through fixture, two 50-ohm ports."""
    if not finite_complex(s21) or abs(s21) > 1 or s21 == 1:
        raise ValueError("expected passive linear S21 with a finite impedance")
    return 25 * s21 / (1 - s21)
