# OrthoRoute CPU evidence, 31 December 2026

## Scope and method

This is a synthetic feasibility and failure-mode matrix, **not** a comparative router benchmark. Source [OrthoRoute 2b2bc1cb83bc1e3e0f34bbcfefd8b926a38ad95d](https://github.com/bbenchoff/OrthoRoute/tree/2b2bc1cb83bc1e3e0f34bbcfefd8b926a38ad95d). The test generated rectangular, blank boards with regular local SMD pairs (or reversal of their pairing for a crossed case), 0.4 mm grid, 0.6 mm pads, 0.24 mm traces, 0.20 mm input clearance and 0.40/0.15 mm via diameter/drill. The stated input dimensions are not certified solver constraints. The 2/4/8/16/32-layer sweep has the same four-net geometry; the 16/64-net regular and crossed comparisons retain board extent where possible. The larger-board series changes extent together with net count. Thus even this controlled series does not isolate every factor.

CPU-only headless execution with the upstream ORP exporter; a 2 GiB address-space cap and 20–45 s subprocess wall deadlines. Sampled RSS sums process-tree observations at roughly 50 ms intervals, not an exact process peak or VRAM measurement. The timings are single samples on a shared cloud computer; some native diagnostics ran concurrently, and no statistical timing claim is made. A timeout is not proof of fundamental inability. Solver output was inspected independently for target net identity and explicit geometry. A separate ideal same-net endpoint graph established endpoint joins in every converged case; this ignores shorts, pad/trace widths and physical clearances.

The strict independent KiCad 10.0.8 check reopened exact imported tracks and vias, preserved layer pair, through/blind/buried type, diameter and drill, and ran native default DRC. A zero unconnected-marker count is not proof of electrical correctness; e.g. the 1024-target input showed 499 unconnected markers, not 1024. Review evidence below comes from the strict span/type recheck, not the earlier less restrictive import run. Native marker counts may be capped and are lower bounds; the default native drill/via rules were not a qualified manufacturing stack.

## Observations

NR = no native recheck recorded in this evidence snapshot. Timeout = no ORS output under the stated deadline. Solver convergence does not establish native DRC acceptance.

| Case | Layers | Nets | Extent (mm square) | CPU wall (s) | Sample RSS (MiB) | Nets emitting geometry | Tracks / vias | Reported native DRC errors / warnings |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| l02-n4 | 2 | 4 | 12.8 | 0.457 | 51.99 | 4 | 8 / 8 | 16 / 8 |
| l04-n4 | 4 | 4 | 12.8 | 0.557 | 52.11 | 4 | 15 / 11 | 22 / 0 |
| l08-n4 | 8 | 4 | 12.8 | 0.608 | 52.46 | 4 | 15 / 11 | 22 / 0 |
| l16-n4 | 16 | 4 | 12.8 | 1.064 | 60.26 | 4 | 15 / 11 | 22 / 0 |
| l32-n4 | 32 | 4 | 12.8 | 1.521 | 52.47 | 4 | 15 / 11 | 22 / 0 |
| l04-n16 | 4 | 16 | 28.8 | 0.708 | 51.98 | 16 | 59 / 43 | 86 / 0 |
| l04-n64 | 4 | 64 | 28.8 | 1.517 | 53.87 | 64 | 230 / 166 | 350 / 0 |
| l16-n16 | 16 | 16 | 28.8 | 2.573 | 91.93 | 16 | 57 / 41 | NR |
| l04-cross16 | 4 | 16 | 28.8 | 0.808 | 52.47 | 16 | 72 / 56 | 193 / 0 |
| l04-n256 | 4 | 256 | 54.4 | 4.998 | 81.03 | 256 | 899 / 643 | NR |
| l04-n1024 | 4 | 1024 | 105.6 | 22.739 | 218.16 | 1024 | 3584 / 2560 | 523 / 0 |
| l16-n64 | 16 | 64 | 28.8 | 9.289 | 203.39 | 64 | 227 / 163 | NR |
| l32-n64 | 32 | 64 | 28.8 | 20.938 | 155.79 | 64 | 229 / 165 | NR |
| l16-n256 | 16 | 256 | 54.4 | 45.036 | 498.65 | timeout | — | NR |
| l16-n1024 | 16 | 1024 | 105.6 | 45.060 | 295.18 | timeout | — | NR |
| l04-cross64 | 4 | 64 | 28.8 | 45.033 | 57.91 | timeout | — | NR |

## What this supports

- 13/16 CPU cases converged and emitted geometry for every target net; three reached their 45 s deadline without an ORS. All nine exact native reopened samples had newly introduced DRC violations, although their reported unconnected counts were zero. In the crossed 16-net case, seven native short-circuit findings are included in the 193 errors. The earlier four-layer coupon referenced in the solver card is a separate experiment, not one of these nine.
- `l04-n1024`: 4 layers, 105.6 mm square, 1024 independent local SMD pairs. CPU 22.739 s, sampled RSS 218.16 MiB, 3584 tracks/2560 vias, independently summed wirelength 4824.0 mm. Strict native reload retained the emitted geometry and reported at least 523 errors, comprising 125 copper-edge-clearance, 199 via-diameter and 199 drill-range errors. That is candidate throughput **without native acceptance**.
- At the same 28.8 mm square/64 regular-net scope, 4/16/32 layers took 1.517, 9.289 and 20.938 s. At 105.6 mm square/1024 nets the 16-layer case timed out (45 s). A 4-layer/64-net crossed case at the same 28.8 mm extent timed out even though the regular case emitted all targets. Geometry and net topology matter; no layer-count threshold or blanket recommendation follows.
- Successful ORS files report zero wirelength and zero routed nets in their own summary, despite nonzero independently counted geometry. Read actual geometry and independent diagnostics instead of trusting the summary; even an independent ideal endpoint join would not override DRC.

**Harness policy:** keep all ordinary or insufficiently classified work on the established scope-selection path. Explicit specialist benchmark requests can obtain `EVALUATION_ONLY` with `production: HOLD` from the solver guide. Use `--detail` to read measurements and this page; do not load the table by default. On any DRC regression, scope mismatch, unauthorized edits or unknown write state follow the existing refusal/rollback gates. A large ORP, many layers, many nets or a fast CPU output is not a substitute for independent geometry, DRC, physical fabrication restrictions and a genuine authorized host receipt. To reconsider the gate, run representative real backplanes and BGA patterns against competing engines on the same frozen scope, rules, native evaluator and equivalent resource budget. There is no comparative gpuroute/PNS/GPU result here and no established speedup or production advantage.

## Evidence snapshot

The numerical table is derived from the synthetic matrix's raw summaries and endpoint/native rechecks. The detailed run bundle accompanies the integration delivery, not the source tree. Preserve these hashes to distinguish the measured snapshot from a rerun:

| Evidence | SHA-256 |
|---|---|
| `summary.jsonl` | `4ba151b50c5496181207c3a46fe13d695278835dff7d136674b6d1ff7f424328` |
| `extended-summary.jsonl` | `e0c805292b45a2c18d5feb9d7b70e6b7e6ad7803e606711e25fbeaff90c0796f` |
| `endpoint-summary.jsonl` | `80383827695540c887a9711a09b9afd459a999a584a9ead72cb4f2392a8c3aaf` |
| `native-rechecked.jsonl` | `e2f7d750077288801ac4f5bf11e1d3f66253864b9469e389eb14e5100d722a27` |
| `matrix.py` | `9aa1f353fd2b493f6451c21faaff827852ca91a6f6153bd265c51dc11205fb8e` |
| `native_probe.py` | `d75d67da2cf99f699086007fd5a2da49d7fd1f2c0bf8b8ee89531694cb1e6c3d` |
| `endpoint_check.py` | `b9ce452a20ea06a1c69f2d31f884939eddf3b2588799127b351eb162b9266500` |

The final delivered driver preserves the measured workloads and adds optional local scale controls; the additional local cases were not executed. The workload driver `matrix.py` pins the upstream commit, creates a new output directory, and refuses a dirty checkout. In a prepared Python environment with upstream dependencies (and psutil), run the delivered evidence script using a clean pinned OrthoRoute checkout:

```sh
python matrix.py --root /path/to/OrthoRoute --out /path/to/new-results --backend cpu --memory-mib 2048
# Run the independent native probe only in an isolated synthetic test directory with KiCad 10.0.8:
# /usr/bin/python3 native_probe.py /path/to/new-results/l04-n1024
```

The exact via-span audit script determines type and sets dimensions on the full physical span; it is an offline test of a generated fixture, not a general importer or project-writing interface. Keep original report JSON and compare board identity, input dimensions, net names, resource bounds, exact coordinates and native DRC results before interpreting a rerun. Store run artifacts privately, not in the maintained source tree.
