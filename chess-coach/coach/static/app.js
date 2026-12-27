import {Chessground} from './vendor/chessground.min.js';

const $ = s => document.querySelector(s);
const el = (tag, props = {}, ...kids) => {
  const {cls, ...rest} = props, e = Object.assign(document.createElement(tag), rest);
  if (cls) e.className = cls;
  e.append(...kids.filter(k => k != null && k !== false));
  return e;
};
// Change only what differs, so nothing on the page is rebuilt for no reason.
function morph(old, next) {
  if (old.nodeName !== next.nodeName || old.nodeName === 'FORM') return old.replaceWith(next);
  if (old.nodeType === Node.TEXT_NODE) { if (old.data !== next.data) old.data = next.data; return; }
  for (const {name} of [...old.attributes]) if (!next.hasAttribute(name)) old.removeAttribute(name);
  for (const {name, value} of next.attributes) if (old.getAttribute(name) !== value) old.setAttribute(name, value);
  old.onclick = next.onclick;
  fill(old, ...next.childNodes);
}
function fill(box, ...kids) {
  const now = [...box.childNodes], next = kids.filter(k => k != null && k !== false && k !== '');
  next.forEach((k, i) => i < now.length ? morph(now[i], typeof k === 'string' ? new Text(k) : k) : box.append(k));
  now.slice(next.length).forEach(k => k.remove());
}
const button = (text, onclick, cls = '', disabled = false) => el('button', {type: 'button', textContent: text, onclick, cls, disabled});

let view = 'play', state = null, busy = false, setup = false;
let showAll = false;   // in a review: also the mistakes that were not chosen for it
let hintLevel = 0, hintText = '', exercise = null, result = null, review = null, picked = null;
let pending = false;   // you have moved and the server has not answered yet: the board keeps your move
let shown = null;      // the position last put on the board, or null once you have moved a piece

const ground = Chessground($('#board'), {
  animation: {duration: 180}, highlight: {lastMove: true, check: true}, premovable: {enabled: false},
  drawable: {enabled: true, defaultSnapToValidMove: true},
});

async function api(path, body) {
  const r = await fetch('/api/' + path, body === undefined ? {} :
    {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Something went wrong. Reload the page.');
  return data;
}
let toastTimer;
function toast(text) {
  const t = $('#toast');
  t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 6000);
}
async function run(fn) {
  if (busy) return;
  busy = true;
  if (!pending) draw();
  try { await fn(); }
  catch (e) { toast(e instanceof TypeError ? 'The coach program is not running. Start it again.' : e.message); }
  busy = pending = false; draw();
}
// The server owns the game. This page only shows the newest state it has been sent.
function take(next) {
  if (state && next.seq < state.seq && next.rev <= state.rev) return;
  const moved = !state || next.rev !== state.rev;
  if (!moved) next.hintSquares = state.hintSquares;
  if (moved) { hintLevel = 0; hintText = ''; pending = false; }
  const ended = state?.active && !next.active;
  state = next;
  if (ended) refreshDue();
}
const act = (path, body = {}) => run(async () => take(await api(path, body)));
const refreshDue = async () => {
  const p = await api('progress');
  $('#due').textContent = p.due; $('#due').hidden = !p.due;
  return p;
};

// Board --------------------------------------------------------------------
function show(fen, {turn, dests, onMove, orientation, last, check, arrows = [], shades = []}) {
  if (pending) return;
  ground.set({
    ...(fen === shown ? {} : {fen}), orientation, turnColor: turn, lastMove: last || undefined, check: !!check,
    viewOnly: false, highlight: {custom: new Map(shades)},
    movable: {free: false, color: onMove ? turn : undefined, dests: new Map(Object.entries(onMove ? dests : {})),
      showDests: true, events: {after: (a, b) => onMove && moved(a, b, onMove)}},
  });
  shown = fen;
  ground.setAutoShapes(arrows);
}
async function moved(from, to, onMove) {
  const piece = ground.state.pieces.get(to), rev = state.rev;
  let promo = '';
  pending = true; shown = null;
  ground.set({movable: {color: undefined}, highlight: {custom: new Map()}});
  ground.setAutoShapes([]);
  if (piece?.role === 'pawn' && /[18]$/.test(to)) {
    const d = $('#promote');
    d.returnValue = ''; d.showModal();
    await new Promise(r => d.addEventListener('close', r, {once: true}));
    promo = d.returnValue || 'q';
    if (pending) ground.setPieces(new Map([[to, {...piece, role: {q: 'queen', r: 'rook', b: 'bishop', n: 'knight'}[promo], promoted: true}]]));
  }
  onMove(from + to + promo, rev);
}

// Play ---------------------------------------------------------------------
const playMove = (uci, rev) => act('move', {uci, rev});
const takeBack = () => act('takeback');
const newGame = opts => { setup = false; review = picked = null; return act('new', opts); };
const hint = () => run(async () => {
  const h = await api('hint', {level: Math.min(hintLevel + 1, 3)});
  hintLevel = h.level; hintText = h.text; state.hintSquares = h.squares;
});

let form = {};  // what the new-game screen shows, kept while you change your mind
function setupCard() {
  const last = state.game || {}, open = state.choices.filter(c => !c.why_not);
  const has = id => open.some(c => c.id === id);
  if (!form.opponent) form = {color: last.color || 'white', handicap: last.handicap || 'none', opponent: last.opponent || 'maia', level: last.level};
  if (!has(form.opponent)) { form.opponent = has('maia') ? 'maia' : 'stockfish'; form.level = ''; }
  const who = state.choices.find(c => c.id === form.opponent);
  if (!who.levels.some(([v]) => v === form.level)) form.level = who.default;
  const pick = (label, name, opts, after) => el('label', {}, label, el('select', {name, onchange: e => { form[name] = e.target.value; after?.(); }},
    ...opts.map(([v, t, off]) => el('option', {value: v, textContent: t, disabled: !!off, selected: v === form[name]}))));
  return el('form', {cls: 'card', onsubmit: e => { e.preventDefault(); const f = form; form = {}; newGame(f); }},
    el('h2', {textContent: 'New game'}),
    pick('Opponent', 'opponent', state.choices.map(c => [c.id, c.why_not ? `${c.label} (${c.why_not})` : c.label, c.why_not]),
      () => { form.level = ''; draw(); $('[name=opponent]')?.focus(); }),
    pick(form.opponent === 'maia' ? 'Rating' : 'Level', 'level', who.levels),
    el('p', {cls: 'quiet', textContent: who.about}),
    pick('You play', 'color', [['white', 'White'], ['black', 'Black'], ['random', 'Either']]),
    pick('Head start', 'handicap', [['none', 'None'], ['rook', 'Opponent starts without a rook'], ['queen', 'Opponent starts without its queen']]),
    el('div', {cls: 'row'}, el('button', {textContent: 'Start game', cls: 'primary'}),
      setup && button('Cancel', () => { setup = false; form = {}; draw(); })));
}
function askPromotion() {
  return el('div', {cls: 'row'}, ...[['q', 'Queen'], ['r', 'Rook'], ['b', 'Bishop'], ['n', 'Knight']].map(([piece, t]) =>
    button(t, () => act('promotion', {piece}), piece === 'q' ? 'primary' : '', busy)));
}
// What to say while a physical board is in use. Null when there is nothing special.
function boardCard() {
  const b = state.board, c = el('div', {cls: 'card'}), p = b.problem;
  if (!b.physical) return null;
  if (!b.connected) {
    c.append(el('h2', {cls: 'mistake', textContent: 'The physical board is not connected'}), el('p', {textContent: 'The game waits here. It carries on when the board is back.'}),
      el('div', {cls: 'row'}, button('Play on this screen instead', () => act('board/release'), '', busy)));
    return c;
  }
  const title = {check: 'Checking the board', arm: 'The arm is moving', place: `Play ${state.moves.at(-1) || 'the start position'} on the board`, fix: 'The board needs a fix'}[state.phase];
  if (!title && !p) return null;
  c.append(el('h2', {cls: p ? 'mistake' : '', textContent: title || (b.promotion ? 'Choose a piece' : 'Look at the board')}));
  if (p) c.append(el('p', {textContent: p.text}));
  if (state.phase === 'arm') c.append(el('p', {cls: 'quiet', textContent: 'Keep your hands clear.'}));
  if (state.phase === 'place') c.append(el('p', {cls: 'quiet', textContent: 'Then press the button on the board.'}));
  if (b.promotion) c.append(askPromotion());
  if (state.phase === 'fix' && b.arm) c.append(el('div', {cls: 'row'}, button('Let the arm do it', () => act('board/retry'), '', busy)));
  return c;
}
function coachCard() {
  const f = state.feedback, s = state.say, c = el('div', {cls: 'card'}), wood = state.board.physical;
  if (state.phase === 'decide') {
    c.append(el('h2', {cls: f.severity, textContent: f.label}), el('p', {textContent: `${f.san}: ${f.fact}`}),
      el('p', {cls: 'quiet', textContent: wood ? 'Can you find something better? Change your move on the board and press the button, or press it again to leave it.' : 'Can you find something better?'}),
      el('div', {cls: 'row'}, button('Take it back', takeBack, 'primary', busy), button('Play on', () => act('playon'), '', busy)));
    return c;
  }
  const waiting = state.phase === 'opponent';   // same layout as your turn, so the page stays still
  c.append(el('h2', {textContent: waiting ? 'Opponent is thinking' : s ? `Opponent played ${s.san}` : 'Your move'}));
  if (f?.fact) c.append(el('p', {cls: f.severity, textContent: `${f.san}: ${f.fact}`}));   // good moves need no comment
  if (wood && state.phase === 'your_move') c.append(el('p', {cls: 'quiet', textContent: 'Move on the physical board, then press its button.'}));
  if (hintText) c.append(el('p', {}, el('b', {textContent: 'Hint: '}), hintText));
  const labels = ['Give me a hint', 'Which piece?', 'Show the move'];
  if (s?.error) c.append(el('p', {cls: 'quiet', textContent: `Stockfish played this move instead. ${s.error}`}));
  if (!coach.on) c.append(el('p', {cls: 'quiet', textContent: 'Add an API key to .env and restart to talk to a coach.'}));
  if (hintLevel < 3 && (waiting || state.phase === 'your_move') && !(waiting && wood)) c.append(el('div', {cls: 'row'}, button(labels[hintLevel], hint, '', busy || waiting)));
  return c;
}
function under() {
  const box = $('#under');
  if (view !== 'play' || review || state.practice || !state.game || setup) { fill(box); return; }
  const list = el('p', {cls: 'moves'}), first = state.game.start_fen.split(' ')[1] === 'b' ? 1 : 0;
  state.moves.forEach((m, i) => {
    const n = i + first;
    if (n % 2 === 0 || i === 0) list.append(el('span', {}, el('i', {textContent: `${(n >> 1) + 1}.`}), m));
    else list.lastChild.append(` ${m}`);
  });
  fill(box, ...[state.moves.length > 0 && list, state.active && el('div', {cls: 'row'},
    button('Take back', takeBack, '', busy || state.phase === 'decide' || !state.can_take_back),
    button('Resign', () => confirm('Resign this game?') && act('resign'), '', busy),
    button('New game', () => { setup = true; draw(); }, '', busy))]);
  const shownList = box.querySelector('.moves');
  if (shownList) shownList.scrollTop = shownList.scrollHeight;
}
function overCard() {
  const g = state.game, won = g.result === (g.color === 'white' ? '1-0' : '0-1');
  const title = g.result === '1/2-1/2' ? 'Draw' : won ? 'You won' : g.reason === 'resigned' ? 'You resigned' : 'You lost';
  return el('div', {cls: 'card'}, el('h2', {textContent: title}), g.reason !== 'resigned' && el('p', {cls: 'quiet', textContent: `By ${g.reason}.`}),
    el('div', {cls: 'row'}, button('Review mistakes', () => openReview(g.id), 'primary', busy), button('New game', () => { setup = true; draw(); }, '', busy)));
}
const listed = () => review.mistakes.filter(m => showAll || m.chosen);
const openReview = id => run(async () => { review = await api('review/' + id); showAll = false; picked = listed()[0] || null; setView('play', true); });
async function refreshReview() {   // moments arrive while the game is being studied
  const id = review.game.id, next = await api('review/' + id).catch(() => null);
  if (!next || review?.game.id !== id || JSON.stringify(next) === JSON.stringify(review.raw)) return;
  const at = picked?.id;
  review = {...next, raw: next};
  picked = listed().find(m => m.id === at) || listed()[0] || null;
  if (!busy) draw();
}
function reviewCard() {
  const c = el('div', {cls: 'card'}, el('div', {cls: 'head'}, el('h2', {textContent: 'Game review'}),
    picked && button(picked.kind === 'opponent' ? 'Show me' : 'Play it', () => openMoment(picked), 'primary', busy), button('Close', () => { review = picked = null; draw(); }))), id = review.game.id, now = coach.state?.studying || [];
  if (now.includes(id)) c.append(el('p', {cls: 'quiet', textContent: `${coach.state.strong} is studying this game. Moments appear here as it finds them.`}));
  else if (!review.game.studied && coach.on && review.game.ended) c.append(el('div', {cls: 'row'}, button(`Study with ${coach.state.strong}`, () => run(() => api('study/' + id, {})), '', busy)));
  const cost = Object.values(review.cost || {}).reduce((a, b) => a + b, 0), names = {watch: 'watching', coach: 'coach', study: 'study', opponent: 'opponent'};
  const list = listed(), rest = review.mistakes.filter(m => !m.chosen).length;
  const more = rest > 0 && button(showAll ? 'Show fewer' : `Show all mistakes (${rest} more)`, () => { showAll = !showAll; if (!listed().includes(picked)) picked = listed()[0] || null; draw(); }, 'more');
  if (!list.length) c.append(el('p', {textContent: rest ? `${coach.state?.strong || 'The study'} found nothing in this game to work on.` : 'No clear mistakes in this game.'}), more || '');
  else c.append(el('p', {cls: 'quiet'}, `${list.length} ${list.length === 1 ? 'moment' : 'moments'} in ${review.moves} moves. `, more),
    el('ul', {cls: 'review'}, ...list.map(m => el('li', {}, el('button', {type: 'button', ariaPressed: String(picked === m), onclick: () => { picked = m; draw(); }},
      el('b', {textContent: m.kind === 'opponent' ? `Move ${m.move_no}, opponent: ${m.played_san}` : `Move ${m.move_no}: ${m.played_san}`}), el('div', {cls: 'quiet', textContent: `${m.kind === 'missed' ? 'Missed: ' : ''}${m.label}`}))))));
  if (picked) c.append(picked.fact ? el('p', {textContent: picked.fact}) : '', el('p', {}, picked.kind === 'opponent' ? 'Their idea: ' : 'Better: ', el('b', {textContent: picked.better_san}), picked.why ? `. ${picked.why}` : ''),
    el('p', {cls: 'quiet', textContent: picked.asking ? 'Working out why.' : `Likely line: ${picked.better_line}`}));
  if (cost) c.append(el('p', {cls: 'quiet', textContent: `This game cost $${cost.toFixed(2)}: ${Object.entries(review.cost).map(([k, v]) => `${names[k] || k} $${v.toFixed(3)}`).join(', ')}.`}));
  return c;
}
const openMoment = m => act('practice/open/' + m.id);
function practiceCard(p) {
  const tone = p.done || p.note.startsWith('Still on track') ? 'good' : 'mistake';
  return el('div', {cls: 'card'}, el('h2', {textContent: p.goal}), el('p', {cls: 'quiet', textContent: `${p.source}. ${p.watching ? 'Watch.' : p.done ? '' : p.turn === p.you ? 'Your move, against Stockfish.' : 'Stockfish is thinking.'}`}),
    p.note && el('p', {cls: tone, textContent: p.note}),
    el('div', {cls: 'row'}, button('Try again', () => act('practice/back'), p.note && !p.done && tone === 'mistake' ? 'primary' : '', busy || !p.moves || p.watching),
      button('Start over', () => act('practice/back', {start: true}), '', busy || !p.moves || p.watching)),
    button(review ? 'Back to review' : 'Close practice board', () => act('practice/close'), p.done ? 'primary' : '', busy));
}
function drawPractising(p) {
  fill($('#top-name'), el('b', {textContent: 'Stockfish'})); fill($('#bottom-name'), el('b', {textContent: 'You'}));
  show(p.fen, {turn: p.turn, dests: p.dests, orientation: p.you, last: p.last, check: p.check, onMove: Object.keys(p.dests).length && !busy ? uci => act('practice/move', {uci, id: p.id}) : null,
    shades: state.marks.filter(m => m.shape === 'shade').map(m => [m.square, 'shade-' + m.colour]),
    arrows: state.marks.filter(m => m.shape !== 'shade').map(m => ({orig: m.square, ...(m.to ? {dest: m.to} : {}), brush: m.colour}))});
  fill($('#panel'), practiceCard(p));
}
const arrow = (uci, brush) => ({orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush});

// Ask once for the move to learn from and the reason. Until it comes, and if it cannot, Stockfish's first choice stays.
async function reason(m) {
  if (!m || m.why || m.asking != null || !coach.on || coach.state.studying.includes(m.game_id)) return;
  m.asking = true;
  try { Object.assign(m, await api('explain/' + m.id, {})); } catch (e) { console.warn(e.message); }
  m.asking = false;
  if (review && picked === m) draw();
}

function drawPlay() {
  const g = state.game, panel = $('#panel');
  const orientation = (review ? review.game.color : g?.color) || 'white';
  const names = {[orientation]: 'You', [orientation === 'white' ? 'black' : 'white']: (review ? review.name : state.opponent) || 'Opponent'};
  fill($('#top-name'), state.game || review ? el('b', {textContent: names[orientation === 'white' ? 'black' : 'white']}) : '');
  fill($('#bottom-name'), el('b', {textContent: 'You'}));
  if (state.practice) { drawPractising(state.practice); return; }
  if (review) {
    reason(picked);
    show(picked?.fen || state.fen, {turn: orientation, orientation, arrows: !picked ? [] : picked.kind === 'opponent' ? [arrow(picked.better, 'blue')] : [arrow(picked.played, 'red'), arrow(picked.better, 'green')]});
    fill(panel, reviewCard()); return;
  }
  const sq = hintText ? state.hintSquares || [] : [], marks = hintLevel >= 2 ? [] : state.marks;
  show(state.fen, {turn: state.turn, dests: state.dests, orientation, last: state.last, check: state.check,
    onMove: state.phase === 'your_move' && !state.board.physical && !busy ? playMove : null,
    shades: [...marks.filter(m => m.shape === 'shade').map(m => [m.square, 'shade-' + m.colour]), ...(state.board.problem?.squares || []).map(q => [q, 'shade-red'])],
    arrows: sq.length === 2 ? [{orig: sq[0], dest: sq[1], brush: 'green'}] : sq.length ? [{orig: sq[0], brush: 'green'}] :
      marks.filter(m => m.shape !== 'shade').map(m => ({orig: m.square, ...(m.to ? {dest: m.to} : {}), brush: m.colour}))});
  if (!g || setup) { fill(panel, setupCard()); return; }
  const wood = boardCard();
  fill(panel, ...[wood, (!wood || state.phase === 'your_move') && (state.active ? coachCard() : overCard())].filter(Boolean));
}

// Coach --------------------------------------------------------------------
const coach = {on: false, last: 0, seen: '', status: 'idle'};
function addMessage(m) {
  const log = $('#log'), atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
  log.append(el('div', {cls: `msg ${m.who}`}, m.text, m.doubt && el('small', {textContent: `Could not confirm on the board: ${m.doubt}`})));
  if (atEnd || m.who === 'you') log.scrollTop = log.scrollHeight;
}
// Reviews always use the strong model. During a game you choose.
function drawModels() {
  const c = coach.state;
  if (!c) return;
  fill($('#models'), ...review ? [el('span', {cls: 'quiet', textContent: `${c.strong} for reviews`})] :
    [[c.light, false], [c.strong, true]].map(([name, strong]) => {
      const b = button(name, async () => { try { await api('coach/model', {strong}); } catch (e) { toast(e.message); } });
      b.setAttribute('aria-pressed', c.use_strong === strong);
      return b;
    }));
}
function coachStatus(c) {
  coach.state = c; drawModels();
  $('#coach-status').className = 'quiet ' + (c.error ? 'error' : c.status);
  $('#coach-status').textContent = c.status === 'thinking' ? 'Coach is thinking' : c.status === 'budget' ? 'Monthly limit reached. The coach is back next month, or when you raise the limit in .env.'
    : c.error ? `The coach could not answer: ${c.error}` : c.seen ? `Coach is watching. Last move seen: ${c.seen}` : 'Coach is ready';
}
let stream;
function listen() {
  stream = new EventSource(`/api/events?after=${coach.last}`);
  stream.onmessage = e => {
    const {state: next, coach: c} = JSON.parse(e.data), first = !state;
    const before = first ? '' : JSON.stringify([state.seq, state.choices]) , was = coach.on;
    take(next);
    if (review && !review.game.studied && before !== JSON.stringify([state.seq, state.choices])) refreshReview();
    coach.on = c.status !== 'off';
    for (const m of c.messages) if (m.id > coach.last) { addMessage(m); coach.last = m.id; }
    if (first) $('#log').scrollTop = $('#log').scrollHeight;
    coachStatus(c);
    $('#opponent').textContent = coach.on || state.llm.on ? `$${c.spent.toFixed(2)} of $${c.limit} this month` : '';
    if (c.status === 'off') $('#coach-status').textContent = '';
    const typing = view === 'play' && (setup || !state.game) && document.activeElement?.closest?.('#panel');
    if (view === 'play' && !busy && !typing && (first || was !== coach.on || before !== JSON.stringify([state.seq, state.choices]))) draw();
  };
  stream.onerror = () => { if (stream.readyState === EventSource.CLOSED) setTimeout(listen, 2000); };
}
async function send() {
  const box = $('#say'), text = box.value.trim();
  if (!text) return;
  box.value = ''; grow();
  try { await api('coach', {text, game: review ? review.game.id : null, mistake: review && picked ? picked.id : null}); } catch (e) { box.value = text; toast(e.message); }
}
const grow = () => { const t = $('#say'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight + 2, 130) + 'px'; };
$('#say').oninput = grow;
$('#say').onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } };
$('#ask').onsubmit = e => { e.preventDefault(); send(); };

// Practice -----------------------------------------------------------------
const loadExercise = (early = false, skip = 0) => run(async () => { result = shown = null; exercise = {...await api(`exercise?early=${early}&skip=${skip}`), early}; await refreshDue(); });
const tryMove = uci => run(async () => { result = {...await api('exercise/' + exercise.exercise.id, {uci}), uci}; await refreshDue(); });
function drawPractice() {
  const panel = $('#panel'), ex = exercise?.exercise;
  fill($('#top-name')); fill($('#bottom-name'));
  if (!ex) {
    show('8/8/8/8/8/8/8/8 w - - 0 1', {turn: 'white', orientation: 'white'});
    fill(panel, el('div', {cls: 'card'}, el('h2', {textContent: exercise?.early ? 'Nothing to practise yet' : 'Nothing due today'}),
      el('p', {textContent: 'Positions you got wrong in your games come back here after 1, 3, 7 and 21 days.'}),
      !exercise?.early && button('Practise ahead', () => loadExercise(true), '', busy)));
    return;
  }
  if (result?.ok && shown === null) shown = ex.fen;   // a right answer stays on the board
  const arrows = result && !result.ok ? [arrow(result.uci, 'red'), {orig: result.best_squares[0], dest: result.best_squares[1], brush: 'green'}] : result ? [arrow(result.uci, 'green')] : [];
  show(ex.fen, {turn: ex.turn, dests: ex.dests, orientation: ex.turn, check: ex.check, onMove: !busy && !result ? tryMove : null, arrows});
  const c = el('div', {cls: 'card'});
  if (!result) c.append(el('h2', {textContent: `Find a good move for ${ex.turn}`}), el('p', {textContent: 'You went wrong here in one of your games.'}),
    el('p', {cls: 'quiet', textContent: ex.early ? 'Practising ahead does not change the schedule.' : `Round ${ex.step + 1} of 4.`}));
  else c.append(el('h2', {cls: result.ok ? 'good' : 'blunder', textContent: result.ok ? `${result.san} works` : `${result.san} is not it`}),
    !result.ok ? el('p', {}, 'Better: ', el('b', {textContent: result.best}), result.why ? `. ${result.why}` : `. Likely line: ${result.line}`) : '',
    el('p', {textContent: `In your game: ${ex.label.toLowerCase()}.`}),
    ex.early ? '' : el('p', {cls: 'quiet', textContent: result.next ? `Back on ${new Date(result.next + 'T12:00').toLocaleDateString()}.` : 'Four in a row. This one is retired.'}),
    button('Next position', () => loadExercise(ex.early, ex.id), 'primary', busy));
  fill(panel, c);
}

// Progress -----------------------------------------------------------------
async function drawProgress() {
  const p = await refreshDue(), box = $('#progress'), num = x => x == null ? 'n/a' : x.toFixed(1);
  if (!p.counted) {
    box.replaceChildren(el('div', {cls: 'card'}, el('h2', {textContent: 'No finished games yet'}), el('p', {textContent: 'Finish a game of at least five moves and your mistake rates appear here.'})));
    return;
  }
  const trend = t => t.before == null || t.recent === t.before ? '' : t.recent < t.before ? 'Better' : 'Worse';
  const outcome = g => g.result === '*' ? 'Not finished' : g.result === '1/2-1/2' ? 'Draw' : g.result === (g.color === 'white' ? '1-0' : '0-1') ? 'Won' : 'Lost';
  box.replaceChildren(
    el('div', {cls: 'card'}, el('p', {cls: 'quiet', textContent: 'Work on this first'}), el('h2', {textContent: p.focus_label}),
      el('p', {textContent: `${p.due} due for practice, ${p.waiting} on the schedule, ${p.fixed} retired.`})),
    el('div', {cls: 'card'}, el('h2', {textContent: 'Mistakes per game'}), el('div', {cls: 'scroll'}, el('table', {},
      el('thead', {}, el('tr', {}, ...['Mistake', 'Last 5 games', '5 before', ''].map((t, i) => el('th', {textContent: t, cls: i === 1 || i === 2 ? 'n' : ''})))),
      el('tbody', {}, ...p.themes.map(t => el('tr', {}, el('td', {textContent: t.label}), el('td', {textContent: num(t.recent), cls: 'n'}), el('td', {textContent: num(t.before), cls: 'n'}),
        el('td', {textContent: trend(t), cls: trend(t) === 'Better' ? 'good' : 'mistake'}))))))),
    el('div', {cls: 'card'}, el('h2', {textContent: 'Results by opponent'}), el('div', {cls: 'scroll'}, el('table', {},
      el('thead', {}, el('tr', {}, ...['Opponent', 'Won', 'Drawn', 'Lost'].map((t, i) => el('th', {textContent: t, cls: i ? 'n' : ''})))),
      el('tbody', {}, ...p.rivals.map(r => el('tr', {}, el('td', {textContent: r.name}), ...[r.won, r.drawn, r.lost].map(n => el('td', {textContent: n, cls: 'n'})))))))),
    el('div', {cls: 'card'}, el('h2', {textContent: 'Recent games'}), el('div', {cls: 'scroll'}, el('table', {}, el('tbody', {}, ...p.games.map(g =>
      el('tr', {}, el('td', {textContent: new Date(g.started).toLocaleDateString()}), el('td', {textContent: g.name}), el('td', {textContent: outcome(g)}), el('td', {textContent: `${g.n} ${g.n === 1 ? 'move' : 'moves'}`}), el('td', {textContent: g.cost ? `$${g.cost.toFixed(2)}` : '', cls: 'n'}),
        el('td', {cls: 'n'}, button('Review', () => openReview(g.id))))))))));
}

function setView(v, keep) {
  view = v; shown = null;
  if (!keep) review = picked = null;
  document.querySelectorAll('nav button').forEach(b => b.dataset.view === v ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current'));
  $('main').hidden = v === 'progress'; $('#progress').hidden = v !== 'progress';
  if (v !== 'progress') requestAnimationFrame(() => ground.redrawAll());
}
function draw() {
  if (!state) return;
  const chat = view === 'play' && coach.on;
  $('#chat').hidden = !chat; $('#side').className = !chat || setup || !(state.game || review || state.practice) ? 'free' : review || state.practice ? 'split' : '';
  drawModels();
  under();
  if (view === 'play') drawPlay();
  else if (view === 'practice') drawPractice();
}
document.querySelectorAll('nav button').forEach(b => b.onclick = () => {
  if (busy) return;
  setView(b.dataset.view);
  if (view === 'practice') loadExercise();
  else if (view === 'progress') drawProgress().catch(e => toast(e.message));
  else draw();
});

refreshDue();
listen();
