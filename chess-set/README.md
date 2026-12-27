# Chess set for the robot

## Print

- one-colour-plate.stl holds 17 pieces: king, 2 queens (one spare), 2 rooks, 2 bishops, 2 knights, 8 pawns.
Print it twice: once in matte white PLA, once in matte black. It needs a 180 mm bed or larger.
- Or print the single files: per colour 1 king, 2 queens, 2 rooks, 2 bishops, 2 knights, 8 pawns.
- 0.16 mm layers, 4 walls, 25% infill, no supports. About 97 g per colour, so 200 g in total.
- Print one pawn and one knight first.

## Sizes

Every base is 25 mm. Heights: pawn 38, knight 43, bishop 45, rook 45, queen 51, king 60 mm.

## Weight

Printed pieces are light (5 to 8 g). Glue a 1p coin (20.3 mm) under each base, then felt or paper over it.

## Board

Pick one: board-a3-sage.pdf, board-a3-slate.pdf or board-a3-clay.pdf. All have 34 mm squares and four
markers for the camera. Print it on A3 at 100% ("actual size"),
on matte paper or card. The 50 mm line on it should measure 50 mm.
`make_boards.py` draws them, if you want other colours.

## Credit

Pieces: "scad-chess" by Harpo / Quaternion Media and engrenage, based on OpenSCAD Chess by Tim Edwards and
Dan Michitsch. https://github.com/quaternionmedia/scad-chess  Licence: CC BY 4.0,
https://creativecommons.org/licenses/by/4.0/  Changes: scaled to 125%, pawn made from the set's alternate
profile, exported and arranged for printing.
