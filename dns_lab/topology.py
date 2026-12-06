"""拓扑与权威节点：父区、新旧子区 NS、新旧服务端点。

全部是进程内对象，``query()`` 是一次“虚拟 DNS 查询”的同步建模：

- 节点 ``powered=False`` 时查询抛 :class:`NodeUnreachable`（模拟超时/拒绝，
  解析器会 failover 到下一个 NS）。
- 新子区节点的 ``www`` RRset 由发布进度逐阶段填充；``None`` 表示该区当前
  对 ``www.lab.test`` 返回 NXDOMAIN（缺少子区内容），并携带 SOA 否定 TTL。
- 端点 ``Backend.connect_ok`` 同时受电源状态与发布生效时刻约束，用于建模
  “旧缓存指向不再服务的端点”和“部分发布端点尚不可连”。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from . import config as C
from .dns_cache import RR


class NodeUnreachable(Exception):
    """权威节点不可达（关机 / 超时 / 拒绝服务）。"""

    def __init__(self, node_id: str):
        super().__init__(f"authoritative node {node_id} unreachable")
        self.node_id = node_id


@dataclass
class Answer:
    """权威查询结果。``nxdomain=True`` 时 ``rrs`` 为空。"""

    rrs: list[RR] = field(default_factory=list)
    ttl: int = 0
    nxdomain: bool = False
    neg_ttl: int = 0
    node_id: str = ""
    fleet: str = ""               # "parent" / "old" / "new"


@dataclass
class Backend:
    name: str
    ip: str
    fleet: str                    # "old" | "new"
    powered: bool = True
    healthy_from: float = 0.0     # 虚拟时刻：该端点随部分发布开始可连

    def connect_ok(self, now: float) -> bool:
        return self.powered and now >= self.healthy_from


class AuthoritativeNode:
    """一个权威 DNS 节点（父区或子区 NS）。"""

    def __init__(self, node_id: str, role: str, fleet: str, ip: str):
        self.id = node_id
        self.role = role           # "parent" | "child"
        self.fleet = fleet         # "parent" | "old" | "new"
        self.ip = ip
        self.powered = True
        # 观测计数器（发布器探测与流量推断使用；probe 与 client 分开计数）
        self.client_queries = 0
        self.probe_queries = 0
        # 子区 lab.test 的当前视图
        self.www_rrs: Optional[list[RR]] = None
        self.www_ttl = C.OLD_A_TTL
        self.neg_ttl = C.OLD_NEG_TTL
        # 父区委派状态
        self.delegation_set: str = "old"
        self.delegation_ttl = C.OLD_NS_TTL

    # ------------------------------------------------------------ 查询
    def query(self, name: str, rtype: str, now: float,
              source: str = "client") -> Answer:
        if not self.powered:
            raise NodeUnreachable(self.id)
        if source == "client":
            self.client_queries += 1
        else:
            self.probe_queries += 1

        if self.role == "parent":
            return self._query_parent(name, rtype)
        return self._query_child(name, rtype, now)

    def _query_parent(self, name: str, rtype: str) -> Answer:
        ttl = self.delegation_ttl
        if name == C.DOMAIN and rtype == "NS":
            if self.delegation_set == "old":
                names = list(C.OLD_NS_IPS)
            else:
                names = list(C.NEW_NS_IPS)
            rrs = [RR(C.DOMAIN, "NS", n, ttl) for n in names]
            glue = [RR(n, "A", ip, ttl)
                    for n, ip in (C.OLD_NS_IPS if self.delegation_set == "old"
                                  else C.NEW_NS_IPS).items()]
            return Answer(rrs=rrs, ttl=ttl, node_id=self.id,
                           fleet="parent", )  # glue 由 Topology 附加
        if rtype == "A":
            # 父区只持有当前委派集合的胶水；切换委派后旧 NS 名的胶水已从
            # 父区移除（对旧名字的查询应走新的委派 referral，本实验中不会
            # 在缓存一致性路径上触发，触发时解析器按无胶水处理并 failover）。
            current = C.OLD_NS_IPS if self.delegation_set == "old" else C.NEW_NS_IPS
            if name in current:
                return Answer(rrs=[RR(name, "A", current[name], ttl)], ttl=ttl,
                              node_id=self.id, fleet="parent")
            return Answer(nxdomain=True, neg_ttl=C.OLD_NEG_TTL, node_id=self.id)
        # 实验只处理自定义域；其它名字一律 NXDOMAIN（理论上不会被问到）
        return Answer(nxdomain=True, neg_ttl=C.OLD_NEG_TTL, node_id=self.id)

    def _query_child(self, name: str, rtype: str, now: float) -> Answer:
        if name == C.WWW and rtype == "A":
            if self.www_rrs is None:
                return Answer(nxdomain=True, neg_ttl=self.neg_ttl,
                              node_id=self.id, fleet=self.fleet)
            return Answer(rrs=list(self.www_rrs), ttl=self.www_ttl,
                          node_id=self.id, fleet=self.fleet)
        if name == C.DOMAIN and rtype == "NS":
            names = (list(C.OLD_NS_IPS) if self.fleet == "old"
                     else list(C.NEW_NS_IPS))
            return Answer(rrs=[RR(C.DOMAIN, "NS", n, self.www_ttl) for n in names],
                          ttl=self.www_ttl, node_id=self.id, fleet=self.fleet)
        return Answer(nxdomain=True, neg_ttl=self.neg_ttl,
                      node_id=self.id, fleet=self.fleet)


class Topology:
    """完整测试拓扑与发布/下线动作。"""

    def __init__(self) -> None:
        self.parent = AuthoritativeNode("parent.test", "parent", "parent",
                                        "10.0.0.1")
        self.old_ns = [
            AuthoritativeNode("ns-old-a", "child", "old", C.OLD_NS_IPS[C.OLD_NS_A]),
            AuthoritativeNode("ns-old-b", "child", "old", C.OLD_NS_IPS[C.OLD_NS_B]),
        ]
        self.new_ns = [
            AuthoritativeNode("ns-new-a", "child", "new", C.NEW_NS_IPS[C.NEW_NS_A]),
            AuthoritativeNode("ns-new-b", "child", "new", C.NEW_NS_IPS[C.NEW_NS_B]),
        ]
        self.old_backends = [Backend(n, ip, "old") for n, ip in C.OLD_BACKENDS]
        # 新端点的健康生效时刻与发布阶段绑定
        self.new_backends = [
            Backend(C.NEW_BACKENDS[0][0], C.NEW_BACKENDS[0][1], "new",
                    healthy_from=C.P_PARTIAL1_AT),
            Backend(C.NEW_BACKENDS[1][0], C.NEW_BACKENDS[1][1], "new",
                    healthy_from=C.P_PARTIAL2_AT),
            Backend(C.NEW_BACKENDS[2][0], C.NEW_BACKENDS[2][1], "new",
                    healthy_from=C.P_FULL_AT + C.P3_HEALTH_DELAY),
        ]

        self.nodes_by_ip: dict[str, AuthoritativeNode] = {
            n.ip: n for n in [self.parent, *self.old_ns, *self.new_ns]
        }
        self.endpoint_by_ip: dict[str, Backend] = {
            b.ip: b for b in [*self.old_backends, *self.new_backends]
        }
        self.all_child_ns = self.old_ns + self.new_ns
        self.old_fleet_up = True
        self.new_phase = 0          # 0 缺内容 / 1 部分发布1 / 2 部分发布2 / 3 全量
        self.decommissioned_at: Optional[float] = None

        # 初始旧子区内容（两台旧 NS 都持有完整旧 RRset，常规 TTL）
        for n in self.old_ns:
            n.www_rrs = [RR(C.WWW, "A", ip, C.OLD_A_TTL)
                         for _, ip in C.OLD_BACKENDS]

    # ------------------------------------------------------------ 变更动作
    def apply_ttl_lowering(self) -> None:
        """发布器提前调低所有相关 TTL（父区委派 + 子区 A/SOA 否定）。"""
        self.parent.delegation_ttl = C.LOW_NS_TTL
        for n in self.all_child_ns:
            n.www_ttl = C.LOW_A_TTL
            n.neg_ttl = C.LOW_NEG_TTL
        # 已存在的旧 RRset 对象里的 TTL 也同步（新查询会重新构造 Answer，
        # 这里仅保持节点视图一致）
        for n in self.old_ns:
            if n.www_rrs:
                n.www_rrs = [RR(r.name, r.rtype, r.rdata, C.LOW_A_TTL)
                             for r in n.www_rrs]

    def cutover_delegation(self) -> None:
        """父区把 lab.test 的委派从旧 NS 集合切换到新 NS 集合。"""
        self.parent.delegation_set = "new"

    def apply_publication(self, now: float) -> int:
        """按虚拟时刻推进新子区发布；返回当前阶段 0..3。"""
        p1 = C.NEW_BACKENDS[0][1]
        p2 = C.NEW_BACKENDS[1][1]
        p3 = C.NEW_BACKENDS[2][1]
        if now >= C.P_FULL_AT:
            self.new_phase = 3
            for n in self.new_ns:
                n.www_rrs = [RR(C.WWW, "A", p1, n.www_ttl),
                             RR(C.WWW, "A", p2, n.www_ttl),
                             RR(C.WWW, "A", p3, n.www_ttl)]
        elif now >= C.P_PARTIAL2_AT:
            self.new_phase = 2
            for n in self.new_ns:
                n.www_rrs = [RR(C.WWW, "A", p1, n.www_ttl),
                             RR(C.WWW, "A", p2, n.www_ttl)]
        elif now >= C.P_PARTIAL1_AT:
            self.new_phase = 1
            self.new_ns[0].www_rrs = [RR(C.WWW, "A", p1, self.new_ns[0].www_ttl)]
            self.new_ns[1].www_rrs = None
        else:
            self.new_phase = 0
            for n in self.new_ns:
                n.www_rrs = None
        return self.new_phase

    def decommission_old_fleet(self, now: float) -> None:
        """下线全部旧节点：旧 NS 关机、旧后端摘除（不再服务）。"""
        for n in self.old_ns:
            n.powered = False
        for b in self.old_backends:
            b.powered = False
        self.old_fleet_up = False
        self.decommissioned_at = now

    def glue_for(self, answer: Answer) -> list[RR]:
        """父区 NS 应答附带的胶水 A 记录（TTL 与委派 RRset 相同）。"""
        if answer.node_id != self.parent.id or not answer.rrs:
            return []
        if answer.rrs[0].rtype != "NS" or answer.rrs[0].name != C.DOMAIN:
            return []
        mapping = (C.OLD_NS_IPS if self.parent.delegation_set == "old"
                   else C.NEW_NS_IPS)
        return [RR(n.name, "A", mapping[n.rdata], answer.ttl)
                for n in answer.rrs]
