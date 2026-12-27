// The robot's camera.py, step for step, in JavaScript so it can run on a phone. Keep the two the same.
const SQUARE = 34, PAGE = [420, 297], LEFT = (PAGE[0] - 8 * SQUARE) / 2, TOP = (PAGE[1] - 8 * SQUARE) / 2, MARKER = 30, GAP = 14;
const CORNERS = [[LEFT - GAP - MARKER, TOP], [LEFT + 8 * SQUARE + GAP, TOP],
  [LEFT + 8 * SQUARE + GAP, TOP + 8 * SQUARE - MARKER], [LEFT - GAP - MARKER, TOP + 8 * SQUARE - MARKER]];
const CORNER_NAMES = ["top left", "top right", "bottom right", "bottom left"], SCALE = 4, MIDDLE = 9;
// Blue, green, red, in linear light where paper is 1
const DEFAULT = { light: [.45, .39, .33], dark: [.20, .15, .11], white: [.46, .48, .48], black: [.035, .035, .035] };
const SHADE = { board: [.45, 1.25], white: [.35, 1.35], black: [.4, 4] };
const GLARE = .10;
class CannotRead extends Error {}

const LINEAR = Float32Array.from({ length: 256 }, (_, v) => (v /= 255) <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
const pct = (list, p) => { const s = Float64Array.from(list).sort(), k = (s.length - 1) * p / 100, a = Math.floor(k); return s[a] + (s[Math.min(a + 1, s.length - 1)] - s[a]) * (k - a); };
const mean = a => a.reduce((x, y) => x + y, 0) / a.length;
const median3 = px => [0, 1, 2].map(c => pct(px.map(p => p[c]), 50));

function reader(cv) {
  const params = new cv.aruco_DetectorParameters(); params.cornerRefinementMethod = 1;   // subpixel
  const finder = new cv.aruco_ArucoDetector(cv.getPredefinedDictionary(0), params, new cv.aruco_RefineParameters(10, 3, true));  // 0 is DICT_4X4_50

  function markers(rgba) {
    const grey = new cv.Mat(); cv.cvtColor(rgba, grey, cv.COLOR_RGBA2GRAY);
    const found = {}, clahe = new cv.CLAHE(3, new cv.Size(8, 8));
    const attempts = [g => g.clone(), g => { const m = new cv.Mat(); clahe.apply(g, m); return m; },
      g => { const m = new cv.Mat(); cv.resize(g, m, new cv.Size(0, 0), .5, .5, cv.INTER_AREA); return m; }];
    for (const make of attempts) {
      const m = make(grey), quads = new cv.MatVector(), ids = new cv.Mat(), k = grey.cols / m.cols;
      finder.detectMarkers(m, quads, ids);
      for (let i = 0; i < ids.rows; i++) {
        const id = ids.data32S[i], q = quads.get(i);
        if (id < 4) found[id] ??= [0, 1, 2, 3].map(j => [q.data32F[2 * j] * k, q.data32F[2 * j + 1] * k]);
        q.delete();
      }
      m.delete(); quads.delete(); ids.delete();
      if (Object.keys(found).length === 4) break;
    }
    grey.delete(); clahe.delete();
    return found;
  }

  function straighten(rgba) {
    const found = markers(rgba), ids = Object.keys(found).map(Number);
    if (ids.length < 3) throw new CannotRead("I can't see the corner markers: " + CORNER_NAMES.filter((_, i) => !found[i]).join(", ")
      + ". Get the whole sheet in the photo, in focus, with nothing on the markers.");
    const src = ids.flatMap(i => found[i]), dst = ids.flatMap(i => [[0, 0], [1, 0], [1, 1], [0, 1]].map(([x, y]) => [x * MARKER + CORNERS[i][0], y * MARKER + CORNERS[i][1]]));
    const s = cv.matFromArray(src.length, 1, cv.CV_32FC2, src.flat()), d = cv.matFromArray(dst.length, 1, cv.CV_32FC2, dst.flat());
    const H = cv.findHomography(s, d, 0), h = [...H.data64F]; s.delete(); d.delete();
    const off = Math.max(...src.map(([x, y], i) => { const w = h[6] * x + h[7] * y + h[8]; return Math.hypot((h[0] * x + h[1] * y + h[2]) / w - dst[i][0], (h[3] * x + h[4] * y + h[5]) / w - dst[i][1]); }));
    const sizes = ids.map(i => mean(found[i].map((p, j) => { const q = found[i][(j + 3) % 4]; return Math.hypot(p[0] - q[0], p[1] - q[1]); })));
    const small = Math.min(...sizes), notes = [];
    if (off > 2) notes.push("The sheet does not look flat. Tape down its corners.");
    if (Math.max(...sizes) / small > 1.35) notes.push("The phone is at a strong angle. Hold it above the middle of the board.");
    if (small < 25) notes.push("The board is small in the photo. Move closer, or use a higher resolution.");
    for (let i = 0; i < 6; i++) H.data64F[i] *= SCALE;
    const flat = new cv.Mat();
    cv.warpPerspective(rgba, flat, H, new cv.Size(PAGE[0] * SCALE, PAGE[1] * SCALE), small > MARKER * SCALE ? cv.INTER_AREA : cv.INTER_LINEAR);
    H.delete();
    return { page: evenLight(flat, ids), flat, notes };
  }

  // Returns a function giving a pixel as blue, green, red with the lamp divided out
  function evenLight(flat, ids) {
    const D = flat.data, W = flat.cols, raw = (x, y) => { const k = 4 * (y * W + x); return [LINEAR[D[k + 2]], LINEAR[D[k + 1]], LINEAR[D[k]]]; };
    const at = [], low = [], high = [];
    for (const i of ids) {
      const [x, y] = CORNERS[i], a = Math.floor((x + 1) * SCALE), b = Math.floor((y + 1) * SCALE), n = (MARKER - 2) * SCALE, px = [];
      for (let v = 0; v < n; v++) for (let u = 0; u < n; u++) px.push(raw(a + u, b + v));
      const lum = px.map(mean), lo = pct(lum, 25), hi = pct(lum, 92);
      at.push([1, (x + MARKER / 2 - PAGE[0] / 2) / 200, (y + MARKER / 2 - PAGE[1] / 2) / 200]);
      low.push(median3(px.filter((_, j) => lum[j] <= lo))); high.push(median3(px.filter((_, j) => lum[j] >= hi)));
    }
    const gain = high.map((h, i) => h.map((v, c) => Math.max(v - low[i][c], .02) / .8));
    const base = low.map((l, i) => l.map((v, c) => Math.max(v - .035 * gain[i][c], 0)));
    const plane = values => [0, 1, 2].map(c => fit(at, values.map(v => v[c]))), G = plane(gain), B = plane(base);
    const least = Math.min(...gain.flat()) * .5;
    return (x, y) => {
      const gx = (x / SCALE - PAGE[0] / 2) / 200, gy = (y / SCALE - PAGE[1] / 2) / 200;
      return raw(x, y).map((v, c) => Math.min(3, Math.max(1e-3, (v - Math.max(0, B[c][0] + gx * B[c][1] + gy * B[c][2])) / Math.max(least, G[c][0] + gx * G[c][1] + gy * G[c][2]))));
    };
  }
  function fit(A, y) {                                    // least squares for a plane
    const M = [0, 1, 2].map(i => [...[0, 1, 2].map(j => A.reduce((s, r) => s + r[i] * r[j], 0)), A.reduce((s, r, k) => s + r[i] * y[k], 0)]);
    for (let i = 0; i < 3; i++) for (let k = 0; k < 3; k++) if (k !== i) { const f = M[k][i] / M[i][i]; for (let j = i; j < 4; j++) M[k][j] -= f * M[i][j]; }
    return M.map((r, i) => r[3] / r[i]);
  }

  function middle(page, i) {
    const cx = Math.floor((LEFT + (i % 8 + .5) * SQUARE) * SCALE), cy = Math.floor((TOP + (7 - (i >> 3) + .5) * SQUARE) * SCALE), r = MIDDLE * SCALE, px = [];
    for (let y = -r; y <= r; y++) for (let x = -r; x <= r; x++) if (x * x + y * y <= r * r) px.push(page(cx + x, cy + y));
    return px;
  }
  function misfit(p, base, shade) {
    const d = p.map((v, c) => Math.log(v + .02) - Math.log(base[c] + .02)), s = mean(d);
    const over = s - Math.min(Math.log(shade[1]), Math.max(Math.log(shade[0]), s));
    return d.reduce((t, v) => t + ((v - s) / .1) ** 2, 0) + (over / .25) ** 2 + (s / 1.2) ** 2;
  }
  // Light at each point where squares meet: always bare board, dark and light side by side. See camera.py.
  function localLight(page, colours) {
    const out = {};
    for (let r = 0; r < 9; r++) for (let f = 0; f < 9; f++) {
      const x = (LEFT + f * SQUARE) * SCALE, y = (TOP + (8 - r) * SQUARE) * SCALE, want = [], got = [];
      for (const [df, dr] of [[-1, -1], [0, -1], [-1, 0], [0, 0]]) if (f + df >= 0 && f + df < 8 && r + dr >= 0 && r + dr < 8) {
        const cx = Math.floor(x + (df + .5) * 6 * SCALE), cy = Math.floor(y - (dr + .5) * 6 * SCALE), px = [];
        for (let v = -5; v < 6; v++) for (let u = -5; u < 6; u++) px.push(page(cx + u, cy + v));
        got.push(median3(px)); want.push(colours[(f + df + r + dr) % 2 ? "light" : "dark"]);
      }
      if (got.length < 2) continue;
      const w = want.flat(), g = got.flat(), mw = mean(w), mg = mean(g);
      const gain = w.reduce((t, v, k) => t + (v - mw) * (g[k] - mg), 0) / w.reduce((t, v) => t + (v - mw) ** 2, 0), glare = mg - gain * mw;
      if (gain > .15 && gain < 2 && Math.max(...w.map((v, k) => Math.abs(gain * v + glare - g[k]))) < .05 + .1 * gain) out[f + "," + r] = [gain, Math.max(0, glare)];
    }
    return out;
  }
  function judge(px, i, colours) {
    const count = [0, 0, 0], board = colours[(i % 8 + (i >> 3)) % 2 ? "light" : "dark"];
    for (const p of px) {
      const f = [misfit(p, board, SHADE.board), misfit(p, colours.white, SHADE.white), misfit(p, colours.black, SHADE.black)];
      count[f.indexOf(Math.min(...f))]++;
    }
    const share = count.map(c => c / px.length), sorted = [...share].sort((a, b) => a - b);
    return [share.indexOf(sorted[2]), .5 + (sorted[2] - sorted[1]) * .9];
  }
  function square(page, i, colours, light) {
    const px = middle(page, i).filter((_, k) => k % 3 === 0), at = ([gain, glare]) => px.map(p => p.map(v => Math.max(1e-3, (v - glare) / gain)));
    const near = [0, 1].flatMap(a => [0, 1].map(b => light[(i % 8 + a) + "," + ((i >> 3) + b)])).filter(Boolean);
    let [kind, sure] = judge(px, i, colours);
    if (near.length) {
      const [other, sure2] = judge(at([0, 1].map(c => pct(near.map(n => n[c]), 50))), i, colours);
      sure = other !== kind ? Math.min(sure2, .5) : Math.max(sure, sure2); kind = other;
      const deep = near.reduce((a, b) => b[0] < a[0] || (b[0] === a[0] && b[1] < a[1]) ? b : a), glares = near.map(n => n[1]).sort((a, b) => a - b).slice(-2);
      if (judge(at(deep), i, colours)[0] !== kind || glares[0] > GLARE) sure = Math.min(sure, .5);
    }
    return [".wb"[kind], Math.round(Math.min(1, Math.max(0, sure)) * 1000) / 1000];
  }

  const round = a => a.map(v => Math.round(v * 1e4) / 1e4);
  return {
    read(rgba, colours) {
      const { page, flat, notes } = straighten(rgba), use = colours || DEFAULT, light = localLight(page, use);
      const got = Array.from({ length: 64 }, (_, i) => square(page, i, use, light));
      return { squares: got.map(g => g[0]).join(""), sure: got.map(g => g[1]), flat, notes };
    },
    learn_board(rgba, colours) {
      const { page, flat, notes } = straighten(rgba), out = { ...(colours || DEFAULT) };
      ["dark", "light"].forEach((name, parity) => {
        const px = []; for (let i = 0; i < 64; i++) if ((i % 8 + (i >> 3)) % 2 === parity) px.push(median3(middle(page, i)));
        for (let c = 0; c < 3; c++) { const v = px.map(p => p[c]), m = mean(v); if (Math.sqrt(mean(v.map(a => (a - m) ** 2))) / m > .45) { flat.delete(); throw new CannotRead("The board does not look empty, or part of it is in deep shadow."); } }
        out[name] = round(median3(px));
      });
      return { colours: out, flat, notes };
    },
    learn_pieces(rgba, colours) {
      const { page, flat, notes } = straighten(rgba), out = { ...(colours || DEFAULT) };
      for (const [name, from] of [["white", 0], ["black", 48]]) {
        let px = []; for (let i = from; i < from + 16; i++) px.push(...middle(page, i));
        const lum = px.map(mean), lo = pct(lum, 25), hi = pct(lum, 85);
        out[name] = round(median3(px.filter((_, j) => lum[j] > lo && lum[j] < hi)));
      }
      if (mean(out.white) < 2.5 * mean(out.black)) { flat.delete(); throw new CannotRead("I can't tell the two sides apart. White belongs on rows 1 and 2, black on rows 7 and 8."); }
      return { colours: out, flat, notes };
    },
  };
}
