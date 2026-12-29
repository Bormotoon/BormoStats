"""Performance report creation quotas, shared across accounts in one organization."""

from hashlib import sha256
from typing import Any
from uuid import uuid4

_RESERVE = """
local t=redis.call('TIME')
local now=t[1]*1000+math.floor(t[2]/1000)
local day=86400000
for i=1,2 do
    redis.call('ZREMRANGEBYSCORE',KEYS[i],'-inf',now-day)
end
for i=3,4 do
    redis.call('ZREMRANGEBYSCORE',KEYS[i],'-inf',now)
end
local n=tonumber(ARGV[2])
local limit=tonumber(ARGV[3])
if redis.call('ZCARD',KEYS[1])+n>limit or redis.call('ZCARD',KEYS[2])+n>2000 then
    return {0,60000,'daily'}
end
if redis.call('ZCARD',KEYS[3])>=1 or redis.call('ZCARD',KEYS[4])>=5 then
    return {0,5000,'report_busy'}
end
for k=1,n do
    local member=ARGV[1]..':'..k
    redis.call('ZADD',KEYS[1],now,member)
    redis.call('ZADD',KEYS[2],now,member)
end
for i=3,4 do redis.call('ZADD',KEYS[i],now+day,ARGV[1]) end
for i=1,4 do redis.call('PEXPIRE',KEYS[i],day+60000) end
return {1,0,''}
"""
_RELEASE = """
redis.call('ZREM',KEYS[1],ARGV[1])
redis.call('ZREM',KEYS[2],ARGV[1])
"""


def digest(value: Any) -> str:
    return sha256(str(value).encode()).hexdigest()


def keys(account: str, org: str) -> list[str]:
    # All keys share a Redis Cluster hash slot.
    prefix = "ozon:performance:{reports}:"
    a, o = prefix + "account:" + digest(account), prefix + "org:" + digest(org)
    return [a + ":daily", o + ":daily", a + ":active", o + ":active"]


def reserve(
    redis: Any, account: str, org: str, campaigns: int, active_campaigns: int
) -> tuple[str, int, str]:
    if not account or not org or not 1 <= campaigns <= 10 or active_campaigns < 1:
        raise ValueError("invalid_performance_quota_scope")
    token = uuid4().hex
    ks = keys(account, org)
    ok, delay, reason = redis.eval(
        _RESERVE, 4, *ks, token, campaigns, min(2000, active_campaigns * 240)
    )
    return (
        (token if ok else ""),
        int(delay),
        reason.decode() if isinstance(reason, bytes) else reason,
    )


def bind(redis: Any, account: str, uuid: str, token: str) -> None:
    redis.set("ozon:performance:report:" + digest([account, uuid]), token, ex=86460)


def release(redis: Any, account: str, org: str, uuid: str) -> None:
    key = "ozon:performance:report:" + digest([account, uuid])
    token = redis.get(key)
    if token:
        redis.eval(_RELEASE, 2, *keys(account, org)[2:], token)
        redis.delete(key)
