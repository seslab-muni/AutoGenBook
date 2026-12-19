"""Adaptive concurrency limit for LLM requests.

A request holds a slot while it is in flight. AIMD with a learned ceiling:

- A 429/503 halves the effective limit (at most once per second, so one burst
  of rejections counts once) and starts a cooldown. After the cooldown each
  run of `recover_after` successful requests raises the limit by one, up to
  the *ceiling*. Workers therefore slow down together instead of all
  sleeping and retrying at once.
- The ceiling starts at the configured maximum and is lowered by one when the
  limit is at the ceiling and that level proves too much for the endpoint: a
  throttle within `probe_window_s` of climbing to it, or a second throttle
  there. Throttles below the ceiling (a straggler answered after the cut, a
  burst from other clients) only halve the limit. A 429 that names the
  gateway's own parallel limit (`Current limit: N`) caps the ceiling and the
  limit at N-1 for good: the gateway counts a request as in flight a little
  longer than the client does, so running exactly at its limit leaves no
  headroom.
- After `probe_after_s` without a throttle the ceiling is raised by one (never
  above the gateway's own cap), so a burst of load from other clients of a
  shared endpoint does not pin the run at a low level for hours. A probe that
  fails doubles the quiet time needed for the next one (up to
  `probe_max_s`); one that holds for `probe_window_s` at its level resets it.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import AsyncIterator, Callable


class AdaptiveLimiter:
    def __init__(
        self,
        max_limit: int,
        *,
        cooldown_s: float = 30.0,
        recover_after: int = 5,
        probe_window_s: float = 60.0,
        probe_after_s: float = 600.0,
        probe_max_s: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[int, int, str], None] | None = None,
    ) -> None:
        if max_limit < 1:
            raise ValueError("max_limit must be >= 1")
        self.max_limit = max_limit
        self.limit = max_limit
        self.ceiling = max_limit
        self.gateway_cap: int | None = None
        self.in_flight = 0
        self.cooldown_s = cooldown_s
        self.recover_after = recover_after
        self.probe_window_s = probe_window_s
        self.probe_max_s = probe_max_s
        self.probe_after_s = probe_after_s
        self._probe_after_s = probe_after_s
        self._probe_level: int | None = None  # a probed ceiling not yet proven
        self._clock = clock
        now = clock()
        self._cooldown_until = 0.0
        self._last_cut = -1e9
        self._last_throttle = -1e9
        self._raised_at = -1e9  # when the limit last climbed, and to which level
        self._raised_to = 0
        self._ceiling_changed = now
        self._level_throttles: dict[int, int] = {}
        self._successes = 0
        self._cond: asyncio.Condition | None = None
        self._on_change = on_change
        self.peak_in_flight = 0
        self.throttle_events = 0

    def _condition(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    async def acquire(self) -> None:
        cond = self._condition()
        async with cond:
            await cond.wait_for(lambda: self.in_flight < self.limit)
            self.in_flight += 1
            self.peak_in_flight = max(self.peak_in_flight, self.in_flight)

    async def release(self) -> None:
        cond = self._condition()
        async with cond:
            self.in_flight = max(0, self.in_flight - 1)
            cond.notify_all()

    @contextlib.asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        await self.acquire()
        try:
            yield
        finally:
            await self.release()

    # ------------------------------------------------------------ feedback
    def _notify(self, old: int, new: int, reason: str) -> None:
        if self._on_change is not None and old != new:
            self._on_change(old, new, reason)

    def _lower_ceiling(self, value: int, now: float) -> None:
        value = max(1, value)
        if value >= self.ceiling:
            return
        if self._probe_level is not None and self.ceiling >= self._probe_level:
            # The probe failed: the endpoint still refuses that level, test it less often.
            self._probe_after_s = min(self.probe_max_s, self._probe_after_s * 2)
        self._probe_level = None
        old, self.ceiling = self.ceiling, value
        self._ceiling_changed = now
        self.limit = min(self.limit, value)
        self._notify(old, value, "ceiling")

    def on_throttle(self, gateway_limit: int | None = None) -> None:
        """A 429/503. `gateway_limit`: the parallel-request limit the gateway
        named in its reply, when it did."""
        now = self._clock()
        level = self.limit
        self.throttle_events += 1
        self._successes = 0
        self._cooldown_until = now + self.cooldown_s
        self._last_throttle = now
        if gateway_limit is not None:
            cap = max(1, gateway_limit - 1)
            self.gateway_cap = cap if self.gateway_cap is None else min(self.gateway_cap, cap)
            self._lower_ceiling(cap, now)
        if now - self._last_cut < 1.0:
            return
        self._last_cut = now
        if level == self.ceiling > 1:
            count = self._level_throttles[level] = self._level_throttles.get(level, 0) + 1
            just_raised = level == self._raised_to and now - self._raised_at < self.probe_window_s
            if count >= 2 or just_raised:
                self._lower_ceiling(level - 1, now)
        old = self.limit
        self.limit = max(1, min(self.ceiling, level // 2))
        self._notify(old, self.limit, "throttled")

    def on_success(self) -> None:
        now = self._clock()
        top = min(self.max_limit, self.gateway_cap or self.max_limit)
        quiet = min(now - self._last_throttle, now - self._ceiling_changed)
        if self.ceiling < top and quiet >= self._probe_after_s:
            old = self.ceiling
            self.ceiling += 1
            self._ceiling_changed = now
            # The new level is judged afresh: only a throttle soon after reaching it counts.
            self._level_throttles = {lvl: n for lvl, n in self._level_throttles.items() if lvl < self.ceiling}
            self._probe_level = self.ceiling
            self._notify(old, self.ceiling, "probe")
        if (
            self._probe_level is not None and self.limit >= self._probe_level
            and now - self._raised_at >= self.probe_window_s and now - self._last_throttle >= self.probe_window_s
        ):
            self._probe_level = None  # the probed level held
            self._probe_after_s = self.probe_after_s
        if self.limit >= self.ceiling or now < self._cooldown_until:
            return
        self._successes += 1
        if self._successes >= self.recover_after:
            self._successes = 0
            old = self.limit
            self.limit = min(self.ceiling, self.limit + 1)
            self._raised_at, self._raised_to = now, self.limit
            self._notify(old, self.limit, "recovered")
