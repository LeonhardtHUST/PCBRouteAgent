// Read-only bridge between Connect's saved pin map and schematic-harness.
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

export function compareTerminals(report, compareTerminalReadback) {
  const { pinMap: map, schematicNetlist, padChains } = report;
  assert.equal(report.status, 'passed');
  assert.equal(report.sourceScope.revision, 'saved');
  assert.deepEqual(report.sourceScope.diagnostics, []);
  assert.equal(schematicNetlist.status, 'passed');
  assert.deepEqual(schematicNetlist.issues, []);
  assert.equal(padChains.status, 'no-discrepancy');
  assert.equal(map.schema, 1);
  assert.equal(map.status, 'passed');
  assert.equal(map.scope.inputSha256, report.inputSha256);
  assert.equal(map.scope.pcb, report.pcb);
  assert.equal(map.scope.revision, 'saved');
  assert.ok(map.pins > 0 && map.rows.length === map.pins && map.compared === map.pins);
  assert.equal(map.pins, schematicNetlist.pins);
  assert.equal(map.pads, map.mappedPads);
  assert.deepEqual(map.unmappedPads, []);

  const components = new Map(), owners = new Map(), groups = new Map();
  const nets = Object.create(null);
  const pads = new Set();
  let nc = 0;
  for (const { uid, pin, owner, compared, state, schematicNet, pads: contacts } of map.rows) {
    assert.ok(compared && [uid, pin, owner].every(v => typeof v === 'string' && v.trim()));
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
    assert.ok(contacts.length > 0);
    const names = new Set();
    for (const pad of contacts) {
      const key = JSON.stringify([owner, pad.padId]);
      assert.ok(!pads.has(key), 'physical pad assigned twice');
      pads.add(key);
      assert.equal(pad.claims.length, 1);
      const [claim] = pad.claims;
      assert.equal(claim.padId, pad.padId);
      assert.equal(claim.pin, pin);
      if (unconnected) {
        assert.ok(pad.nc?.marker && !schematicNet && claim.net === '' && claim.declared === false,
          'unconnected terminal has an assignment or lacks a marker');
      } else {
        assert.ok(claim.declared && claim.net && !pad.nc);
        if (state === 'named') assert.equal(claim.net, schematicNet);
        names.add(claim.net);
      }
    }
    if (unconnected) {
      nc++;
      continue;
    }
    assert.equal(names.size, 1, 'pads of one pin belong to different nets');
    const [net] = names;
    part.terminals[pin] = schematicNet;
    nets[schematicNet] = {};
    if (!groups.has(net)) groups.set(net, { referenceGround: false, terminals: [] });
    groups.get(net).terminals.push([uid, pin]);
  }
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
    explicitNc: nc, networks: groups.size, matches: true };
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
