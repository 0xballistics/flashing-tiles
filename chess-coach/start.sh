#!/bin/sh
# Sets up on the first run, then starts the coach.
cd "$(dirname "$0")" || exit 1
[ -d .venv ] || python3 -m venv .venv || exit 1
pip=".venv/bin/pip install -q"
$pip -r requirements.txt || exit 1
if ! .venv/bin/python -c "import maia3, torch" 2>/dev/null; then
  echo "Installing Maia. This takes a few minutes the first time."
  index=""
  [ "$(uname)" = Linux ] && index="--index-url https://download.pytorch.org/whl/cpu"
  $pip torch $index && $pip numpy huggingface-hub \
    && $pip --no-deps https://github.com/CSSLab/maia3/archive/1e13597c42d4858b7cfd7cfdae01e297263364b2.zip \
    || echo "Maia could not be installed. You can still play Stockfish."
fi
[ -f .env ] || cp .env.example .env
exec .venv/bin/python -m coach
