# Read a PCB manufacturer's process profile as planning evidence

Connect owns provider manifests, public data, condition matching, drill conventions and any scoped geometry checks. PCBRouteAgent consumes one pinned result; it does not maintain a second list of factories or convert a catalog entry to a routing constraint. A new compatible provider need not change Agent code.

1. Select the **actual candidate provider and process family**; declare the order options and one attribute in a Connect `FabProfileQuery@1`. Do not substitute FR4 for HDI/FPC or guess a finished/tool drill diameter. Resolve with Connect. Keep its `FabProfileResolution@1` JSON receipt; an outer job envelope or human-formatted console log is not that file.
2. Freeze the **raw query bytes, raw receipt bytes and provider manifest digest** with the planning job. Pin them from an independently controlled record. Pins supplied by the same untrusted file, or recomputed after replacement, do not authenticate the supplier. If the target order, selected options, provider manifest or pinned bytes change, resolve and freeze a new set. Option selections are intent, not proof of an accepted order.
3. Ask the Agent for a compact evidence card. All arguments are required, even for the built-in provider. SHA values below are shell variables populated from the frozen record, not values recovered from the receipt being checked.

```sh
routeagent-lceda fab-evidence --provider "$PROVIDER" --profile "$PROFILE" \
  --query query.json --expect-query-sha256 "$QUERY_SHA" \
  --receipt receipt.json --expect-receipt-sha256 "$RECEIPT_SHA" \
  --expect-catalog-sha256 "$CATALOG_SHA"
```

For the JLC China snapshot collected on 2026-12-30, set `PROVIDER=jlc-cn-2026-12-30`. The date identifies collection, not an expiry date or a supplier guarantee. Source row IDs such as `JLC-CN-007` stay unchanged; a receipt pinned to `jlc-cn` does not select this snapshot.

The result identifies at most one public rule row. Exit 0 (`PUBLIC_REFERENCE_ONLY`) means it is safe to **look up that row** for this query; never relax a project rule or commit copper from this result. Exit 2 is a CLI usage error. Exit 1 (`HOLD`) for a producer HOLD, non-unique result, stale/untrusted pair or malformed evidence. An optional `--detail` exposes identity pins and record IDs; free-form selector values and vendor text do not enter the agent prompt. A data-only local provider has the same interface: there is no “default” vendor, fallback catalog, discovery execution or unpinned manifest lookup in Agent.

**Example of why the basis matters.** A quoted 0.50 mm pad and 0.30 mm finished hole have a nominal radial ring of 0.10 mm **on the finished-hole basis**. If the selected [Eurocircuits PTH process](https://www.eurocircuits.com/technical-guidelines/pcb-design-guidelines/drilled-holes/) uses a 0.40 mm nominal production drill for that finished hole, the drill-basis ring is 0.05 mm. Neither value establishes the required minimum; NPTH does not inherit a PTH allowance. Resolve the process and its basis in Connect; missing basis stays HOLD. Agent does not recalculate vendor conventions or infer them from a filename.

**Four separate observations:** native EDA DRC against project rules; a selected process check against public parameters; CAM/Excellon/Gerber import and interpretation; order-specific fabrication acceptance. None implies any of the others. No order, CAM or native DRC is run here. Public data do not certify current capacity, insulation, SI, dimensions as built, or an entire PCB. Legacy frozen-request `fabricationProfile="jlc-hdi-1"` is a named via-topology request, not this provider selector. This command does not alter plan, verify-plan, engines, project defaults or board files.
