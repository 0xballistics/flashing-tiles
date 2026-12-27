"""Monthly spending cap, shared by the coach and the opponent."""
import datetime as dt
import json
import os
import threading
import time
import urllib.request

ROUTER = "https://openrouter.ai/api"
# US dollars per million tokens: input, output, reading the cache, writing it. Used for the cost of each game, and for the
# monthly total when OpenRouter's own figure is not available.
PRICES = {"fable": (8, 40, .2, 10), "opus": (4, 20, .2, 5), "sonnet": (2, 10, .1, 2.5), "haiku": (.1, .5, .01, .125)}


def price(model, usage):
    """The cost of one answer, or None for a model that is not in the list."""
    rate = next((r for name, r in PRICES.items() if name in model), None)
    get = usage.get if isinstance(usage, dict) else lambda k, d=0: getattr(usage, k, d)
    parts = [get(k, 0) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
    return sum(n * r for n, r in zip(parts, rate)) / 1e6 if rate else None


class Budget:
    def __init__(self, store):
        self.store = store
        self.limit = float(os.environ.get("MONTHLY_LIMIT_USD") or 25)
        self.key = os.environ.get("OPENROUTER_API_KEY")
        self.base = os.environ.get("OPENROUTER_BASE_URL") or ROUTER
        self.lock, self.cached, self.at = threading.Lock(), None, 0.0

    def add(self, who, usd, game=None):
        """Note what something cost, and for which game. `who` is watch, coach, study or opponent."""
        if usd and usd > 0:
            self.store.insert("spend", at=dt.datetime.now(dt.timezone.utc).isoformat(), who=who, usd=usd, game_id=game)

    def of_game(self, game):
        return {r["who"]: round(r["usd"], 4) for r in self.store.rows("SELECT who, sum(usd) usd FROM spend WHERE game_id=? GROUP BY who", game)}

    def _router(self):
        """OpenRouter's own figure for this key this month. It covers everything the key was used for."""
        with self.lock:
            if self.key and time.time() - self.at > 60:
                self.at = time.time()
                try:
                    req = urllib.request.Request(self.base + "/v1/key", headers={"Authorization": f"Bearer {self.key}"})
                    with urllib.request.urlopen(req, timeout=5) as r:
                        self.cached = float(json.load(r)["data"]["usage_monthly"])
                except Exception:
                    pass  # keep the last figure; the local estimate still applies
            return self.cached

    def shown(self):
        """The figure for the screen. Never waits for the network: it refreshes in the background."""
        if self.key and time.time() - self.at > 60:
            threading.Thread(target=self._router, daemon=True).start()
        return self._local() if self.cached is None else self.cached

    def _local(self):
        month = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
        return self.store.one("SELECT coalesce(sum(usd),0) s FROM spend WHERE substr(at,1,7)=?", month)["s"]

    def spent(self):
        """This month's total: OpenRouter's figure if there is one, else our own estimate."""
        real = self._router()
        return self._local() if real is None else real

    def ok(self):
        return self.spent() < self.limit
