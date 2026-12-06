"""客户端解析器缓存：正缓存（带 TTL）与否定缓存（NXDOMAIN，带否定 TTL）。

刻意做成与真实 DNS 缓存一致的语义：

- 条目在写入时按 ``fetched_at + ttl`` 确定绝对过期时刻；TTL 之后的权威
  TTL 调整不会回溯影响已缓存条目（这正是“提前降 TTL 必须等待旧 TTL 排空”
  的原因）。
- 命中未过期的否定条目直接返回 NXDOMAIN，不再发起查询（否定缓存）。
- 过期条目在读取时惰性删除。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

CacheKey = tuple[str, str]


@dataclass(frozen=True)
class RR:
    """一条极简资源记录：名字、类型、rdata、TTL。"""

    name: str
    rtype: str
    rdata: str
    ttl: int


@dataclass
class CacheEntry:
    key: CacheKey
    positive: bool
    rrs: tuple[RR, ...] = ()
    ttl: int = 0
    fetched_at: float = 0.0
    expires_at: float = 0.0
    neg_ttl: int = 0
    #: 该条目指向的服务代际，用于预言机/统计："old" / "new" / ""
    fleet: str = ""
    node_id: str = ""

    def is_fresh(self, now: float) -> bool:
        return self.expires_at > now


class Cache:
    """每个客户端一个缓存实例（模拟主机/本地解析器缓存）。"""

    def __init__(self) -> None:
        self._entries: dict[CacheKey, CacheEntry] = {}

    def get(self, key: CacheKey, now: float) -> Optional[CacheEntry]:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if not entry.is_fresh(now):
            del self._entries[key]
            return None
        return entry

    def put_positive(
        self,
        key: CacheKey,
        rrs: tuple[RR, ...] | list[RR],
        ttl: int,
        now: float,
        *,
        fetched_at: Optional[float] = None,
        fleet: str = "",
        node_id: str = "",
    ) -> CacheEntry:
        fetched = now if fetched_at is None else fetched_at
        entry = CacheEntry(
            key=key,
            positive=True,
            rrs=tuple(rrs),
            ttl=ttl,
            fetched_at=fetched,
            expires_at=fetched + ttl,
            fleet=fleet,
            node_id=node_id,
        )
        self._entries[key] = entry
        return entry

    def put_negative(self, key: CacheKey, neg_ttl: int, now: float,
                     *, node_id: str = "") -> CacheEntry:
        entry = CacheEntry(
            key=key,
            positive=False,
            ttl=neg_ttl,
            fetched_at=now,
            expires_at=now + neg_ttl,
            neg_ttl=neg_ttl,
            node_id=node_id,
        )
        self._entries[key] = entry
        return entry

    def alive_negative_count(self, now: float) -> int:
        """当前时刻仍有效的否定缓存条目数（跨所有 key）。"""
        return sum(1 for e in self._entries.values()
                   if not e.positive and e.is_fresh(now))

    def __len__(self) -> int:
        return len(self._entries)
