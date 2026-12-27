"""Works out which pieces to move so that the board matches a target. No hardware here.

A board is 64 letters from a1, b1 to h8, white in capitals, '.' for empty. None as a source or destination is the tray.
"""
from collections import Counter

START = "RNBQKBNR" + "P" * 8 + "." * 32 + "p" * 8 + "rnbqkbnr"
SET = Counter(START.replace(".", "")) + Counter("Qq")  # one spare queen each, for promotion


class CannotDo(Exception):
    pass


def square(i):
    return "the tray" if i is None else "abcdefgh"[i % 8] + str(i // 8 + 1)


NAMES = dict(p="pawn", n="knight", b="bishop", r="rook", q="queen", k="king")


def called(piece):
    return ("white " if piece.isupper() else "black ") + NAMES[piece.lower()]


def off_board(board):
    """What must be in the tray, given what is on the board."""
    return SET - Counter(board.replace(".", ""))


def plan(have, want):
    """Steps (piece, source, destination), in an order where every destination is empty when its turn comes."""
    have, tray, steps = list(have), off_board(have), []

    def do(piece, src, dst):
        steps.append((piece, src, dst))
        if src is None:
            tray[piece] -= 1
        else:
            have[src] = "."
        if dst is None:
            tray[piece] += 1
        else:
            have[dst] = piece

    while True:
        need = [i for i in range(64) if want[i] != "." and have[i] != want[i]]
        spare = [i for i in range(64) if have[i] != "." and have[i] != want[i]]
        if not need and not spare:
            return steps
        free = [i for i in need if have[i] == "."]
        direct = next(((s, d) for d in free for s in spare if have[s] == want[d]), None)
        useless = next((s for s in spare if have[s] not in [want[d] for d in need]), None)
        stocked = next((d for d in free if tray[want[d]] > 0), None)
        if direct:
            do(have[direct[0]], *direct)
        elif useless is not None:
            do(have[useless], useless, None)
        elif stocked is not None:
            do(want[stocked], None, stocked)
        elif spare:  # pieces block each other in a circle: park one
            do(have[spare[0]], spare[0], None)
        else:
            raise CannotDo(f"There is no {called(want[need[0]])} left for {square(need[0])}.")


def settle(belief, seen, sure, step=None):
    """Correct what we believe after a look. The camera sees colours only, so this handles one stray piece per colour."""
    belief = list(belief)
    colour = lambda x: "." if x == "." else "w" if x.isupper() else "b"
    for c in "wb":
        gone = [i for i in range(64) if colour(belief[i]) == c and seen[i] != c and sure[i] >= .9]
        new = [i for i in range(64) if colour(belief[i]) != c and seen[i] == c and sure[i] >= .9]
        if not gone and not new:
            continue
        if len(gone) == len(new) == 1:
            belief[new[0]], belief[gone[0]] = belief[gone[0]], "."
        elif len(gone) == 1 and not new and step and step[1] is None and step[2] == gone[0]:
            belief[gone[0]] = "."  # it never left the tray
        else:
            raise CannotDo("I have lost track of which piece is where")
    return "".join(belief)
