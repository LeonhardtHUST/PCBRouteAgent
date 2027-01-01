// Read-only bridge between Connect's saved pin map and schematic-harness.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const nonempty = value => typeof value === 'string' && value.trim().length > 0;

// Check internal consistency. Only the CLI reads the project to establish the input digest.
export function compareTerminals(report, compareTerminalReadback) {
  const { pinMap: map, schematicNetlist, padChains } = report;
  assert.equal(report.status, 'passed');
  assert.ok(nonempty(report.inputSha256) && /^[0-9a-f]{64}$/.test(report.inputSha256));
  assert.ok([report.pcb, report.format, map.scope.board, map.scope.schematic, map.scope.variant].every(nonempty));
  assert.equal(report.sourceScope.pcb, report.pcb);
  assert.equal(report.sourceScope.format, report.format);
  assert.equal(report.sourceScope.revision, 'saved');
  assert.deepEqual(report.sourceScope.diagnostics, []);
  assert.equal(schematicNetlist.status, 'passed');
  assert.deepEqual(schematicNetlist.issues, []);
  assert.equal(padChains.status, 'no-discrepancy');
  assert.equal(padChains.pcb, report.pcb);
  assert.deepEqual(padChains.chains, []);
  assert.deepEqual(padChains.limitations, []);
  assert.equal(padChains.summary.conflictingPins, 0);
  assert.equal(map.schema, 1);
  assert.equal(map.status, 'passed');
  // Connect hashes the JSON fields in emission order before appending sha256.
  const { sha256, ...evidence } = map;
  assert.equal(sha256, createHash('sha256').update(JSON.stringify(evidence)).digest('hex'),
    'pin map digest mismatch');
  assert.equal(map.scope.inputSha256, report.inputSha256);
  assert.equal(map.scope.pcb, report.pcb);
  assert.equal(map.scope.format, report.format);
  assert.equal(map.scope.revision, 'saved');
  assert.equal(map.ncConflicts, 0);
  assert.equal(map.ncLimitations, 0);
  assert.ok(map.pins > 0 && map.rows.length === map.pins && map.compared === map.pins);
  assert.equal(map.pins, schematicNetlist.pins);
  assert.equal(map.pads, map.mappedPads);
  assert.equal(map.pads, padChains.summary.pads);
  assert.deepEqual(map.unmappedPads, []);

  const components = new Map(), owners = new Map(), groups = new Map();
  const nets = Object.create(null);
  const pads = new Set();
  const counts = { named: 0, automatic: 0, explicitNc: 0, unassigned: 0, conflict: 0, unresolved: 0, excluded: 0 };
  for (const row of map.rows) {
    const { uid, pin, owner, state, schematicNet, pads: contacts } = row;
    assert.equal(row.compared, true);
    assert.ok([uid, pin, owner, row.designator, row.origin.instancePath].every(nonempty));
    assert.ok(!row.blockers);
    if (!components.has(uid)) {
      assert.ok(!owners.has(owner), 'two component IDs point to one footprint');
      components.set(uid, { owner, pins: new Set(), terminals: Object.create(null) });
      owners.set(owner, uid);
    }
    const part = components.get(uid);
    assert.equal(part.owner, owner);
    assert.ok(!part.pins.has(pin), 'ambiguous component pin');
    part.pins.add(pin);
    const unconnected = state === 'explicitNc';
    assert.ok(unconnected || state === 'named' || state === 'automatic', 'indeterminate terminal');
    counts[state]++;
    assert.equal(row.automatic, state === 'automatic');
    assert.ok(unconnected ? schematicNet === '' : nonempty(schematicNet));
    assert.ok(Array.isArray(contacts) && contacts.length > 0);
    const names = new Set();
    for (const pad of contacts) {
      assert.ok(nonempty(pad.padId) && !pad.ncConflict);
      const key = JSON.stringify([owner, pad.padId]);
      assert.ok(!pads.has(key), 'physical pad assigned twice');
      pads.add(key);
      assert.equal(pad.claims.length, 1);
      const [claim] = pad.claims;
      assert.equal(typeof claim.key, 'string');
      assert.deepEqual(JSON.parse(claim.key), ['PAD_NET', owner, pin, pad.padId]);
      assert.ok(Number.isSafeInteger(claim.ticket) && claim.ticket >= 0);
      assert.equal(claim.padId, pad.padId);
      assert.equal(claim.pin, pin);
      if (unconnected) {
        assert.ok(nonempty(pad.nc?.marker) && claim.net === '' && claim.declared === false,
          'unconnected terminal has an assignment or lacks a marker');
        assert.equal(pad.nc.page, row.origin.instancePath);
        assert.equal(pad.nc.ref, row.designator);
        assert.equal(pad.nc.pin, pin);
      } else {
        assert.ok(claim.declared === true && nonempty(claim.net) && !pad.nc);
        if (state === 'named') assert.equal(claim.net, schematicNet);
        names.add(claim.net);
      }
    }
    if (unconnected) continue;
    assert.equal(names.size, 1, 'pads of one pin belong to different nets');
    const [net] = names;
    part.terminals[pin] = schematicNet;
    nets[schematicNet] = {};
    if (!groups.has(net)) groups.set(net, { referenceGround: false, terminals: [] });
    groups.get(net).terminals.push([uid, pin]);
  }
  assert.deepEqual(map.counts, counts);
  assert.equal(pads.size, map.pads);
  assert.equal(pads.size, padChains.summary.exactRecords);
  assert.ok(groups.size, 'no connected terminals');
  // NC pins were checked individually. They must never form a common net.
  const ir = {
    ir_version: 'schematic-ir/1.0', document_id: report.pcb, source: { kind: 'generated' },
    read_status: 'born-digital', observations: { wires: [], crossings: [] },
    interpretation: { detected_families: ['unknown'], crossing_convention: 'unknown' },
    nets, components: [...components].filter(([, p]) => Object.keys(p.terminals).length)
      .map(([id, p]) => ({ id, type: 'custom.package', terminals: p.terminals })),
  };
  const result = compareTerminalReadback(ir, [...groups.values()]);
  assert.equal(result.matches, true, 'schematic and PCB terminal partitions differ');
  return { scope: 'saved-terminal-assignments', inputSha256: report.inputSha256,
    pcb: report.pcb, components: components.size, pins: map.pins, pads: pads.size,
    explicitNc: counts.explicitNc, networks: groups.size, matches: true };
}

if (import.meta.main) {
  const [dir, pcb] = process.argv.slice(2);
  assert.ok(dir && pcb && process.argv.length === 4, 'usage: node scripts/verify-lceda-terminals.mjs PROJECT_DIRECTORY PCB_UUID');
  const local = (key, repo, file) => pathToFileURL(resolve(
    process.env[key] || resolve(import.meta.dirname, '../..', repo), file));
  const { checkProjectNetlist } = await import(local('LCEDA_CONNECT_ROOT', 'lceda-connect', 'src/gerber/netlist.ts'));
  const { compareTerminalReadback } = await import(local('SCHEMATIC_HARNESS_ROOT', 'schematic-harness',
    'packages/core/connectivity-readback.js'));
  console.log(JSON.stringify(compareTerminals(checkProjectNetlist(resolve(dir), pcb, undefined, true), compareTerminalReadback)));
}
