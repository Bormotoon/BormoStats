"""One Redis reservation per outbound Ozon attempt. No in-process fallback."""

from hashlib import sha256
from typing import Any
from uuid import uuid4

_CLOCK = """
local t = redis.call('TIME')
local now = t[1]*1000 + math.floor(t[2]/1000)
"""
_ACQUIRE = (
    _CLOCK
    + """
local token, lease, priority = ARGV[1], tonumber(ARGV[2]), ARGV[3]
local wait, reason = 0, ''
local child_blocked, checking_child = false, false
local function block(ms, why)
    if checking_child and ms > 0 then child_blocked = true end
    if ms > wait then wait, reason = ms, why end
end
local function capacity(key, limit, offset, why)
    local n = redis.call('ZCARD', key)
    if n >= limit then
        local oldest = redis.call('ZRANGE', key, n-limit, n-limit, 'WITHSCORES')
        block(tonumber(oldest[2])+offset-now, why)
    end
end
block(redis.call('PTTL', KEYS[1]), 'duplicate')
for i=4,#KEYS,3 do
    local j = 4+(i-4)/3*4
    checking_child = i > 4
    local limit, window = tonumber(ARGV[j]), tonumber(ARGV[j+1])
    local gap, parallel = tonumber(ARGV[j+2]), tonumber(ARGV[j+3])
    local events, active = KEYS[i], KEYS[i+1]
    block(redis.call('PTTL', KEYS[i+2]), 'cooldown')
    local last = redis.call('ZREVRANGE', events, 0, 0, 'WITHSCORES')
    if last[2] then block(tonumber(last[2])+gap-now, 'interval') end
    if gap <= window then
        redis.call('ZREMRANGEBYSCORE', events, '-inf', now-window)
        capacity(events, limit, window, 'window')
    end
    redis.call('ZREMRANGEBYSCORE', active, '-inf', now)
    capacity(active, parallel, 0, 'concurrency')
end

-- One arbitration ring per shared quota (the first policy), not per endpoint.
-- Only outstanding contenders reserve turns. A lost contender ages out.
local ring, pending = KEYS[2], KEYS[3]
local turn = tonumber(redis.call('GET', ring) or '0') % 20 + 1
local function ready(class)
    return class == priority or tonumber(redis.call('HGET', pending, class) or '0') > now
end
if not child_blocked and not redis.call('GET', KEYS[1]) then
    local chosen = 'history'
    if turn % 5 == 0 and ready('scheduled') then chosen = 'scheduled'
    elseif turn == 19 and ready('history') then chosen = 'history'
    elseif ready('manual') then chosen = 'manual'
    elseif ready('scheduled') then chosen = 'scheduled' end
    if chosen ~= priority then block(100, 'priority') end
    if wait > 0 then
        local expiry = now + wait + 2000
        local old = tonumber(redis.call('HGET', pending, priority) or '0')
        redis.call('HSET', pending, priority, math.max(expiry, old))
        if redis.call('PTTL', pending) < wait+2000 then
            redis.call('PEXPIRE', pending, wait+2000)
        end
    end
end
if wait > 0 then return {wait, reason} end
redis.call('HDEL', pending, priority)
redis.call('SET', ring, turn)
redis.call('SET', KEYS[1], token, 'PX', lease)
for i=4,#KEYS,3 do
    local j = 4+(i-4)/3*4
    local ttl = math.max(tonumber(ARGV[j+1]), tonumber(ARGV[j+2]))
    -- An interval longer than the window already enforces a single admission.
    if tonumber(ARGV[j+2]) > tonumber(ARGV[j+1]) then redis.call('DEL', KEYS[i]) end
    redis.call('ZADD', KEYS[i], now, token)
    redis.call('PEXPIRE', KEYS[i], ttl)
    redis.call('ZADD', KEYS[i+1], now+lease, token)
    if redis.call('PTTL', KEYS[i+1]) < lease then
        redis.call('PEXPIRE', KEYS[i+1], lease)
    end
end
return {0, ''}
"""
)

_RELEASE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
for i=2,#KEYS do redis.call('ZREM', KEYS[i], ARGV[1]) end
return redis.call('DEL', KEYS[1])
"""

_COOLDOWN = """
local old = redis.call('PTTL', KEYS[1])
local delay = tonumber(ARGV[1])
if delay > old and delay > 0 then
    redis.call('SET', KEYS[1], '1', 'PX', delay)
end
return math.max(old, delay)
"""


def _digest(value: str) -> str:
    if not value:
        raise ValueError("Empty Ozon quota identifier")
    return sha256(value.encode()).hexdigest()


class Gate:
    """Pass the shared arbitration group first, then any additional constraints."""

    def __init__(self, redis: Any, namespace: str = "ozon:gate") -> None:
        if not namespace or "{" in namespace or "}" in namespace:
            raise ValueError("Invalid namespace")
        self.redis = redis
        self.namespace = namespace

    def _base(self, scope: str) -> str:
        return f"{self.namespace}:{{{_digest(scope)}}}:"

    def acquire(
        self,
        scope: str,
        rules: dict[str, tuple[int, int, int, int]],
        unit: str,
        priority: str,
        lease_ms: int = 90000,
    ) -> tuple[str, int, str]:
        if not rules or priority not in ("manual", "scheduled", "history"):
            raise ValueError("Missing quota policy or invalid priority")
        if type(lease_ms) is not int or lease_ms <= 0:
            raise ValueError("Invalid lease")
        base = self._base(scope)
        groups = [_digest(group) for group in rules]
        token = ".".join([uuid4().hex, _digest(unit), *groups])
        ring = base + groups[0]
        keys = [base + "unit:" + _digest(unit), ring + ":turn", ring + ":pending"]
        params: list[int] = []
        for group, rule in zip(groups, rules.values(), strict=True):
            limit, window, interval, concurrency = rule
            if (
                not all(type(v) is int for v in rule)
                or min(limit, window, concurrency) <= 0
                or interval < 0
            ):
                raise ValueError("Invalid quota rule")
            keys.extend(base + group + suffix for suffix in (":events", ":active", ":pause"))
            params.extend(rule)
        wait, reason = self.redis.eval(
            _ACQUIRE, len(keys), *keys, token, lease_ms, priority, *params
        )
        return (
            "" if wait else token,
            int(wait),
            reason.decode() if isinstance(reason, bytes) else reason,
        )

    def release(self, scope: str, token: str) -> bool:
        if not token:
            return False
        _, unit, *groups = token.split(".")
        base = self._base(scope)
        keys = [base + "unit:" + unit, *(base + group + ":active" for group in groups)]
        return bool(self.redis.eval(_RELEASE, len(keys), *keys, token))

    def cooldown(self, scope: str, group: str, delay_ms: int) -> int:
        if type(delay_ms) is not int or delay_ms < 0:
            raise ValueError("Invalid cooldown")
        key = self._base(scope) + _digest(group) + ":pause"
        return int(self.redis.eval(_COOLDOWN, 1, key, delay_ms))
