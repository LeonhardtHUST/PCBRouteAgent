# Optional OrthoRoute proposal engine

For regular blank backplanes, an explicit whole-board ORP proposal can use external OrthoRoute.
Reference [main commit](https://github.com/bbenchoff/OrthoRoute/tree/2b2bc1cb83bc1e3e0f34bbcfefd8b926a38ad95d), MIT, Copyright (c) 2025 bbenchoff.
Install the upstream dependencies independently; the adapter does not redistribute or download solver code.

```sh
routeagent-orthoroute-propose fixture.ORP --root /path/to/OrthoRoute --confirm-blank \
  --via-span F.Cu:In1.Cu --via-span F.Cu:In2.Cu --via-span In1.Cu:In2.Cu --out-ors proposal.ORS
```

This is a **read-only proposal**, not acceptance. Existing native/benchmark ORP conversion can need an external
unbundled exporter; use a verified pre-exported ORP. ORP 1.0 can omit obstacles, zones and source copper.
Confirm original board really is blank, rectangular, homogeneous, all signal layers, exact physical order, no
cuts/copper/keepouts. The adapter checks exact net and pad tables, explicit widths/diameter/drill, bounded
integer nm geometry, width-aware fence and explicitly allowed via spans. All results require independent
connectivity, DRC, fabrication and host reopen evidence. Explicit span permission is advisory and is
not manufacturing approval. Connect's downstream gate can demand native copper-projection provenance
and ordinary through-hole spans only; an Agent proposal can fail that stricter check. The CLI defaults to CPU;
`--backend gpu` requests GPU but does not prove it runs. The upstream headless iteration flag may be
ignored internally: external subprocess timeout binds. Nonconverged exit=0 and unreliable summary statistics
are real upstream behaviors; no success inference from those alone.

`--engine orthoroute` is opt-in PNS driver with a restricted replay stage; set
`ROUTEAGENT_ORTHOROUTE_ROOT` (clean pinned checkout) and `ROUTEAGENT_ORTHOROUTE_ORP` (frozen blank board).
It matches native pads, rectangular outline, physical stack, uniform project profile and whole-net scope,
refuses existing copper/zones and hard stages, and accepts only single-layer straight segments with no vias
for native PNS replay. Uses shared serialized delta, DRC and rollback checks, never upstream's KiCad importer.
Unsupported high-layer via solutions stay read-only candidates. Native replay requires the existing
PCBWorld/PNS server and independent tests; this candidate does not verify that host binding. No LCEDA
host write path is introduced. Neither this adapter nor OrthoRoute DRC is SI/PI or manufacturing safety proof.

World/Engine owns exports; Agent owns candidate selection; Connect owns the one authorized host-write and
native acceptance boundary. Keep MIT notices if redistributing any upstream implementation.

Coordinate declarations are literal. The pinned upstream exporter's explicit
“origin at board bounds minimum” form is accepted only with source bounds minimum
(0,0) and matching grid bounds, where no translation can occur. For other
origins use a verified native absolute frame; do not edit the frame label to
force acceptance. Contradictory bounds, cutouts/extra board geometry, unknown
project minima and any fractional nanometre are rejected.
