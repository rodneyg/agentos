// t1169u: the writer must stop starting ops before the parent timeout and report them as deferred.
import { budgetGate, estimateMs, deltaWrites, pendingParts } from '../../../tools/sheets_code_writer.mjs';
let fails = 0;
const op20 = { rows: new Array(20).fill(['T-1', 'Done']) };
if (estimateMs(op20) < 60000) { fails++; console.error('estimate too small', estimateMs(op20)); }
if (budgetGate(0, 0, 140000, op20, 0) !== null) { fails++; console.error('first op must always start'); }
if (budgetGate(0, 106000, 140000, op20, 1) !== 'deferred: writer budget') { fails++; console.error('second op after 106 s must defer'); }
if (budgetGate(0, 10000, 140000, { rows: [[1]] }, 1) !== null) { fails++; console.error('small op inside budget must start'); }
if (budgetGate(0, 999999, 0, op20, 5) !== null) { fails++; console.error('no budget means no gate'); }
const dw = deltaWrites([[2,1,'done'],[2,2,'new']], [['head'],['done','old']]);
if (dw.length !== 1 || dw[0][1] !== 2) { fails++; console.error('delta must skip matching cells'); }
const pp = pendingParts([{ range: 'Log!A2', values: [['a', 'b']] }, { range: 'Log!A3', values: [['c']] }], new Map([['Log', [['h'], ['a', 'b'], ['x']]]]));
if (pp.length !== 1 || pp[0].range !== 'Log!A3') { fails++; console.error('matched ranges must be skipped', JSON.stringify(pp)); }
if (estimateMs({ ranges: new Array(40).fill({}) }) < 150000) { fails++; console.error('40-range estimate too small'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
