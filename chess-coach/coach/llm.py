"""The language model as an opponent, and the checker for anything a model says about a position."""
import json
import os
import re

import chess

SAN = re.compile(r"\b(?:O-O-O|O-O|[KQRBN][a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?|[a-h]x[a-h][1-8](?:=[QRBN])?|[a-h][18]=[QRBN])")
PIECE_ON = re.compile(r"\b(king|queen|rook|bishop|knight|pawn) (?:on|at) ([a-h][1-8])\b", re.I)

SYSTEM = "You are playing a game of chess. Reply only with your move, copied exactly from the list you are given."
PRICE = (4e-6, 20e-6)  # USD per token in and out. Opus 5.6 rates, used only for the local spending estimate


def unsupported(text, boards, known=()):
    """Moves or piece placements in the text that no supplied position supports."""
    ok = {s.rstrip("+#") for s in known}
    for b in boards:
        ok |= {b.san(m).rstrip("+#") for m in b.legal_moves}
    bad = [m for m in SAN.findall(text) if m not in ok]
    for name, sq in PIECE_ON.findall(text):
        kind = chess.PIECE_NAMES.index(name.lower())
        if not any(b.piece_type_at(chess.parse_square(sq)) == kind for b in boards):
            bad.append(f"{name} on {sq}")
    return bad


def describe(board):
    side = {c: ", ".join(f"{chess.piece_name(p.piece_type)} {chess.square_name(s)}"
                         for s, p in board.piece_map().items() if p.color == c) for c in (True, False)}
    turn = "White" if board.turn else "Black"
    return f"FEN: {board.fen()}\nWhite: {side[True]}\nBlack: {side[False]}\n{turn} to move."


def schema(**props):
    return {"type": "object", "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
            "required": list(props), "additionalProperties": False}


def openrouter_name(model):
    """claude-opus-5-6 becomes anthropic/claude-opus-5.6. Names that already have a slash are left alone."""
    return model if "/" in model else "anthropic/" + re.sub(r"-(\d+)-(\d+)$", r"-\1.\2", model)


class LLM:
    def __init__(self, budget=None, role="OPPONENT"):
        self.budget, self.role = budget, role.lower()
        self.model = os.environ.get(role + "_MODEL") or "claude-opus-5-6"
        self.effort = os.environ.get(role + "_EFFORT") or "low"
        self.client, self.error, self.structured = None, None, True
        router, direct = os.environ.get("OPENROUTER_API_KEY"), os.environ.get("ANTHROPIC_API_KEY")
        if router or direct:
            import anthropic
            if router:  # same Messages API at a different address, and a different way of writing model names
                self.model = openrouter_name(self.model)
                self.client = anthropic.Anthropic(auth_token=router, api_key=None, timeout=60, max_retries=1,
                                                  base_url=os.environ.get("OPENROUTER_BASE_URL") or "https://openrouter.ai/api")
            else:
                self.client = anthropic.Anthropic(timeout=60, max_retries=1)

    @property
    def on(self):
        return self.client is not None

    def _send(self, prompt, shape, system):
        import anthropic
        common = {"model": self.model, "max_tokens": 8000, "system": system}
        if self.structured:
            try:
                return self.client.messages.create(
                    messages=[{"role": "user", "content": prompt}], **common,
                    output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": shape}})
            except anthropic.BadRequestError:
                if not self.model.count("/"):
                    raise
                self.structured = False  # this OpenRouter model or provider lacks the option, so ask in words
        ask = f"{prompt}\n\nReply with only a JSON object matching this schema:\n{json.dumps(shape)}"
        return self.client.messages.create(messages=[{"role": "user", "content": ask}], **common)

    def call(self, prompt, shape, system=SYSTEM):
        """One structured call. Returns a dict, or None on any failure so the game carries on."""
        if not self.on:
            return None
        if self.budget and not self.budget.ok():
            self.error = "The monthly spending limit is reached."
            return None
        try:
            r = self._send(prompt, shape, system)
            if self.budget:
                self.budget.add(self.role, r.usage.input_tokens * PRICE[0] + r.usage.output_tokens * PRICE[1])
            text = "".join(b.text for b in r.content if b.type == "text")
            data = json.loads(text[text.index("{"):text.rindex("}") + 1])
            if not all(isinstance(data.get(k), str) for k in shape["required"]):
                raise ValueError("The model's answer was missing a field.")
            self.error = None
            return data
        except Exception as e:  # network, auth, refusal, truncated JSON
            self.error = f"{type(e).__name__}: {str(e)[:200]}"
            return None
