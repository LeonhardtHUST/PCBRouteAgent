"""Compare upstream AX16 Rev 0.6 studies in runs/lceda/benchmarks/{nova,replay}.

Run after eval_rev06_compare.study(power) and study(serial) in replay/sim.
Only reads the two trees. A match measures reproducibility of the upstream
model, including the known QSFP failure at 95% dielectric thickness.
"""

import csv
import hashlib
import json
import math
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1] / "runs/lceda/benchmarks"
RELEASE = Path("releases/rev06")
BOARD = "hardware/rev06/pcie_accel_20l_rev06.kicad_pcb"
COMMIT = "16dbcc835e12b8d64b3ab6b13eff5f0b9216fe40"
MANIFEST_SHA256 = "5e2a073b729bfc8e558476d07ee80808764426e2f9bfce8206f793b05eee5429"
INPUTS_SHA256 = "fd3f2c2d718d273f94f464474aba49ed3082114eda9642f22074046b420cdb58"
FREQUENCIES = np.arange(4001) * 25e6
FREQUENCIES[0] = 12.5e6
PORTS = "1 2 connector P N, 3 4 ASIC P N"
S_ATOL = 1e-8
SI_ATOL = 1e-6
DC_ATOL_MV = 1e-4
DC_ATOL_A = 1e-4
MESH_COUNT_ATOL = 10
PDN_ATOL_MOHM = 1e-8


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inputs(root):
    # The release manifest covers only two of the Python files. Bind the
    # complete set of upstream scripts, board and imported component data.
    paths = [root / BOARD, root / "audit/redteam_pi.json", root / "audit/redteam_si.json", *root.glob("sim/*.py")]
    hashes = {path.relative_to(root).as_posix(): digest(path) for path in sorted(paths)}
    lines = "".join(f"{value}  {path}\n" for path, value in hashes.items())
    if hashlib.sha256(lines.encode()).hexdigest() != INPUTS_SHA256:
        raise ValueError(f"changed NOVA inputs: {root}")
    return hashes


def verify_files(reference, replay):
    manifest = reference / RELEASE / "SHA256SUMS"
    if digest(manifest) != MANIFEST_SHA256:
        raise ValueError("changed NOVA SHA256SUMS")
    hashes = inputs(reference)
    inputs(replay)
    expected = set()
    for line in manifest.read_text().splitlines():
        sha, name = line.split("  ")
        if name in hashes and hashes[name] != sha:
            raise ValueError(f"reference input hash mismatch: {name}")
        if name.startswith(("releases/rev06/pi/", "releases/rev06/si/")):
            if digest(reference / name) != sha or (reference / name).samefile(replay / name):
                raise ValueError(f"changed reference or shared replay output: {name}")
            expected.add(name)
    for root in reference, replay:
        actual = {p.relative_to(root).as_posix() for p in (root / RELEASE).glob("[ps]i/**/*") if p.is_file()}
        if actual != expected:
            raise ValueError(f"unexpected NOVA output inventory: {actual ^ expected}")
    return hashes


def s4p(path):
    """Read the exact four-row RI records written by the Rev 0.6 exporter."""
    title, comment, options, *rows = path.read_text(encoding="ascii").splitlines()
    z0 = 42.5 if path.stem.startswith("PCIE") else 50
    if title != f"! AX16 Rev 0.6 {path.stem}, ports {PORTS}" or not comment.startswith("!") or options != f"# Hz S RI R {z0}":
        raise ValueError(f"unexpected S4P ports, format or impedance: {path}")
    if len(rows) != 4 * len(FREQUENCIES) or any(len(row.split()) != 8 + (i % 4 == 0) for i, row in enumerate(rows)):
        raise ValueError(f"incomplete S4P matrix: {path}")
    data = np.loadtxt((" ".join(rows[i : i + 4]) for i in range(0, len(rows), 4)), comments=None, ndmin=2)
    if not np.isfinite(data).all() or not np.array_equal(data[:, 0], FREQUENCIES):
        raise ValueError(f"nonfinite data or wrong S4P frequency grid: {path}")
    return (data[:, 1::2] + 1j * data[:, 2::2]).reshape(-1, 4, 4)


def compare_s4p(reference, replay):
    a, b = s4p(reference), s4p(replay)
    delta = np.abs(a - b)
    i, j, k = map(int, np.unravel_index(delta.argmax(), delta.shape))
    maximum = float(delta[i, j, k])
    if maximum > S_ATOL:
        raise ValueError(f"{replay.stem}: S{j + 1}{k + 1} differs by {maximum} at {FREQUENCIES[i]} Hz")
    return dict(max_abs=maximum, frequency_Hz=float(FREQUENCIES[i]), element=f"S{j + 1}{k + 1}")


def compare_csv(reference, replay, count, atol):
    """The pinned CSV fixes the column names, row identities and order."""
    tables = []
    for path in reference, replay:
        with path.open(newline="") as f:
            header, *rows = csv.reader(f, strict=True)
        if len(rows) != count or any(len(row) != len(header) for row in rows) or len({row[0] for row in rows}) != count:
            raise ValueError(f"bad CSV shape or duplicate rows: {path}")
        tables.append((header, rows))
    (header, expected), (other, measured) = tables
    if header != other or [row[0] for row in expected] != [row[0] for row in measured]:
        raise ValueError(f"CSV column or row mismatch: {replay}")
    errors = {}
    for i, name in enumerate(header[1:], 1):
        if name == "s4p_sha256":
            # File digests bind each CSV to its own output. Numerical replay
            # across library versions need not produce byte-identical S4P.
            for path, rows in ((reference, expected), (replay, measured)):
                for row in rows:
                    if digest(path.parent / "touchstone" / f"{row[0]}.s4p") != row[i]:
                        raise ValueError(f"stale S4P digest: {path} {row[0]}")
            continue
        a, b = (np.array([row[i] for row in rows], dtype=float) for rows in (expected, measured))
        delta = np.abs(a - b)
        limit = 0 if name in ("load_A", "reference_ohm") else atol
        if not np.isfinite(delta).all() or delta.max() > limit:
            raise ValueError(f"CSV numerical mismatch: {replay} {name} {expected[delta.argmax()][0]}")
        j = int(delta.argmax())
        errors[name] = dict(max_abs=float(delta[j]), row=expected[j][0], reference=float(a[j]), replay=float(b[j]))
    return dict(rows=count, columns=errors)


def compare_model(ref, new, differences, path=""):
    """Check all model fields, including booleans, keyed balls and corners."""
    if type(ref) is not type(new):
        raise ValueError(f"changed model field type: {path}")
    if isinstance(ref, dict):
        if ref.keys() != new.keys():
            raise ValueError(f"changed model fields: {path}")
        for key in ref:
            compare_model(ref[key], new[key], differences, f"{path}/{key}")
    elif isinstance(ref, list):
        for i, (x, y) in enumerate(zip(ref, new, strict=True)):
            compare_model(x, y, differences, f"{path}/{i}")
    elif path.endswith("/s4p_sha256"):
        return  # Checked against the corresponding local file in compare().
    elif isinstance(ref, float):
        limit = SI_ATOL
        if path.startswith(("/pi/DC/", "/pi/VDDQ/")):
            if "/sources_A/" in path or path.endswith("/peak_barrel_A"):
                limit = DC_ATOL_A
            elif "/drop_mV/" in path or path.endswith(("/mean_mV", "/worst_mV")):
                limit = DC_ATOL_MV
        elif path.endswith("/peak_mOhm"):
            limit = PDN_ATOL_MOHM
        if not math.isclose(ref, new, rel_tol=0, abs_tol=limit) or not math.isfinite(new):
            raise ValueError(f"model mismatch: {path} {ref} vs {new}")
    elif ref != new:
        # DC triangulation varies slightly by geometry library. Expose every
        # count change separately from the measured voltage and current errors.
        mesh = "/surface/" in path and path.endswith(("/nodes", "/triangles"))
        if not (mesh or path.endswith(("/mesh_nodes", "/mesh_elements"))) or abs(ref - new) > MESH_COUNT_ATOL:
            raise ValueError(f"model mismatch: {path} {ref} vs {new}")
        differences[path] = dict(reference=ref, replay=new)


def thin_stack(si):
    corner = si["dielectric_sensitivity"]["95"]
    qsfp = [row for name, row in corner["by_pair"].items() if name.startswith("QSFP")]
    values = [row["static_ohm"] for row in qsfp]
    if len(qsfp) != 16 or any(row["static_pass"] is not False or row["tdr_pass"] is not True or not 0 < row["static_ohm"] < 95 for row in qsfp):
        raise ValueError("expected 16 QSFP static failures with passing TDR at -5% dielectric thickness")
    return dict(static_failures=len(qsfp), static_ohm=[min(values), max(values)], tdr_failures=0)


def compare(reference, replay):
    hashes = verify_files(reference, replay)
    ref, new = reference / RELEASE, replay / RELEASE
    mesh_changes = {}
    models = {}
    for family in ("si", "pi"):
        a, b = (json.loads((root / family / "model.json").read_text()) for root in (ref, new))
        if a["board_sha256"] != hashes[BOARD]:
            raise ValueError(f"wrong {family} model board")
        compare_model(a, b, mesh_changes)
        models[family] = b
    tables = {}
    for file, count, limit in (
        ("si/channel_summary.csv", 49, SI_ATOL),
        ("pi/U1_85C.csv", 67, DC_ATOL_MV),
        ("pi/VDDQ_85C.csv", 238, DC_ATOL_MV),
        ("pi/pdn_85C.csv", 12001, PDN_ATOL_MOHM),
    ):
        tables[file] = compare_csv(ref / file, new / file, count, limit)
    pairs = {}
    for pair, row in models["si"]["serial"].items():
        file = f"si/touchstone/{pair}.s4p"
        if digest(new / file) != row["s4p_sha256"]:
            raise ValueError(f"stale SI model digest: {pair}")
        pairs[pair] = compare_s4p(ref / file, new / file)
    worst = max(pairs, key=lambda name: pairs[name]["max_abs"])
    pi = models["pi"]["pi"]
    return dict(
        replay_passed=True,
        reference_commit=COMMIT,
        release_manifest_sha256=MANIFEST_SHA256,
        input_sha256=hashes,
        absolute_tolerances=dict(
            complex_s=S_ATOL,
            channel=SI_ATOL,
            drop_mV=DC_ATOL_MV,
            pdn_mOhm=PDN_ATOL_MOHM,
            source_and_barrel_A=DC_ATOL_A,
            dc_mesh_counts=MESH_COUNT_ATOL,
        ),
        s4p=dict(
            ports=PORTS,
            z0_ohm=dict(PCIE=42.5, QSFP=50),
            pairs=len(pairs),
            points=len(FREQUENCIES),
            complex_values=len(pairs) * len(FREQUENCIES) * 16,
            worst_pair=worst,
            max_abs=pairs[worst]["max_abs"],
            by_pair=pairs,
        ),
        csv=tables,
        qsfp_at_95_percent=thin_stack(models["si"]),
        dc={rail: {key: pi[rail][key] for key in ("worst_ball", "worst_mV", "balls", "load_A", "kcl_A")} for rail in ("DC", "VDDQ")},
        pdn={case: {key: data[key] for key in ("peak_mOhm", "peak_Hz", "points")} for case, data in pi["stress"].items()},
        dc_mesh_count_changes=mesh_changes,
    )


if __name__ == "__main__":
    report = compare(ROOT / "nova", ROOT / "replay")
    out = ROOT / "replay-comparison.json"
    out.write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
    print(out)
