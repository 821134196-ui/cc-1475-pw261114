"""实验常量与策略定义。

所有时间单位均为**虚拟秒**。时间轴设计（见 README 的时间线图）：

```
t=0                         t=720(切换)        t=900   t=1140  t=1320      t=2400
|-- TTL 预热窗口(仅 ttl 策略) --|-- 缺子区内容 --|-- 部分发布1 --|-- 部分2 --|-- 全量 --|
```

- 对 ``ttl_prelower=True`` 的策略，发布器在 t=0 就把父区 NS/胶水 TTL 与
  子区 A/SOA 否定 TTL 调低；预热长度 720s 大于旧 NS TTL 600s，保证切换时
  所有持有旧高 TTL 记录的缓存都已自然过期（标准 TTL 预热流程）。
- 发布进度相对切换时刻偏移，刻意制造“父区已换委派、子区内容未齐”的
  父区/子区不同步，以及逐节点、逐端点的部分发布。
"""

from __future__ import annotations

from dataclasses import dataclass

# ---------------------------------------------------------------- 域与拓扑
DOMAIN = "lab.test"          # 唯一被处理的自定义测试域（RFC 2606 保留 .test）
PARENT_ZONE = "test"         # 父区，持有 lab.test 的委派与胶水

# 旧委派 / 旧服务端点
OLD_NS_A = "ns-old-a.lab.test"
OLD_NS_B = "ns-old-b.lab.test"
OLD_NS_IPS = {"ns-old-a.lab.test": "10.66.0.11",
              "ns-old-b.lab.test": "10.66.0.12"}
OLD_BACKENDS = [("old-web-1", "10.77.0.101"), ("old-web-2", "10.77.0.102")]

# 新委派 / 新服务端点
NEW_NS_A = "ns-new-a.lab.test"
NEW_NS_B = "ns-new-b.lab.test"
NEW_NS_IPS = {"ns-new-a.lab.test": "10.66.0.21",
              "ns-new-b.lab.test": "10.66.0.22"}
NEW_BACKENDS = [("new-web-1", "10.77.1.101"),
                ("new-web-2", "10.77.1.102"),
                ("new-web-3", "10.77.1.103")]

WWW = f"www.{DOMAIN}"

# ---------------------------------------------------------------- 虚拟时钟
DT = 5                       # 逐步推进的步长（虚拟秒/ tick）
T_END = 2400                 # 实验总时长（虚拟秒）

T_TTL_LOWER = 0              # TTL 提前调低的发布时刻
T_CUTOVER = 720              # 父区委派更换时刻

# 旧 TTL（切换前线上的正常值）
OLD_NS_TTL = 600             # 父区 NS 委派 / 胶水 TTL（10 分钟）
OLD_A_TTL = 300              # 子区 www A 记录 TTL（5 分钟）
OLD_NEG_TTL = 120            # SOA minimum => NXDOMAIN 否定缓存 TTL（2 分钟）

# 提前调低后的 TTL
LOW_NS_TTL = 30
LOW_A_TTL = 30
LOW_NEG_TTL = 30

# 子区发布阶段（绝对虚拟时刻）
P_PARTIAL1_AT = T_CUTOVER + 180   # 900：仅新 NS-A 有 www，且只有端点 P1
P_PARTIAL2_AT = T_CUTOVER + 420   # 1140：两台新 NS 都有记录，但只有 P1/P2
P_FULL_AT = T_CUTOVER + 600       # 1320：两台新 NS 完整 RRset，P1/P2/P3 全健康
P3_HEALTH_DELAY = 30              # P3 虽随全量 RRset 发布，健康门禁晚 30s 转绿

# 探测与下线推断
PROBE_EVERY = 20             # 发布器探测间隔
QUIET_WINDOW = 120           # 旧节点客户端流量静默确认窗口
PLANNER_MARGIN = 30          # TTL 边界之外的安全余量

# 客户端 workload：查询间隔显著小于正常 TTL，使缓存条目在有效期内被反复
# 命中（这样切换后残留的旧缓存才会真实指向死端点）；间隔又大于低 TTL 档，
# 以体现“降 TTL 后缓存周转加快、否定缓存存活变短”。
N_CLIENTS = 24
QUERY_INTERVAL = 12          # 每个客户端平均查询间隔（虚拟秒）
QUERY_JITTER = 4             # 间隔抖动 ±（实际范围约 8–16s）
DEFAULT_SEEDS = 16
TRACE_SEED = 7               # 报告附带逐 tick 轨迹使用的种子


# ---------------------------------------------------------------- 结果原因码
R_OK_NEW = "ok_new"
R_OK_OLD = "ok_old"

R_NEG_CACHED = "negative_cache_hit"   # 命中客户端否定缓存
R_NXDOMAIN = "nxdomain"               # 新子区尚无内容，权威返回 NXDOMAIN
R_NS_DEAD = "stale_ns_dead"           # 旧委派缓存指向已下线旧 NS
R_OLD_EP_DEAD = "stale_endpoint_dead"  # 旧 A 缓存指向已下线旧端点
R_PARTIAL_EP = "partial_endpoint"     # 部分发布：返回的新端点尚不可连

FAILURE_REASONS = (R_NS_DEAD, R_OLD_EP_DEAD, R_NXDOMAIN,
                   R_NEG_CACHED, R_PARTIAL_EP)

REASON_CN = {
    R_NS_DEAD: "旧委派指向已下线NS",
    R_OLD_EP_DEAD: "旧A缓存指向已下线端点",
    R_NXDOMAIN: "新子区缺内容(NXDOMAIN)",
    R_NEG_CACHED: "否定缓存未过期",
    R_PARTIAL_EP: "部分发布端点不可连",
}

# 失败原因在堆叠图中的固定配色（按堆叠顺序：底→顶）
CAUSE_COLORS = {
    R_PARTIAL_EP: "#52514e",
    R_NEG_CACHED: "#6250d6",
    R_NXDOMAIN: "#eda100",
    R_OLD_EP_DEAD: "#ec835a",
    R_NS_DEAD: "#d03b3b",
}
CAUSE_ORDER = [R_PARTIAL_EP, R_NEG_CACHED, R_NXDOMAIN, R_OLD_EP_DEAD, R_NS_DEAD]


@dataclass(frozen=True)
class Strategy:
    """一种迁移策略（2×2 因子：是否提前降 TTL × 旧服务如何下线）。"""

    key: str
    name_cn: str
    ttl_prelower: bool
    drain: str           # "immediate" = 切换即下线旧节点；"planner" = 探测+TTL 推断后下线
    color_var: str       # 报告 SVG 中使用的 CSS 变量槽位 --s1..--s4
    dash: str            # 线型次级编码（CVD/打印友好）
    summary: str

    @property
    def color_hex_light(self) -> str:
        return {
            "--s1": "#2a78d6", "--s2": "#eb6834",
            "--s3": "#1baf7a", "--s4": "#eda100",
        }[self.color_var]


STRATEGIES: list[Strategy] = [
    Strategy(
        key="abrupt",
        name_cn="骤然切换（基线）",
        ttl_prelower=False,
        drain="immediate",
        color_var="--s1",
        dash="",
        summary="不提前降 TTL；t=720 更换父区委派后立即关闭全部旧节点。"
                "旧缓存仍按 600s NS / 300s A TTL 指向死端点，缺口期 NXDOMAIN "
                "还会写入 120s 否定缓存——用于复现全部典型故障。",
    ),
    Strategy(
        key="ttl_first",
        name_cn="提前降低 TTL",
        ttl_prelower=True,
        drain="immediate",
        color_var="--s2",
        dash="7 4",
        summary="t=0 起把 NS/A/否定 TTL 全部降到 30s 并等待超过旧 TTL 的预热期，"
                "t=720 切换委派后立即下线旧节点。缓存周转快，旧路径残留窗口 ≤30s；"
                "但切换后快速转向新子区的客户端会更早撞上缺内容/部分发布。",
    ),
    Strategy(
        key="dual_serve",
        name_cn="保留旧服务双跑",
        ttl_prelower=False,
        drain="planner",
        color_var="--s3",
        dash="2 4",
        summary="保持常规 TTL；切换委派后旧 NS 与旧端点继续提供旧内容，"
                "发布器用主动探测 + 旧节点客户端流量计数 + 分层 TTL 边界推断"
                "安全下线时刻，确认静默后才关闭旧舰队。缓存未到期的客户端全程"
                "由旧服务兜底，但迁移到新路径的尾部被旧 TTL 拉长到 ~600s。",
    ),
    Strategy(
        key="ttl_dual",
        name_cn="降TTL + 旧服务双跑（推荐）",
        ttl_prelower=True,
        drain="planner",
        color_var="--s4",
        dash="10 3 2 3",
        summary="先提前降 TTL 加速缓存周转，同时旧舰队双跑直到发布器依据"
                "探测与 TTL 推断确认无残留流量才下线：既有短 TTL 的快收敛与"
                "短下线等待，又有旧服务覆盖切换后的残余缓存。",
    ),
]

STRATEGY_BY_KEY = {s.key: s for s in STRATEGIES}
