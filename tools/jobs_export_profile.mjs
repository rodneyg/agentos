// R2 (Nov 23 2026): refresh the Jobs export with the Mini's existing Google sign-in (the isolated agent-parallel
// profile that sheets_code_writer.mjs already uses). No new credential, no Rodney Chrome, no OS input.
// Reads the Jobs tab through the CSV export endpoint and prints Sheets-API-shaped JSON for
// refresh_jobs_export.py --values-json:  {"range":"Jobs!A1:O<n>","majorDimension":"ROWS","values":[...]}
// usage: node tools/jobs_export_profile.mjs [--gid N] > values.json
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';
import { parseCSV } from '/Users/exampleowner/agent-queue/tools/sheets_code_writer.mjs';

const SHEET_ID = 'EXAMPLE_DOC_ID_01';
const gidArg = process.argv.indexOf('--gid');
const want = gidArg > 0 ? [process.argv[gidArg + 1]] : ['0'];

export function toPayload(rows) {
  const width = 15;  // A:O
  const values = rows.map(r => r.slice(0, width));
  while (values.length && values[values.length - 1].every(c => !String(c || '').trim())) values.pop();
  return { range: `Jobs!A1:O${Math.max(1, values.length)}`, majorDimension: 'ROWS', values };
}

if (process.argv[1] && process.argv[1].endsWith('jobs_export_profile.mjs')) {
  await withProfileTab('docs.google.com', async ({ page }) => {
    // The Jobs tab gid is not 0; ask the gviz CSV endpoint by sheet name first (headers=1, all cells as text
    // via the export when a gid is given).
    const urls = gidArg > 0
      ? [`https://docs.google.com/spreadsheets/d/${SHEET_ID}/export?format=csv&gid=${want[0]}`]
      : [`https://docs.google.com/spreadsheets/d/${SHEET_ID}/gviz/tq?tqx=out:csv&headers=1&sheet=Jobs`];
    for (const url of urls) {
      const gid = url;
      const r = await page.request.get(url, { timeout: 60000 });
      if (!r.ok()) throw new Error(`export HTTP ${r.status()}`);
      const text = await r.text();
      if (/^\s*<!DOCTYPE html|accounts\.google\.com/i.test(text.slice(0, 400))) throw new Error('google sign-in required in agent profile');
      const rows = parseCSV(text);
      if (!rows.length || !rows[0].includes('Company')) { process.stderr.write(`gid ${gid} is not the Jobs tab\n`); continue; }
      process.stdout.write(JSON.stringify(toPayload(rows)) + '\n');
      return;
    }
    throw new Error('Jobs tab not found');
  }, { lockWaitMs: 600000 });
  process.exit(0);  // the CDP connection keeps node alive otherwise
}
