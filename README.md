# Flashing tiles

A chess coach that is growing into a chess robot: play on screen now, and on a real board with an arm later.

| Folder | What it is |
|---|---|
| [`chess-coach/`](chess-coach) | The app. Play Maia, Stockfish or a language model in the browser, with a coach you can talk to. It also has the server side of the physical board and a simulated robot |
| [`board-reader/`](board-reader) | A web page that reads a photo of the printed board: each square empty, white or black |
| [`chess-set/`](chess-set) | The pieces to 3D print and the A3 board with camera markers |

## Quick start

```
cd chess-coach
cp .env.example .env        # add an OpenRouter or Anthropic key, or leave it empty to play without the coach
docker compose --profile sim up --build -d
```

The app is at http://localhost:8000 and the simulated robot at http://localhost:8001.

For the board reader: `cd board-reader && python3 -m http.server 8002`, then open http://localhost:8002.

## Where it stands

- Works: the app, the simulated robot, and the reader on computer-made photos.
- Not tested yet: photos of the real board.
- Not built yet: the arm, and the link from a camera to the app.

`board-reader/reader.js` is a copy of `chess-coach/robot/camera.py` in JavaScript. Change both together.

## Licence

GPL-3.0, see [LICENSE](LICENSE). These parts come from others and keep their own licences:

| Part | Licence |
|---|---|
| [Chessground](https://github.com/lichess-org/chessground), in `chess-coach/coach/static/vendor/` | GPL-3.0 |
| [Maia-3](https://github.com/CSSLab/maia3), downloaded when the app is built | AGPL-3.0 |
| [OpenCV](https://opencv.org), as [opencv-js](https://github.com/TechStark/opencv-js), in `board-reader/opencv.js` | Apache-2.0 |
| Pieces from [scad-chess](https://github.com/quaternionmedia/scad-chess), changed, in `chess-set/` | CC BY 4.0 |
