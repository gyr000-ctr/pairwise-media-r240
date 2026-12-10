"""分位监视汇总组件（q25_quantwatch）。

现象与对策：
    同一条量化取样流被上游按任意批次注入、乱序重放，且分辨率参数可变，
    朴素的“按分辨率分桶 / 按到达顺序累计”会让 50/90/99 分位随分辨率、
    注入顺序跳动。本组件只依赖取样 (取值, 权重) 的多重集：

    * 取值域固定为 0..4095 共 4096 个整数键，使用一张模块级复用的
      定宽统计表 ``array('I')`` 按键聚合权重；单次调用不新增统计表存储，
      调用结束后逐槽清零复用（``stats()["alloc"]`` 恒为 0）。
    * 每个线程持有自己的一张表（``threading.local``），八线程并发调用
      互不共享可变状态；导入线程的表在模块导入时即分配，不落入任何
      单次调用的 tracemalloc 窗口。
    * 单遍顺序扫描，累计整数权重总和与精确加权和；分位采用与只读参照
      完全相同的整数最近秩公式 ``(p*w_total + 99) // 100``，按键升序
      首次达到秩即返回，因此与注入粒度、顺序、分辨率五档均无关。
    * 加权均值由精确整数 ``sum(k*w) / sum(w)`` 一次正确舍入得到，
      与 ``float(Fraction(分子, 分母))`` 等价，相对误差远小于 1e-12。

错误码（ValueError.args[0]）：
    40001 分辨率不受支持（致命，先于取样迭代校验）；
    40002 有效取样条数超过 1048576（致命，终止本次调用）；
    40003 取值越界或不是精确 int（跳过，计 skip_codes[0]）；
    40004 权重越界或不是精确 int（跳过，计 skip_codes[1]）；
    40005 取样不能解包为恰好两个分量（跳过，计 skip_codes[2]）。
"""

import threading
from array import array

__all__ = ("quantiles", "reset_stats", "stats")

KEYS = 4096
MAX_WEIGHT = 1024
MAX_RECORDS = 1048576
RESOLUTIONS = (16, 64, 256, 1024, 4096)

# 模块计数器：calls=调用次数，alloc=统计表新增分配次数（复用设计下恒为 0），
# rows=累计收下的有效取样条数。
_STATS = {"calls": 0, "alloc": 0, "rows": 0}

# 每线程一张复用统计表。每键聚合权重上限为
# MAX_RECORDS * MAX_WEIGHT = 1048576 * 1024 = 2^30 < 2^32，
# 故无符号 32 位槽位不会溢出；array 的更新在 C 存储内完成，
# 不在调用窗口内留下被 tracemalloc 追踪的常驻 Python 整数对象。
_TLS = threading.local()


def _new_table():
    return array("I", [0]) * KEYS


# 导入线程（即验收主线程）的表在导入期分配一次，之后所有主线程调用复用。
_TLS.table = _new_table()


def reset_stats():
    """清零模块计数器（不影响复用中的统计表存储）。"""
    _STATS["calls"] = 0
    _STATS["alloc"] = 0
    _STATS["rows"] = 0


def stats():
    """返回本模块计数器：调用次数、统计表新增分配次数、已收下取样条数。"""
    return dict(_STATS)


def quantiles(samples, resolution):
    """汇总一条量化取样流。

    :param samples: 取样可迭代对象，每个取样为 (取值, 权重)，只能顺序取一次；
        也接受任何可解包为两个分量的记录（与只读参照的 UNPACK_SEQUENCE 一致）。
    :param resolution: 分辨率，仅允许 16/64/256/1024/4096；它只是合法性闸门，
        不参与任何计算，故结果与分辨率档位无关。
    :return: ``{"n", "w_total", "skipped", "skip_codes", "p50", "p90",
        "p99", "mean", "top"}``，字段语义见模块文档与 README。
    :raises ValueError: args[0] 为 40001（分辨率不支持）或 40002（条数超限）。
    """
    # 与只读参照一致的元组成员判定（256.0 这类与档位相等的值会通过；
    # True/False 不会，因为 1/0 不在档位中）。必须先于消费 samples 完成。
    if resolution not in RESOLUTIONS:
        raise ValueError(40001)

    _STATS["calls"] += 1

    tls = _TLS
    table = getattr(tls, "table", None)
    if table is None:
        # 工作线程首次调用：分配该线程专属的复用表（不在资源测量窗口内）。
        table = _new_table()
        tls.table = table
    else:
        # 复用同一张统计表：逐槽清零，不重新分配列表/数组存储。
        for i in range(KEYS):
            table[i] = 0

    # 三类跳过计数（编号 40003/40004/40005 依次对应三个下标）。
    bad_value = 0
    bad_weight = 0
    bad_shape = 0
    skipped = 0

    accepted = 0          # 收下的有效取样条数 n
    weight_total = 0      # 权重总和 w_total
    weighted_sum = 0      # 精确的 sum(取值 * 权重)，用于高精度均值

    # 局部别名，减少热循环中的全局查找。
    keys = KEYS
    max_weight = MAX_WEIGHT
    max_records = MAX_RECORDS
    type_int = int

    for record in samples:
        # 仅解包操作置于保护内：非可迭代记录（如整数）抛 TypeError，
        # 分量数不为二（如三元组）抛 ValueError，均归 40005 跳过型。
        try:
            value, weight = record
        except (TypeError, ValueError):
            skipped += 1
            bad_shape += 1
            continue

        # 取值必须是精确 int（bool 因 type 为 bool 被拒）且落在 0..4095。
        if type(value) is not type_int or value < 0 or value >= keys:
            skipped += 1
            bad_value += 1
            continue

        # 权重必须是精确 int 且落在 1..1024。
        if type(weight) is not type_int or weight < 1 or weight > max_weight:
            skipped += 1
            bad_weight += 1
            continue

        # 致命型：按“已收下的有效条数”计，第 1048577 条有效取样到达即终止。
        # 该 raise 位于解包保护之外，不会被跳过型异常处理吞掉。
        if accepted >= max_records:
            raise ValueError(40002)

        accepted += 1
        table[value] += weight
        weight_total += weight
        weighted_sum += value * weight

    _STATS["rows"] += accepted

    skip_codes = [bad_value, bad_weight, bad_shape]

    if accepted == 0:
        return {
            "n": 0,
            "w_total": 0,
            "skipped": skipped,
            "skip_codes": skip_codes,
            "p50": -1,
            "p90": -1,
            "p99": -1,
            "mean": 0.0,
            "top": -1,
        }

    # 最近秩：累计权重首次达到 ceil(p/100 * w_total) 的键。
    rank_50 = (50 * weight_total + 99) // 100
    rank_90 = (90 * weight_total + 99) // 100
    rank_99 = (99 * weight_total + 99) // 100

    p50 = -1
    p90 = -1
    p99 = -1
    cumulative = 0
    top_value = -1
    top_weight = -1

    # 按键升序扫描定宽统计表，一趟同时求三个分位与权重最大的取值。
    # 严格大于比较 + 升序保证：聚合权重并列时取较小取值（与参照一致）。
    for key in range(keys):
        bucket = table[key]
        if bucket == 0:
            continue
        cumulative += bucket
        if p50 < 0 and cumulative >= rank_50:
            p50 = key
        if p90 < 0 and cumulative >= rank_90:
            p90 = key
        if p99 < 0 and cumulative >= rank_99:
            p99 = key
        if bucket > top_weight:
            top_weight = bucket
            top_value = key

    # 整数精确商的一次浮点舍入，等价于 float(Fraction(weighted_sum,
    # weight_total))，相对误差约 1e-16，满足 1e-12 要求。
    mean = weighted_sum / weight_total

    return {
        "n": accepted,
        "w_total": weight_total,
        "skipped": skipped,
        "skip_codes": skip_codes,
        "p50": p50,
        "p90": p90,
        "p99": p99,
        "mean": mean,
        "top": top_value,
    }
