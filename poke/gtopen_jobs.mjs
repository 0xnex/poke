// Turns exported hands into GTOpen solver jobs with GTOpen's own page code.
// usage: node gtopen_jobs.mjs <GTOpen folder>   (stdin: [{text, ranges, held}], stdout: [job or {skip}])
// `ranges` has one range per seat, in the order the seats act before the flop.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { join, resolve } from 'node:path';

const js = name => import(pathToFileURL(join(resolve(process.argv[2]), 'web', 'js', name)));
const { readHistory } = await js('hand_history.js');
const { atTheFlop, flopJob } = await js('hand_check.js');

const jobs = JSON.parse(readFileSync(0, 'utf8')).map(({ text, ranges, held }) => {
  const [hand] = readHistory(text).hands;
  if (!hand) return { skip: 'GTOpen could not read the hand' };
  if (hand.odd) return { skip: hand.odd };
  if (hand.board.length < 3) return { skip: 'no flop' };
  // The blinds act first after the flop; heads-up, the big blind does.
  const blinds = hand.n === 2 ? [1, 0] : [hand.n - 2, hand.n - 1];
  const order = [...blinds, ...hand.seats.map((_, i) => i).filter(i => !blinds.includes(i))];
  const [oop, ip] = order.filter(i => atTheFlop(hand).live[i]);
  const mine = hand.seats.map((_, i) => (i === hand.hero && held ? 1 : 0));
  return flopJob(hand, { range_oop: ranges[oop], range_ip: ranges[ip] }, { held: mine });
});
process.stdout.write(JSON.stringify(jobs));
