"""Token bucket rate limiting: one bucket per client plus one for everybody."""

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable

Clock = Callable[[], float]


class TokenBucket:
    """A bucket holding up to ``burst`` tokens, refilled at ``rate_per_minute``.

    Not thread-safe on its own; ``Limiter`` serialises access with a lock.
    """

    def __init__(self, rate_per_minute: float, burst: float, clock: Clock = time.monotonic) -> None:
        self._rate = rate_per_minute / 60.0
        self._burst = burst
        self._clock = clock
        self._tokens = float(burst)
        self._stamp = clock()

    def wait(self) -> float:
        """Seconds until a token is available (0 if one is now). Takes nothing."""
        now = self._clock()
        elapsed = max(0.0, now - self._stamp)
        self._stamp = now
        self._tokens = min(self._burst, self._tokens + elapsed * self._rate)
        if self._tokens >= 1:
            return 0.0
        return (1 - self._tokens) / self._rate

    def spend(self) -> None:
        self._tokens -= 1

    def take(self) -> float:
        """Take a token. Returns 0 if allowed, else the seconds until one is."""
        delay = self.wait()
        if delay == 0:
            self.spend()
        return delay


class Limiter:
    """Allows a request only if both the client's bucket and the overall bucket have a token."""

    def __init__(
        self,
        per_client: tuple[float, float],
        overall: tuple[float, float],
        max_clients: int = 10_000,
        clock: Clock = time.monotonic,
    ) -> None:
        self._per_client = per_client
        self._clock = clock
        self._max_clients = max_clients
        self._overall = TokenBucket(*overall, clock=clock)
        self._clients: OrderedDict[Hashable, TokenBucket] = OrderedDict()
        # Buckets for checks outside the overall limit, kept apart so that requests from
        # many addresses cannot push out a counted client's bucket and reset its limit.
        self._outside: OrderedDict[Hashable, TokenBucket] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, client: Hashable, *, overall: bool = True) -> float:
        """Count one request. Returns 0 if allowed, else the seconds the client should wait.

        With ``overall`` false the request leaves the shared bucket alone.
        """
        with self._lock:
            buckets = self._clients if overall else self._outside
            bucket = buckets.get(client)
            if bucket is None:
                bucket = TokenBucket(*self._per_client, clock=self._clock)
            delay = bucket.wait()
            if overall:
                delay = max(delay, self._overall.wait())
            if delay == 0:
                bucket.spend()
                if overall:
                    self._overall.spend()
            self._remember(buckets, client, bucket)
            return delay

    def _remember(
        self, buckets: OrderedDict[Hashable, TokenBucket], client: Hashable, bucket: TokenBucket
    ) -> None:
        buckets[client] = bucket
        buckets.move_to_end(client)
        while len(buckets) > self._max_clients:
            buckets.popitem(last=False)
