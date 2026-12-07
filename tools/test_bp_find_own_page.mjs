import assert from 'node:assert/strict';
import { findOwnPage } from './bp_browser.mjs';
const mk = (id) => ({ id });
const ctx = (pages) => ({ pages: () => pages, newCDPSession: async (p) => ({ send: async () => ({ targetInfo: { targetId: p.id } }), detach: async () => {} }) });
// found in a non-first context
const p = mk('T2');
assert.equal(await findOwnPage({ contexts: () => [ctx([mk('A')]), ctx([p])] }, 'T2', { tries: 2, waitMs: 1 }), p);
// absent: returns undefined, no throw
assert.equal(await findOwnPage({ contexts: () => [ctx([mk('A')])] }, 'T9', { tries: 2, waitMs: 1 }), undefined);
console.log('ok');
