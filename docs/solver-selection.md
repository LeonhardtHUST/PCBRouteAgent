# Select a routing engine

The guide reports **where to start**, not what is installed, authorized, routed or electrically verified. It does not load a plugin, inspect your board or change persistent defaults. Pass `--engine` to pin a choice; a conflicting scope returns `HOLD` instead of silently switching. Ordinary `routeagent engines` retains its registry behaviour.

| Known job | First choice | Why / when to stop |
|---|---|---|
| One literal net and one layer, straight additive geometry, rectangular copper envelope | gpuroute | Unsupported edits or a hard stage corridor rule out this proposal path |
| High layer count, generic regular blank, or ordinary board with no narrower verified task | HOLD | No automatic OrthoRoute recommendation; classify a specific task first |
| Explicit evaluation of a representative regular backplane with verified blank whole-board ORP, all nets, rules and spans | OrthoRoute, evaluation only | Must pin the engine, never a production recommendation. Multilayer vias remain proposal-only |
| Local repair, guided hops or explicit stage corridors on an appropriate KiCad copy | KiCad PNS | Preserve original guide and stage restrictions. Do not silently flatten a corridor |
| Unknown geometry or transaction | HOLD | Reinspect scope or recover. Another solver is not a recovery tool |

**Short context / small model.** Ask once: `routeagent engines --scope single-planar`. Use the returned help entry to inspect the opted-in path. If facts do not match a known profile, use `--scope unclassified`. A recommendation never proves a local backend works.

**Detailed comparison / strong model.** Use `routeagent engines --scope backplane-benchmark --engine orthoroute --detail`. Review requirements, rejection conditions and independent checks before generating a candidate. Compare alternatives on identical input/rule hashes with the same evaluator. Never suppress a hard constraint to obtain a second result.

**Switching.** Exit status is 0 for normal discovery, 1 for HOLD, 2 for invalid arguments and 3 for EVALUATION_ONLY. None is an execution receipt.

**Evidence, not size heuristics.** See the dated [CPU scale matrix and independently reopened DRC results](orthoroute-cpu-evidence-2026-12-31.md). These are synthetic observations, not comparative production acceptance. A local four-layer coupon reduced disconnected groups but added 17 native DRC findings. In its [pinned README](https://github.com/bbenchoff/OrthoRoute/blob/2b2bc1cb83bc1e3e0f34bbcfefd8b926a38ad95d/README.md), OrthoRoute quotes PCBWorld: D2 clean-pass 1%, D3-A clean-pass 2% (51% routability). These are reported public results, not measurements by this integration. The authors identify thousands-net regular backplanes as their target; that statement is not a comparative benchmark. Before changing the evidence gate, run representative boards through the same independent native evaluator and compare DRC, connectivity, elapsed time, peak memory and vias on fixed inputs. A synthetic small-board pass, installed GPU, larger net count or extra layers does not establish production suitability.

The guide itself has no side effects. For a different engine, start from the same frozen input in a new disposable session, or independently verify the previous rollback. Select a native engine on `routeagent snapshot BOARD --engine NAME --out DIR`; execution reads the engine recorded in the snapshot, not a new engine string. For PNS hops choose `--routing hops` on execution. Use proposal CLIs to evaluate candidates without writing the host. The `clean` state is caller-reported, not verified by this guide.

**Connect CLI / MCP.** `lceda-connect routing engines --scope single-planar` and the read-only `eda_route_engines` accept the same profile names. In MCP, `lceda_discover` can locate the tool by the name of a solver. The host-writing project controller still accepts only its existing engine IDs: `native`, `fastroute`, `pcbrouteagent`. Neither an ORS nor gpuroute JSON is a native host receipt. Only Connect controls host writes, save/reopen, DRC and net comparisons.

The Agent owns `route_agent/solver_guide.json`; Connect embeds an identical byte copy. Update both in a paired change. Run `python -m unittest route_agent.tests.test_solver_guide` and `node --test tests/solver-guide.test.mjs`. See [gpuroute](gpuroute.md) and [OrthoRoute](orthoroute.md) for the actual execution gates.
