// Optional integration tests. Run with the paired schematic-harness checkout.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { resolve } from 'node:path';
import { test } from 'node:test';
import { pathToFileURL } from 'node:url';
import { compareTerminals } from '../../scripts/verify-lceda-terminals.mjs';

const root = process.env.SCHEMATIC_HARNESS_ROOT || resolve(import.meta.dirname, '../../../schematic-harness');
const { compareTerminalReadback } = await import(pathToFileURL(resolve(root, 'packages/core/connectivity-readback.js')));

function refreshDigest({ pinMap }) {
  const { sha256, ...body } = pinMap;
  pinMap.sha256 = createHash('sha256').update(JSON.stringify(body)).digest('hex');
}

function fixture() {
  const rows = ['A', 'B', 'C'].map((uid, index) => {
    const nc = index === 2;
    const owner = 'owner-' + uid, pin = '1';
    const claim = { key: JSON.stringify(['PAD_NET', owner, pin, 'p']), ticket: index,
      pin, padId: 'p', net: nc ? '' : '$1N1', declared: !nc };
    return {
      uid, owner, pin, designator: uid, origin: { instancePath: 'sheet' }, compared: true,
      state: nc ? 'explicitNc' : 'automatic', automatic: !nc, schematicNet: nc ? '' : 'N$42',
      pads: [{ padId: 'p', claims: [claim],
        nc: nc ? { marker: 'mark', page: 'sheet', ref: uid, pin } : undefined }],
    };
  });
  const format = 'eprj3', pcb = 'pcb', inputSha256 = 'a'.repeat(64);
  const scope = { format, inputSha256, revision: 'saved', board: 'board', pcb, schematic: 'sch', variant: 'basis' };
  const report = {
    format, pcb, inputSha256, sourceScope: { format, pcb, revision: 'saved', diagnostics: [] }, status: 'passed',
    schematicNetlist: { status: 'passed', issues: [], pins: 3 },
    padChains: { pcb, status: 'no-discrepancy', chains: [], limitations: [],
      summary: { pads: 3, exactRecords: 3, conflictingPins: 0 } },
    pinMap: { scope, status: 'passed', schema: 1, pins: 3, compared: 3, pads: 3, mappedPads: 3,
      counts: { named: 0, automatic: 2, explicitNc: 1, unassigned: 0, conflict: 0, unresolved: 0, excluded: 0 },
      ncLimitations: 0, ncConflicts: 0,
      unmappedPads: [], rows },
  };
  refreshDigest(report);
  return report;
}

test('automatic names may differ while terminal groups agree', () => {
  const result = compareTerminals(fixture(), compareTerminalReadback);
  assert.equal(result.networks, 1);
  assert.equal(result.explicitNc, 1);
});

test('a named pin may have two distinct pads on the same net', () => {
  const report = fixture();
  const { rows, counts } = report.pinMap;
  for (const row of rows.slice(0, 2)) {
    Object.assign(row, { state: 'named', automatic: false, schematicNet: 'GND' });
    row.pads[0].claims[0].net = 'GND';
  }
  Object.assign(counts, { named: 2, automatic: 0 });
  rows[0].pads.push({ padId: 'q', claims: [{ ...rows[0].pads[0].claims[0],
    padId: 'q', ticket: 3, key: '["PAD_NET","owner-A","1","q"]' }] });
  Object.assign(report.pinMap, { pads: 4, mappedPads: 4 });
  Object.assign(report.padChains.summary, { pads: 4, exactRecords: 4 });
  refreshDigest(report);
  assert.equal(compareTerminals(report, compareTerminalReadback).pads, 4);
});

test('reject a stale pin-map digest even when the terminal groups still match', () => {
  const report = fixture();
  report.pinMap.sha256 = '0'.repeat(64);
  assert.throws(() => compareTerminals(report, compareTerminalReadback), /digest/);
});

for (const [name, change] of Object.entries({
  split: m => { m.rows[1].pads[0].claims[0].net = '$1N2'; },
  short: m => { m.rows[1].schematicNet = 'N$43'; },
  missing: m => { m.rows.pop(); },
  duplicate: m => { m.rows[1] = m.rows[0]; },
  ambiguous: m => { m.rows[1].state = 'unresolved'; },
  connectedNC: m => { m.rows[2].pads[0].claims[0].net = '$1N1'; },
  noMarker: m => { delete m.rows[2].pads[0].nc; },
  wrongMarkerPage: m => { m.rows[2].pads[0].nc.page = 'other'; },
  ncConflict: m => { m.ncConflicts++; },
  wrongAutomatic: m => { m.rows[0].automatic = false; },
  wrongCount: m => { m.counts.automatic--; m.counts.named++; },
  conflict: m => { m.counts.conflict++; },
  wrongRecord: m => { m.rows[0].pads[0].claims[0].key = '["PAD","owner-A","1","p"]'; },
  wrongOwner: m => { m.rows[0].pads[0].claims[0].key = '["PAD_NET","owner-B","1","p"]'; },
  wrongPin: m => { m.rows[0].pads[0].claims[0].key = '["PAD_NET","owner-A","2","p"]'; },
  wrongPad: m => { m.rows[2].pads[0].claims[0].key = '["PAD_NET","owner-C","1","q"]'; },
  extraField: m => { m.rows[0].pads[0].claims[0].key = '["PAD_NET","owner-A","1","p",0]'; },
  malformedKey: m => { m.rows[0].pads[0].claims[0].key = 'broken'; },
  wrongBoard: m => { m.scope.pcb = 'other'; },
  stale: m => { m.scope.inputSha256 = 'b'.repeat(64); },
  missingDigest: (m, r) => { delete m.scope.inputSha256; delete r.inputSha256; },
  invalidDigest: (m, r) => { m.scope.inputSha256 = r.inputSha256 = 'z'.repeat(64); },
  missingPcb: (m, r) => { m.scope.pcb = r.pcb = r.sourceScope.pcb = r.padChains.pcb = ' '; },
  wrongSource: (m, r) => { r.sourceScope.pcb = 'other'; },
  wrongChain: (m, r) => { r.padChains.pcb = 'other'; },
  conflictingPins: (m, r) => { r.padChains.summary.conflictingPins++; },
})) {
  test('reject ' + name + ' with a recomputed digest', () => {
    const data = fixture();
    change(data.pinMap, data);
    refreshDigest(data);
    assert.throws(() => compareTerminals(data, compareTerminalReadback));
  });
}
