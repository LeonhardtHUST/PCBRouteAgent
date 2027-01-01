// Optional integration tests. Run with the paired schematic-harness checkout.
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { test } from 'node:test';
import { pathToFileURL } from 'node:url';
import { compareTerminals } from '../../scripts/verify-lceda-terminals.mjs';

const root = process.env.SCHEMATIC_HARNESS_ROOT || resolve(import.meta.dirname, '../../../schematic-harness');
const { compareTerminalReadback } = await import(pathToFileURL(resolve(root, 'packages/core/connectivity-readback.js')));

function fixture() {
  const rows = ['A', 'B', 'C'].map((uid, index) => {
    const nc = index === 2;
    const claim = { pin: '1', padId: 'p', net: nc ? '' : '$1N1', declared: !nc };
    return {
      uid, owner: 'owner-' + uid, pin: '1', state: nc ? 'explicitNc' : 'automatic', compared: true,
      schematicNet: nc ? '' : 'N$42',
      pads: [{ padId: 'p', claims: [claim], nc: nc ? { marker: 'mark' } : undefined }],
    };
  });
  const scope = { pcb: 'board', inputSha256: 'a'.repeat(64), revision: 'saved' };
  return {
    ...scope, sourceScope: { revision: 'saved', diagnostics: [] }, status: 'passed',
    schematicNetlist: { status: 'passed', issues: [], pins: 3 },
    padChains: { status: 'no-discrepancy', summary: { exactRecords: 3 } },
    pinMap: { scope, status: 'passed', schema: 1, pins: 3, compared: 3, pads: 3, mappedPads: 3,
      unmappedPads: [], rows },
  };
}

test('automatic names may differ while terminal groups agree', () => {
  const result = compareTerminals(fixture(), compareTerminalReadback);
  assert.equal(result.networks, 1);
  assert.equal(result.explicitNc, 1);
});

for (const [name, change] of Object.entries({
  split: m => { m.rows[1].pads[0].claims[0].net = '$1N2'; },
  short: m => { m.rows[1].schematicNet = 'N$43'; },
  missing: m => { m.rows.pop(); },
  duplicate: m => { m.rows[1] = m.rows[0]; },
  ambiguous: m => { m.rows[1].state = 'unresolved'; },
  connectedNC: m => { m.rows[2].pads[0].claims[0].net = '$1N1'; },
  noMarker: m => { delete m.rows[2].pads[0].nc; },
  wrongBoard: m => { m.scope.pcb = 'other'; },
  stale: m => { m.scope.inputSha256 = 'b'.repeat(64); },
})) {
  test('reject ' + name, () => {
    const data = fixture();
    change(data.pinMap);
    assert.throws(() => compareTerminals(data, compareTerminalReadback));
  });
}
