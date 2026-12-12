"""Exchange-calibrated clock: the Docker VM clock can drift by hundreds of milliseconds from OKX."""
import time

import httpx

URL = "https://www.okx.com/api/v5/public/time"


class OKXClock:
    def __init__(self, max_rtt_ms=1500):
        self.offset_ms, self.rtt_ms, self.checked_ms, self.max_rtt_ms = 0, None, 0, max_rtt_ms

    def now(self):
        return int(time.time() * 1000) + self.offset_ms

    async def calibrate(self, client):
        """Best of three samples; a slow round trip is discarded rather than trusted."""
        best = None
        for _ in range(3):
            t0 = time.time() * 1000
            r = await client.get(URL, timeout=5)
            t1 = time.time() * 1000
            server = int(r.json()["data"][0]["ts"])
            rtt = t1 - t0
            if rtt <= self.max_rtt_ms and (best is None or rtt < best[0]):
                best = (rtt, server - (t0 + t1) / 2)
        if best:
            self.rtt_ms, self.offset_ms = int(best[0]), int(best[1])
        self.checked_ms = int(time.time() * 1000)
        return best is not None

    def state(self):
        return {"offset_ms": self.offset_ms, "rtt_ms": self.rtt_ms, "checked_ms": self.checked_ms}
