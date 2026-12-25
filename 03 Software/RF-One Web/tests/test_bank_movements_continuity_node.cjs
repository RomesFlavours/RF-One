// RF Bank movement classification continuity — isolated Node regression tests.
// Run: node --test "03 Software/RF-One Web/tests/test_bank_movements_continuity_node.cjs"
// This tests display-state behavior only. No database or AWS writes.
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {pinPendingClassification} = require('../static/js/bank-movements.js');

test('WHO-only edit keeps the transaction in its original table position', () => {
  const filtered=[{id:1},{id:2},{id:4}];
  const pending={id:3,whyId:null,locked:null,whoId:99};
  const result=pinPendingClassification(filtered,pending,{id:3,index:2});
  assert.deepEqual(result.rows.map(r=>r.id),[1,2,3,4]);
  assert.equal(result.pending,true);
  assert.deepEqual(filtered.map(r=>r.id),[1,2,4]);
});

test('WHO+WHY completed removes the temporary exception', () => {
  const visible=[{id:1}];
  assert.deepEqual(pinPendingClassification(visible,{id:3,whyId:45,locked:null},{id:3,index:0}),{
    rows:visible,pending:false
  });
});

test('a protected, absent, or manually cleared pending row is not introduced', () => {
  const visible=[{id:1}];
  for (const row of [null,{id:3,whyId:null,locked:'confirmed'}]) {
    const result=pinPendingClassification(visible,row,{id:3,index:0});
    assert.equal(result.pending,false);
    assert.strictEqual(result.rows,visible);
  }
  assert.strictEqual(pinPendingClassification(visible,{id:3,whyId:null},null).rows,visible);
});

test('a matching row is never duplicated and an insertion is bounded', () => {
  const visible=[{id:1},{id:2}];
  assert.strictEqual(pinPendingClassification(visible,visible[0],{id:1,index:0}).rows,visible);
  assert.deepEqual(pinPendingClassification(visible,{id:3,whyId:null},{id:3,index:999})
    .rows.map(r=>r.id),[1,2,3]);
});
