"""Monthly spending cap, shared by the coach and the opponent."""
import datetime as dt
import json
import os
import threading
import time
import urllib.request

ROUTER = "https://openrouter.ai/api"


class Budget:
    def __init__(self, store):
        self.store = store
        self.limit = float(os.environ.get("MONTHLY_LIMIT_USD") or 25)
        self.key = os.environ.get("OPENROUTER_API_KEY")
        self.base = os.environ.get("OPENROUTER_BASE_URL") or ROUTER
        self.lock, self.cached, self.at = threading.Lock(), None, 0.0

    def add(self, who, usd):
        if usd > 0:
            self.store.insert("spend", at=dt.datetime.now(dt.timezone.utc).isoformat(), who=who, usd=usd)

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
            return self.cached or 0.0

    def shown(self):
        """The figure for the screen. Never waits for the network: it refreshes in the background."""
        if self.key and time.time() - self.at > 60:
            threading.Thread(target=self._router, daemon=True).start()
        return max(self._local(), self.cached or 0.0)

    def _local(self):
        month = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
        return self.store.one("SELECT coalesce(sum(usd),0) s FROM spend WHERE substr(at,1,7)=?", month)["s"]

    def spent(self):
        return max(self._local(), self._router())

    def ok(self):
        return self.spent() < self.limit
