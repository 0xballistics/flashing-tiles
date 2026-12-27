"""Reads a photo of the board: 64 squares, each empty, white or black, with a confidence for each.

The printed board has a marker in each corner area. They tell us where every square is, from any angle, and their
black and white parts show how bright and what colour the light is in each corner. A square is then judged by the
middle of it, where a neighbour's leaning top cannot reach: does it look like bare board, a white piece or a black one?
"""
import json

import cv2
import numpy as np

SQUARE, PAGE = 34.0, (420.0, 297.0)                       # mm, as in the board PDFs
LEFT, TOP = (PAGE[0] - 8 * SQUARE) / 2, (PAGE[1] - 8 * SQUARE) / 2
MARKER, GAP = 30.0, 14.0
CORNERS = {0: (LEFT - GAP - MARKER, TOP), 1: (LEFT + 8 * SQUARE + GAP, TOP),                    # top left of each, in mm
           2: (LEFT + 8 * SQUARE + GAP, TOP + 8 * SQUARE - MARKER), 3: (LEFT - GAP - MARKER, TOP + 8 * SQUARE - MARKER)}
SCALE = 4                                                  # pixels per mm in the straightened picture
MIDDLE = 9.0                                               # mm: radius of the part of a square that is judged
NAMES = [f + r for r in "12345678" for f in "abcdefgh"]

# Blue, green, red, in linear light where paper is 1. A first guess: learn_board and learn_pieces measure the real ones.
DEFAULT = {"light": [0.45, 0.39, 0.33], "dark": [0.20, 0.15, 0.11], "white": [0.46, 0.48, 0.48], "black": [0.035, 0.035, 0.035]}
SHADE = {"board": (0.45, 1.25), "white": (0.35, 1.35), "black": (0.4, 4.0)}  # how much light or shade each may show

GLARE = .10                                               # a reflection this strong makes a square unsure


class CannotRead(Exception):
    pass


def centre(i):
    """Middle of square number i (a1 is 0, h8 is 63), in mm on the page, y downwards."""
    return LEFT + (i % 8 + .5) * SQUARE, TOP + (7 - i // 8 + .5) * SQUARE


def linear(img):
    x = img.astype(np.float32) / 255
    return np.where(x <= .04045, x / 12.92, ((x + .055) / 1.055) ** 2.4)


class Reader:
    def __init__(self, colours=None):
        self.colours = {k: list(v) for k, v in (colours or DEFAULT).items()}
        self.calibrated = colours is not None
        p = cv2.aruco.DetectorParameters()
        p.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        self.finder = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), p)

    # Finding the board ------------------------------------------------------
    def markers(self, img):
        grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        found = {}
        for attempt in (grey, cv2.createCLAHE(3, (8, 8)).apply(grey), cv2.resize(grey, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)):
            k = grey.shape[1] / attempt.shape[1]
            quads, ids, _ = self.finder.detectMarkers(attempt)
            for q, i in zip(quads, [] if ids is None else np.ravel(ids)):
                if int(i) in CORNERS:
                    found.setdefault(int(i), np.asarray(q, np.float32).reshape(4, 2) * k)
            if len(found) == 4:
                break
        return found

    def straighten(self, img):
        """The page seen from straight above, SCALE pixels per mm, in linear light, plus notes on the photo."""
        found = self.markers(img)
        if len(found) < 3:
            names = {0: "top left", 1: "top right", 2: "bottom right", 3: "bottom left"}
            raise CannotRead("I can't see the corner markers: " + ", ".join(names[i] for i in CORNERS if i not in found)
                             + ". Get the whole sheet in the photo, in focus, with nothing on the markers.")
        src = np.concatenate([found[i] for i in found])
        dst = np.concatenate([np.array([(0, 0), (1, 0), (1, 1), (0, 1)], np.float32) * MARKER + CORNERS[i] for i in found])
        H, _ = cv2.findHomography(src, dst.astype(np.float32), 0)
        off = np.linalg.norm(cv2.perspectiveTransform(src[None], H)[0] - dst, axis=1)
        sizes = [np.linalg.norm(q - np.roll(q, 1, 0), axis=1).mean() for q in found.values()]
        notes = []
        if off.max() > 2:
            notes.append("The sheet does not look flat. Tape down its corners.")
        if max(sizes) / min(sizes) > 1.35:
            notes.append("The phone is at a strong angle. Hold it above the middle of the board.")
        if min(sizes) < 25:
            notes.append("The board is small in the photo. Move closer, or use a higher resolution.")
        size = (int(PAGE[0] * SCALE), int(PAGE[1] * SCALE))
        flat = cv2.warpPerspective(img, np.diag([SCALE, SCALE, 1.0]) @ H, size, flags=cv2.INTER_AREA if min(sizes) > MARKER * SCALE else cv2.INTER_LINEAR)
        return self.even_light(flat, found), flat, notes

    def even_light(self, flat, found):
        """Divide out the lamp: each marker gives its black and its white, and the rest of the page is in between."""
        lin, at, low, high = linear(flat), [], [], []
        for i in found:
            x, y = CORNERS[i]
            a, b = int((x + 1) * SCALE), int((y + 1) * SCALE)
            patch = lin[b:b + int((MARKER - 2) * SCALE), a:a + int((MARKER - 2) * SCALE)].reshape(-1, 3)
            lum = patch.mean(1)
            at.append((x + MARKER / 2, y + MARKER / 2))
            low.append(np.median(patch[lum <= np.percentile(lum, 25)], 0))
            high.append(np.median(patch[lum >= np.percentile(lum, 92)], 0))
        at, low, high = np.array(at), np.array(low), np.array(high)
        # paper and ink are not perfectly white and black
        gain = np.maximum(high - low, .02) / .80
        base = np.maximum(low - .035 * gain, 0)
        A = np.c_[np.ones(len(at)), (at - np.array(PAGE) / 2) / 200]
        fit = lambda v: np.linalg.lstsq(A, v, rcond=None)[0]          # a plane through the corners
        h, w = flat.shape[:2]
        gx, gy = np.meshgrid((np.arange(w) / SCALE - PAGE[0] / 2) / 200, (np.arange(h) / SCALE - PAGE[1] / 2) / 200)
        plane = lambda c: (c[0] + gx[..., None] * c[1] + gy[..., None] * c[2]).astype(np.float32)
        return np.clip((lin - np.clip(plane(fit(base)), 0, None)) / np.maximum(plane(fit(gain)), gain.min() * .5), 1e-3, 3)

    def local_light(self, page):
        """Light at each point where squares meet. A piece's base never reaches there, so what shows is bare board, dark
        and light side by side. Together they tell a shadow (both dimmer) from a reflection (both brighter by as much)."""
        dark, light = np.array(self.colours["dark"]), np.array(self.colours["light"])
        out = {}
        for r in range(9):
            for f in range(9):
                x, y = (LEFT + f * SQUARE) * SCALE, (TOP + (8 - r) * SQUARE) * SCALE
                want, got = [], []
                for df, dr in ((-1, -1), (0, -1), (-1, 0), (0, 0)):
                    if 0 <= f + df < 8 and 0 <= r + dr < 8:
                        cx, cy = int(x + (df + .5) * 2 * 3 * SCALE), int(y - (dr + .5) * 2 * 3 * SCALE)   # 3 mm in from both edges
                        got.append(np.median(page[cy - 5:cy + 6, cx - 5:cx + 6].reshape(-1, 3), 0))
                        want.append(dark if (f + df + r + dr) % 2 == 0 else light)
                if len(got) < 2:
                    continue
                want, got = np.array(want), np.array(got)
                w, g = want - want.mean(), got - got.mean()
                gain = (w * g).sum() / (w * w).sum()
                glare = got.mean() - gain * want.mean()
                if .15 < gain < 2 and np.abs(gain * want + glare - got).max() < .05 + .1 * gain:   # else something covers it
                    out[f, r] = gain, max(0.0, glare)
        return out

    # Judging squares ------------------------------------------------------------
    def middle(self, page, i):
        x, y = (v * SCALE for v in centre(i))
        r = int(MIDDLE * SCALE)
        yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
        return page[int(y) - r:int(y) + r + 1, int(x) - r:int(x) + r + 1][xx ** 2 + yy ** 2 <= r * r]

    def misfit(self, px, base, shade):
        """How badly pixels fit a colour that may be lit more or less strongly. Works on ratios, so shadows cost little."""
        d = np.log(px + .02) - np.log(np.array(base, np.float32) + .02)
        s = d.mean(1, keepdims=True)
        over = s - np.clip(s, np.log(shade[0]), np.log(shade[1]))
        return (((d - s) / .10) ** 2).sum(1) + ((over / .25) ** 2)[:, 0] + (s[:, 0] / 1.2) ** 2

    def judge(self, px, i):
        board = self.colours["dark" if (i % 8 + i // 8) % 2 == 0 else "light"]
        fits = np.stack([self.misfit(px, board, SHADE["board"]), self.misfit(px, self.colours["white"], SHADE["white"]),
                         self.misfit(px, self.colours["black"], SHADE["black"])])
        share = np.bincount(fits.argmin(0), minlength=3) / px.shape[0]
        kind = int(share.argmax())
        # one clear answer is certain; a mixed square is not
        return kind, .5 + (share[kind] - np.sort(share)[-2]) * .9

    def square(self, page, i, light):
        px = self.middle(page, i)[::3]
        near = [light[k] for k in ((i % 8 + a, i // 8 + b) for a in (0, 1) for b in (0, 1)) if k in light]
        kind, sure = self.judge(px, i)
        if near:
            gain, glare = np.median(near, 0)
            other, sure2 = self.judge(np.maximum((px - glare) / gain, 1e-3), i)
            sure = min(sure2, .5) if other != kind else max(sure, sure2)
            kind = other
            deep = min(near)                                  # the edge of a hard shadow may cross the square
            if self.judge(np.maximum((px - deep[1]) / deep[0], 1e-3), i)[0] != kind or sorted(g for _, g in near)[-2:][0] > GLARE:
                sure = min(sure, .5)
        return ".wb"[kind], float(np.clip(sure, 0, 1))

    def read(self, img):
        """Returns (64 characters from a1 to h8, 64 confidences, details)."""
        page, flat, notes = self.straighten(img)
        light = self.local_light(page)
        got = [self.square(page, i, light) for i in range(64)]
        return "".join(g[0] for g in got), [round(min(1.0, g[1]), 3) for g in got], {"flat": flat, "notes": notes}

    # Learning this board and this set ----------------------------------------------
    def learn_board(self, img):
        """From a photo of the empty board."""
        page, flat, notes = self.straighten(img)
        for name, parity in (("dark", 0), ("light", 1)):
            px = np.stack([np.median(self.middle(page, i), 0) for i in range(64) if (i % 8 + i // 8) % 2 == parity])
            if (px.std(0) / px.mean(0)).max() > .45:
                raise CannotRead("The board does not look empty, or part of it is in deep shadow.")
            self.colours[name] = [round(float(v), 4) for v in np.median(px, 0)]
        self.calibrated = True
        return {"flat": flat, "notes": notes}

    def learn_pieces(self, img):
        """From a photo of the starting position."""
        page, flat, notes = self.straighten(img)
        for name, rows in (("white", range(0, 16)), ("black", range(48, 64))):
            px = np.concatenate([self.middle(page, i) for i in rows])
            lum = px.mean(1)
            px = px[(lum > np.percentile(lum, 25)) & (lum < np.percentile(lum, 85))]
            self.colours[name] = [round(float(v), 4) for v in np.median(px, 0)]
        w, b = np.mean(self.colours["white"]), np.mean(self.colours["black"])
        if w < 2.5 * b:
            raise CannotRead("I can't tell the two sides apart. White belongs on rows 1 and 2, black on rows 7 and 8.")
        return {"flat": flat, "notes": notes}

    def save(self, path):
        path.write_text(json.dumps(self.colours))

    @classmethod
    def load(cls, path):
        return cls(json.loads(path.read_text())) if path.exists() else cls()
