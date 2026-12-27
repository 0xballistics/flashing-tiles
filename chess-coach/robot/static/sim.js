import {Chessground} from './vendor/chessground.min.js';
const $ = s => document.querySelector(s);
const GLYPH = {K: '♔', Q: '♕', R: '♖', B: '♗', N: '♘', P: '♙', k: '♚', q: '♛', r: '♜', b: '♝', n: '♞', p: '♟'};
const FAULTS = {grip: 'Arm fails to grip', slip: 'Arm drops on the next square', blur: 'Camera is unsure', misread: 'Camera is wrong'};
const PHASE = {your_move: 'Your move', decide: 'Take it back, or leave it', opponent: 'Opponent is thinking', arm: 'Arm is moving', place: 'Move the piece',
  fix: 'Board needs fixing', check: 'Checking the board', over: 'Game over', idle: 'No game yet'};
const index = s => s.charCodeAt(0) - 97 + 8 * (s[1] - 1);
let shown = '', chosen = null, holding = null, trayShown = '';

const post = async (path, body = {}) => (await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})).json();
const ground = Chessground($('#board'), {
  movable: {free: true, color: 'both'}, premovable: {enabled: false}, highlight: {lastMove: false}, draggable: {showGhost: true},
  animation: {duration: 250}, drawable: {enabled: false},
  events: {
    move: (a, b) => { chosen = null; post('hand', {src: index(a), dst: index(b)}).then(poll); },
    select: s => {
      if (holding) { post('put', {piece: holding, dst: index(s)}).then(poll); holding = null; trayShown = ''; ground.selectSquare(null); } else chosen = s;
    },
  },
});
const fen = p => [7, 6, 5, 4, 3, 2, 1, 0].map(r => p.slice(r * 8, r * 8 + 8).replace(/\.+/g, m => m.length)).join('/');
for (const [kind, label] of Object.entries(FAULTS)) {
  const l = document.createElement('label'), r = Object.assign(document.createElement('input'), {type: 'range', min: 0, max: 100, step: 5, value: 0, id: kind}), o = document.createElement('output');
  o.textContent = '0%';
  r.oninput = () => { o.textContent = r.value + '%'; };
  r.onchange = () => post('faults', {kind, chance: r.value / 100});
  l.append(label, r, o);
  $('#faults').append(l);
}
$('#off').onclick = () => { if (chosen) post('hand', {src: index(chosen), dst: null}).then(poll); chosen = null; ground.selectSquare(null); };
$('#arrange').onclick = () => post('arrange').then(poll);
$('#press').onclick = async () => { $('#press').disabled = true; await post('press').catch(() => {}); poll(); };

async function poll() {
  let s;
  try { s = await (await fetch('state')).json(); } catch { $('#phase').textContent = 'The simulator has stopped'; return; }
  if (s.pieces !== shown && !ground.state.draggable.current) { shown = s.pieces; ground.set({fen: fen(shown)}); }
  $('#phase').textContent = s.online ? PHASE[s.phase] || s.phase : s.status;
  $('#message').textContent = s.message;
  $('#press').disabled = !['your_move', 'decide', 'place', 'fix'].includes(s.phase);
  const t = s.tray.join('') + holding;
  if (t !== trayShown) {
    trayShown = t;
    $('#tray').replaceChildren(...s.tray.map(p => {
      const b = Object.assign(document.createElement('button'), {textContent: GLYPH[p], ariaLabel: (p < 'a' ? 'white ' : 'black ') + p, ariaPressed: String(holding === p)});
      b.onclick = () => { holding = holding === p ? null : p; trayShown = ''; poll(); };
      return b;
    }));
  }
  for (const [k, v] of Object.entries(s.faults)) if (document.activeElement !== $('#' + k)) { $('#' + k).value = v * 100; $('#' + k).nextSibling.textContent = Math.round(v * 100) + '%'; }
  $('#log').replaceChildren(...s.log.toReversed().map(x => Object.assign(document.createElement('li'), {textContent: x})));
}
poll();
setInterval(poll, 400);
