"""A brake on wrong tokens: too many failed bearer-token checks from one address answer 429.

Found 28 Dec 2026 by the red team (edge-redteam WEB-AUTH-LOCKOUT): every wrong token was
answered 401, as often as it was asked. Now, after ``max_failures`` failed checks from one
client address within ``window_s`` seconds, every request from that address that needs a token
is answered 429 with Retry-After until the oldest of those failures is older than the window.

- Only a request that sends an Authorization header and is refused counts. A request without
  one (the web view asking whether a proxy signed it in) is not a guess and is not counted.
- A successful request is never counted.
- The key is the direct peer address: the app has no trusted-proxy setting, so behind a proxy
  (EdgeShell's /intelligence/) the limit is per proxy, and the proxy's own sign-in is the
  first line of defence.
- Memory is bounded: expired entries are dropped, and at most ``max_clients`` addresses are
  tracked (the one seen longest ago goes first).
"""
import threading
import time
from collections import OrderedDict, deque


class AuthLimiter:
    def __init__(self, max_failures=10, window_s=300, max_clients=4096, clock=time.monotonic):
        self.max_failures, self.window_s, self.max_clients = max_failures, window_s, max_clients
        self._clock = clock
        self._lock = threading.Lock()
        self._fails = OrderedDict()            # address -> deque of failure times (oldest first)

    def _prune(self, addr, now):
        q = self._fails.get(addr)
        if q is None:
            return None
        while q and q[0] <= now - self.window_s:
            q.popleft()
        if not q:
            del self._fails[addr]
            return None
        return q

    def retry_after(self, addr):
        """Seconds to wait when the address is limited now, else 0."""
        with self._lock:
            now = self._clock()
            q = self._prune(addr, now)
            if q is None or len(q) < self.max_failures:
                return 0
            return max(1, int(q[-self.max_failures] + self.window_s - now + 0.999))

    def failed(self, addr):
        with self._lock:
            now = self._clock()
            q = self._prune(addr, now)
            if q is None:
                if len(self._fails) >= self.max_clients:
                    for old in list(self._fails)[:max(1, self.max_clients // 8)]:   # expired first, then oldest
                        if self._prune(old, now) is not None and len(self._fails) >= self.max_clients:
                            del self._fails[old]
                q = self._fails[addr] = deque(maxlen=self.max_failures)
            q.append(now)
            self._fails.move_to_end(addr)

    def __len__(self):
        return len(self._fails)
