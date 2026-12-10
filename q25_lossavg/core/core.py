"""混合精度损失帧累加组件（q25_lossavg）。

帧布局（与 cases.py / check.py 的只读参照完全一致）：

    版本字节 v ∈ {1,2,3}，取值宽度 w = {1:1, 2:2, 3:4}；
    随后 w-1 个必须为零的填充字节；
    再后是 u16 小端元素个数 cnt（1..512）；
    最后是 cnt * w 字节逐元素取值，帧首尾相接。

语义要点：
* 40001 版本不支持 / 40002 填充非零 / 40003 个数为零 / 40004 个数超 512
  为致命型：立即抛 ValueError(code)，整条流终止。
* 40005 帧内含 NaN/无穷、40006 单帧绝对值之和 > 1e30 为跳过型：
  整帧丢弃、计数后继续。
* 流末尾不足一帧的残字节静默丢弃。
* 任意切分下结果一致；跨片暂存只保留当前一帧的前缀，且复用同一块缓冲；
  每个帧都按其版本头独立解码，三种宽度之间不存在任何延续的解码状态。

数值路线：所有解码值都是二进制有理数（int8 为 k/128；half/float 为
2 的幂次整数比）。精确内核把每个值统一缩放 2^149 成整数 K，用 Python
任意精度整数完成逐帧与全局的精确求和/绝对值和，最后只做一次舍入，
与只读参照的 Fraction 累加结果逐位一致。大批量列表输入走快速内核：
按小批用 struct 在 C 层解码、math.fsum 做精确部分和，内存峰值同样有界。
"""

import math
import struct

__all__ = ("accumulate", "reset_stats", "stats")

_WIDTH = {1: 1, 2: 2, 3: 4}
_WIDTH_INDEX = {1: 0, 2: 1, 4: 2}
_MAX_CNT = 512
_SCALE_BITS = 149                      # 足以覆盖 float32 次正规的最小分母 2^-149
_SCALE = 1 << _SCALE_BITS
_LIMIT_K = 10 ** 30 * _SCALE           # 单帧 |x| 和 > 1e30 的整数判定界
_FAST_MIN_BYTES = 1024                 # 大于该字节数的可重放列表走 C-fsum 快速内核；
                                        # 短流与一次性迭代器一律走逐位精确整数内核
_EXACT_BATCH = 16                      # 精确内核小批解码，压低峰值存活对象
_FAST_BATCH = 32                       # 快速内核批次（C 解码 / fsum）

_STATS = {"bytes": 0, "staging": 0, "frames": 0}


def reset_stats():
    """清零本模块的资源/消费计数器。"""
    _STATS["bytes"] = 0
    _STATS["staging"] = 0
    _STATS["frames"] = 0


def stats():
    """返回 {bytes: 已消费字节, staging: 暂存峰值字节, frames: 已提交帧数}。"""
    return dict(_STATS)


def _counted(chunks, info):
    """透传片段并统计总字节数（仅在迭代结束后写入 info['bytes']）。"""
    total = 0
    for chunk in chunks:
        total += len(chunk)
        yield chunk
    info["bytes"] = total


def _iter_frames(chunks, info):
    """把任意切分的字节流切成 (ver, w, cnt, src, off) 帧。

    src/off 给出帧首在某个连续缓冲区 src 中的位置：
      * 整帧位于当前片段时 src 就是该片段、off 为帧首下标（零拷贝）；
      * 帧跨越片段边界时，帧被组装进复用的 _pend 字节数组，src=_pend、off=0。
    致命畸形在此直接抛 ValueError(错误码)。末尾残帧保留在 _pend 中后丢弃。
    """
    pend = bytearray()
    peak = 0
    chunk_iter = _counted(chunks, info)
    for chunk in chunk_iter:
        pos = 0
        L = len(chunk)

        # ---- 上一片遗留了当前帧前缀：先把跨边界的这一帧组装进 pend ----
        if pend:
            v = pend[0]                # 遗留前缀必始于已校验的版本字节
            w = _WIDTH[v]
            hlen = w + 2

            if len(pend) < hlen:       # 帧头尚不齐（版本+填充+计数）
                take = min(L - pos, hlen - len(pend))
                if take:
                    pend.extend(chunk[pos:pos + take])
                    pos += take
                if len(pend) < hlen:
                    if len(pend) > peak:
                        peak = len(pend)
                    continue

            # 帧头完整：填充与计数校验（顺序与只读参照一致）
            for t in range(1, w):
                if pend[t]:
                    raise ValueError(40002)
            cnt = pend[w] | (pend[w + 1] << 8)
            if cnt == 0:
                raise ValueError(40003)
            if cnt > _MAX_CNT:
                raise ValueError(40004)

            flen = w + 2 + cnt * w
            if len(pend) < flen:       # 帧体尚未齐
                take = min(L - pos, flen - len(pend))
                if take:
                    pend.extend(chunk[pos:pos + take])
                    pos += take
                if len(pend) < flen:
                    if len(pend) > peak:
                        peak = len(pend)
                    continue

            # pend 中恰好是完整的一帧（拷贝量始终按缺口封顶，不会多拷）
            if len(pend) > peak:
                peak = len(pend)
            yield v, w, cnt, pend, 0
            pend.clear()
            # 复用同一缓冲；chunk[pos:] 中剩余的完整帧走下面的直解路径

        # ---- 当前片段剩余部分：尽量直接在片段上解帧（零拷贝快路径） ----
        while pos < L:
            v = chunk[pos]
            if v not in (1, 2, 3):
                raise ValueError(40001)
            w = _WIDTH[v]
            he = pos + w + 2

            if he > L:                 # 帧头不全：残前缀留待下一片
                pend.clear()
                pend.extend(chunk[pos:])
                if len(pend) > peak:
                    peak = len(pend)
                pos = L
                break

            for t in range(1, w):
                if chunk[pos + t]:
                    raise ValueError(40002)

            cnt = chunk[pos + w] | (chunk[pos + w + 1] << 8)
            if cnt == 0:
                raise ValueError(40003)
            if cnt > _MAX_CNT:
                raise ValueError(40004)

            vo = pos + w + 2
            end = vo + cnt * w
            if end > L:                # 帧体不全：整段残帧前缀入暂存
                pend.clear()
                pend.extend(chunk[pos:])
                if len(pend) > peak:
                    peak = len(pend)
                pos = L
                break

            yield v, w, cnt, chunk, pos
            pos = end

    info["peak"] = peak


def _new_acc():
    return {"frames": 0, "n": 0, "by_width": [0, 0, 0],
            "skipped": 0, "codes": [0, 0, 0, 0, 0, 0],
            "sum": 0.0, "abs_sum": 0.0}


def _finalize(acc, total_k=None, abs_k=None):
    if total_k is not None:
        # 整数有理值 K/2^149 的一次正确舍入（与 float(Fraction(...)) 同结果）
        s = total_k / _SCALE
        a = abs_k / _SCALE
    else:
        s = acc["sum"]
        a = acc["abs_sum"]
    n = acc["n"]
    return {"frames": acc["frames"], "n": n, "by_width": acc["by_width"],
            "skipped": acc["skipped"], "skip_codes": acc["codes"],
            "sum": s, "mean": (s / n) if n else 0.0, "abs_sum": a}


def _accumulate_exact(chunks, info):
    """精确整数内核：每个取值换算为 K/2^149，全局整数求和后一次舍入。"""
    acc = _new_acc()
    total_k = 0
    abs_k = 0
    for v, w, cnt, src, off in _iter_frames(chunks, info):
        vo = off + w + 2
        fk = 0
        fak = 0
        bad = 0
        k = 0
        if w == 1:
            while k < cnt:
                m = min(_EXACT_BATCH, cnt - k)
                t = struct.unpack_from("<%db" % m, src, vo + k)
                for sb in t:
                    kx = sb << 142          # (sb/128) * 2^149 = sb * 2^142
                    fk += kx
                    fak += -kx if kx < 0 else kx
                k += m
        elif w == 2:
            while k < cnt:
                m = min(_EXACT_BATCH, cnt - k)
                t = struct.unpack_from("<%dH" % m, src, vo + 2 * k)
                for h in t:
                    e = (h >> 10) & 0x1F
                    if e == 31:              # Inf 或 NaN
                        bad = 40005
                        break
                    frac = h & 0x3FF
                    if e == 0:               # half 次正规：frac * 2^-24
                        kx = frac << 125
                    else:                    # 正规：(1024+frac) * 2^(e-25)
                        kx = (frac | 0x400) << (124 + e)
                    if h & 0x8000:
                        kx = -kx
                    fk += kx
                    fak += -kx if kx < 0 else kx
                if bad:
                    break
                k += m
        else:  # w == 4，float32
            while k < cnt:
                m = min(_EXACT_BATCH, cnt - k)
                t = struct.unpack_from("<%dI" % m, src, vo + 4 * k)
                for u in t:
                    e = (u >> 23) & 0xFF
                    if e == 255:             # Inf 或 NaN
                        bad = 40005
                        break
                    frac = u & 0x7FFFFF
                    if e == 0:               # f32 次正规：frac * 2^-149
                        kx = frac
                    else:                    # 正规：(2^23+frac) * 2^(e-150)
                        kx = (frac | 0x800000) << (e - 1)
                    if u & 0x80000000:
                        kx = -kx
                    fk += kx
                    fak += -kx if kx < 0 else kx
                if bad:
                    break
                k += m

        if bad:
            acc["skipped"] += 1
            acc["codes"][4] += 1
            continue
        if fak > _LIMIT_K:
            acc["skipped"] += 1
            acc["codes"][5] += 1
            continue

        acc["frames"] += 1
        acc["n"] += cnt
        acc["by_width"][_WIDTH_INDEX[w]] += 1
        total_k += fk
        abs_k += fak

    return _finalize(acc, total_k, abs_k)


_FMT = {1: "b", 2: "e", 4: "f"}


def _f32_frame_abs_k(src, vo, cnt):
    """精确计算一个 float32 帧的 |x| 之和（缩放 2^149 的整数，恒非负）。

    kx 是单个取值绝对值的缩放整数（符号位不参与），直接累加即为绝对值和；
    绝不能按符号位加减，否则 ±1e30 量级的抵消帧会把和算成带符号净值，
    使 40006（单帧绝对值之和 > 1e30）误判为提交。
    """
    fak = 0
    k = 0
    while k < cnt:
        m = min(_EXACT_BATCH, cnt - k)
        t = struct.unpack_from("<%dI" % m, src, vo + 4 * k)
        for u in t:
            e = (u >> 23) & 0xFF
            frac = u & 0x7FFFFF
            # 次正规 e==0：|x|*2^149 = frac；正规：M*2^(e-150)*2^149 = M<<(e-1)
            kx = frac if e == 0 else (frac | 0x800000) << (e - 1)
            fak += kx
        k += m
    return fak


def _accumulate_fast(chunks, info):
    """快速内核：小批在 C 层解码，批和/绝对值和交给 math.fsum 的精确算法。

    帧级判定：任一批的 fsum 结果非有限（NaN/Inf 使精确和非有限）即整帧
    40005；帧绝对值和超过 1e30 即 40006，临界带内改用整数精确判定。
    通过的帧才计入全局；全局按帧顺序合并，精度裕量远超 1e-12。
    """
    acc = _new_acc()
    total = 0.0
    abs_total = 0.0
    for v, w, cnt, src, off in _iter_frames(chunks, info):
        vo = off + w + 2
        fmt = _FMT[w]
        fs = 0.0
        fa = 0.0
        bad = False
        k = 0
        while k < cnt:
            m = min(_FAST_BATCH, cnt - k)
            t = struct.unpack_from("<%d%s" % (m, fmt), src, vo + w * k)
            if w == 1:
                # 1 字节有符号定点：值 = sb/128，恒有限；整数和一次缩放
                fs += sum(t) / 128.0
                fa += sum(abs(sb) for sb in t) / 128.0
            else:
                bf = math.fsum(t)
                if not math.isfinite(bf):   # 批内含 NaN/Inf -> 整帧跳过
                    bad = True
                    break
                fs += bf
                fa += math.fsum(map(abs, t))
            k += m
            del t

        if bad:
            acc["skipped"] += 1
            acc["codes"][4] += 1
            continue
        if fa > 1e29:
            # 40006 的硬界是精确的单帧 |x| 和 > 10^30。浮点粗判在阈值附近有
            # 相对误差，且只有 float32 帧可能达到该量级（int8 帧上界约 5e2，
            # fp16 帧上界约 3.4e7），故 w==4 一律用缩放整数绝对值和终判。
            if w == 4:
                if _f32_frame_abs_k(src, vo, cnt) > _LIMIT_K:
                    acc["skipped"] += 1
                    acc["codes"][5] += 1
                    continue
            elif fa > 1e30:
                acc["skipped"] += 1
                acc["codes"][5] += 1
                continue

        acc["frames"] += 1
        acc["n"] += cnt
        acc["by_width"][_WIDTH_INDEX[w]] += 1
        total += fs
        abs_total += fa

    acc["sum"] = total
    acc["abs_sum"] = abs_total
    return _finalize(acc)


def accumulate(chunks):
    """累加损失帧流。

    chunks: 可迭代的字节片段（任意切分，每片可为空；一次性迭代器也支持）。
    返回 {"frames", "n", "by_width", "skipped", "skip_codes",
          "sum", "mean", "abs_sum"}；致命畸形抛 ValueError(错误码)。
    """
    info = {"bytes": 0, "peak": 0}

    # 可重复遍历的列表/元组：先求字节规模，大流量走 C-fsum 快速内核；
    # 其余（生成器/自定义一次性迭代器、短流）走逐位精确整数内核。
    if isinstance(chunks, (list, tuple)):
        nbytes = 0
        for c in chunks:
            nbytes += len(c)
        if nbytes > _FAST_MIN_BYTES:
            result = _accumulate_fast(chunks, info)
        else:
            result = _accumulate_exact(chunks, info)
    else:
        result = _accumulate_exact(chunks, info)

    _STATS["bytes"] += info["bytes"]
    if info["peak"] > _STATS["staging"]:
        _STATS["staging"] = info["peak"]
    _STATS["frames"] += result["frames"]
    return result
