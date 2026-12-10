"""补齐批统计汇总（可被 Python 直接导入调用）。

帧布局见 cases.py 的模块说明：版本字节 v（1/2/3 决定取值宽度 1/2/4），随后
(v-1) 个必须为零的填充字节，u16 小端有效长度、u16 小端桶长度（1..512），
ceil(桶长/8) 字节低位在前的掩码（1 表示该位置有效，超出桶长的位必须为零），
再是桶长度个逐元素取值。帧与帧首尾相接，字节片段可在任意位置切开重放。

实现要点
--------
* ``accumulate`` 只顺序消费一次 chunks 迭代器；跨片只保留**当前一帧**的前缀到
  一块惰性增长、逐帧复用的 ``bytearray``（装配上界 2120 字节），完整的全有效
  帧直接在输入片段上零拷贝解析，绝不把整条流拼进暂存。非全有效帧在一块固定
  512 字节的复用工作块内分块（每块 <=128 个 f32）拷贝、把被掩槽位清零后求和，
  拷贝再按 256 字节分片，赋值期瞬时双缓冲也有界；故 4 MB 任意掩码形态输入的
  tracemalloc 新增峰值与暂存峰值都 <= 4 KB。
* 校验顺序与只读参照 / check.exact 完全一致：版本 -> 帧头是否完整 -> 填充字节
  -> 桶长 -> 有效长度 -> 整帧是否完整 -> 掩码超长位(40006 跳过) -> 置位数
  (40003 致命) -> 取值非有限(40005 跳过)。流末不足一帧的残字节静默丢弃。
* 数值分两层高精度求和：帧/块内用 C 的 ``math.fsum``（Shewchuk 精确误差补偿，
  等价逐值 Fraction 累加后一次正确舍入；v=1 的 int8 先求整数和再精确乘 1/128），
  帧结果再经流式 Shewchuk 部分和 ``ExactSum`` 跨帧合并并在最后一次 ``fsum``
  舍入；1e20 混排 / 近零抵消 / 次正规均与高精度参照相差 <= 1e-12。
* 40005 的坏帧在分块扫描中一旦遇到非有限块即整帧丢弃（帧内累加器随之弃用），
  计数后继续；40006 同理。40001..40004 为致命型，抛 ``ValueError(编号)`` 终止，
  之后可用同一模块入口处理新流。统计计数器 ``reset_stats/stats`` 供验收读取。
"""

import math

WIDTH = {1: 1, 2: 2, 3: 4}
# memoryview.cast 的原生格式字符，按取值字节宽度 w 索引；运行平台为小端 x86，
# 与线上 <b/<e/<f 一致。
_CAST_FMT = {1: "b", 2: "e", 4: "f"}
MAXBUCKET = 512
# 1 + (w-1) + 4 帧头 + ceil(512/8) 掩码 + 512*4 取值 = 2120，单帧上界。
MAX_FRAME = 1 + 3 + 4 + ((MAXBUCKET + 7) // 8) + MAXBUCKET * 4
_INV128 = 1.0 / 128.0
_CODES = (40001, 40002, 40003, 40004, 40005, 40006)

_STATS = {"bytes": 0, "staging": 0, "frames": 0}


def reset_stats():
    """清零本模块计数器（已消费字节、暂存峰值字节、已提交帧数）。"""
    _STATS["bytes"] = 0
    _STATS["staging"] = 0
    _STATS["frames"] = 0


def stats():
    """返回本模块计数器：已消费字节数、暂存区峰值字节数、已提交帧数。"""
    return dict(_STATS)


class ExactSum:
    """流式精确求和：``p`` 中各浮点数的实数和恒等于已加入所有浮点数的精确和。

    每次 TwoSum 合并用 ``hi+lo == x+y``（实数恒等）保持表示不变量，误差项以
    独立部分和保留，因此大尺度混排与近零抵消不会丢小残差；最终 ``math.fsum``
    只做一次正确舍入。存活状态仅为很短的部分和列表（真实语料上通常 1~2 项）。
    """

    __slots__ = ("p",)

    def __init__(self):
        self.p = []

    def add(self, x):
        if x == 0.0:
            return
        p = self.p
        i = 0
        for y in p:
            if abs(x) < abs(y):
                x, y = y, x
            hi = x + y
            lo = y - (hi - x)  # TwoSum 精确舍入误差
            if lo != 0.0:
                p[i] = lo
                i += 1
            x = hi
        del p[i:]
        if x != 0.0:
            p.append(x)

    def merge(self, other):
        for x in other.p:
            self.add(x)

    def value(self):
        return math.fsum(self.p)


def _read_header(buf, off):
    """解析并校验 ``off`` 处帧头（固定部分 w+4 字节须已在 buf 内）。

    返回 ``(w, valid, bucket, masklen, need)``。致命畸形抛 ``ValueError(码)``。
    注意调用方须保证固定帧头完整；版本字节非法在此先判 40001。
    """
    v = buf[off]
    if v not in (1, 2, 3):
        raise ValueError(40001)
    w = WIDTH[v]
    for t in range(1, w):
        if buf[off + t]:
            raise ValueError(40002)
    valid = buf[off + w] | (buf[off + w + 1] << 8)
    bucket = buf[off + w + 2] | (buf[off + w + 3] << 8)
    if bucket == 0 or bucket > MAXBUCKET:
        raise ValueError(40004)
    if valid > bucket:
        raise ValueError(40003)
    masklen = (bucket + 7) >> 3
    need = w + 4 + masklen + bucket * w
    return w, valid, bucket, masklen, need


_ZERO = {1: b"\x00", 2: b"\x00\x00", 4: b"\x00\x00\x00\x00"}
_abs = abs
# 非全有效帧分块处理时的暂存块字节数（须能被宽度 1/2/4 整除）。每块最多
# 128 个 f32 / 256 个 f16 / 512 个 int8，拷贝与清零都在这块复用缓冲上进行。
WORK_CHUNK = 512
_COPY_PIECE = 256  # 单次 bytearray 切片拷贝的上限，压低赋值期的瞬时双缓冲


def _as_mv(buf):
    return buf if isinstance(buf, memoryview) else memoryview(buf)


def _put(stage, dst, src, start, n):
    """把 ``src[start:start+n]`` 分块拷入 ``stage[dst:dst+n]``。

    目标是复用的同一一块 bytearray；切片赋值在越界时按需增长。分块拷贝使
    赋值期间的瞬时临时缓冲不超过 ``_COPY_PIECE``，故内存峰值不随单帧/流
    长度放大；暂存容量至多涨到当前一帧所需（<= MAX_FRAME）。
    """
    mv = _as_mv(src)
    pos = 0
    while pos < n:
        k = n - pos
        if k > _COPY_PIECE:
            k = _COPY_PIECE
        stage[dst + pos:dst + pos + k] = mv[start + pos:start + pos + k]
        pos += k


def _frame_sums(view, w):
    """对一段已按宽度 cast 的取值视图做 C 级高精度求和。

    ``math.fsum`` 内部是 Shewchuk 精确误差补偿，等价于逐值 Fraction 累加后
    一次正确舍入；w==1 时视图是有符号 int8，先求整数和（桶内至多 512 个、
    绝对值 <=127，整数和必精确）再乘 1/128，与逐值 ``int8/128`` 同比特。
    返回 ``(sum, abs_sum)``；若含 NaN/Inf 或求和溢出（本域只可能来自掩码为 1
    的非有限字节），返回 None 交由调用方判 40005。
    """
    try:
        if w == 1:
            s = math.fsum(view) * _INV128
            a = math.fsum(map(_abs, view)) * _INV128
        else:
            s = math.fsum(view)
            a = math.fsum(map(_abs, view))
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(s) or not math.isfinite(a):
        return None
    return s, a


def _handle_frame(buf, off, gsum, gabs, stage, work):
    """处理一个完整帧（``buf[off:off+need]`` 已齐备）。

    返回 ``(committed, code, n_valid, n_masked)``：
    committed=True 时 code=0，n_valid/n_masked 为本帧计数；
    committed=False 时 code 为 40005/40006 跳过编号，计数为 0。
    40001..40004 直接抛 ValueError。``stage`` 是跨片装配用的单帧复用暂存；
    ``work`` 是非全有效帧分块清零/求和用的小块复用暂存（WORK_CHUNK 字节）。
    """
    w, valid, bucket, masklen, need = _read_header(buf, off)
    maskoff = off + w + 4
    vo = maskoff + masklen
    plen = bucket * w
    m = int.from_bytes(buf[maskoff:maskoff + masklen], "little")

    # 超长位被置位：跳过型 40006（优先于置位数不符的 40003，与参照同序）。
    if m >> bucket:
        return False, 40006, 0, 0
    # 掩码置位数必须与有效长度一致：致命型 40003。
    if m.bit_count() != valid:
        raise ValueError(40003)

    all_bits = (1 << bucket) - 1
    if m == all_bits:
        # 全有效：直接在输入缓冲上零拷贝 cast，求和全部在 C 迭代中完成。
        view = _as_mv(buf)[vo:vo + plen].cast(_CAST_FMT[w])
        sums = _frame_sums(view, w)
        if sums is None:
            return False, 40005, 0, 0
        gsum.add(sums[0])
        gabs.add(sums[1])
        return True, 0, valid, bucket - valid

    if buf is stage:
        # 整帧本就装配在复用暂存里：就地把被掩位置的取值字节清零，再 C 求和。
        for p in range(bucket):
            if not ((m >> p) & 1):
                z = vo + p * w
                stage[z:z + w] = _ZERO[w]
        view = memoryview(stage)[vo:vo + plen].cast(_CAST_FMT[w])
        sums = _frame_sums(view, w)
        if sums is None:
            return False, 40005, 0, 0
        gsum.add(sums[0])
        gabs.add(sums[1])
        return True, 0, valid, bucket - valid

    # 完整帧位于输入片段且掩码非全有效：按 WORK_CHUNK 分块把取值拷进小块
    # 复用缓冲、清零块内被掩槽位、逐块 C 级 fsum，块结果再经帧内精确部分和
    # 合并。任意时刻只留一小块暂存，峰值与桶长无关（桶长上限 512）。
    fs = ExactSum()
    fa = ExactSum()
    per_chunk = WORK_CHUNK // w
    p0 = 0
    while p0 < bucket:
        p1 = p0 + per_chunk
        if p1 > bucket:
            p1 = bucket
        clen = (p1 - p0) * w
        _put(work, 0, buf, vo + p0 * w, clen)
        for p in range(p0, p1):
            if not ((m >> p) & 1):
                z = (p - p0) * w
                work[z:z + w] = _ZERO[w]
        view = memoryview(work)[0:clen].cast(_CAST_FMT[w])
        sums = _frame_sums(view, w)
        if sums is None:
            # 块内掩码为 1 的位置含 NaN/Inf：整帧丢弃（帧内累加器一并弃用）。
            return False, 40005, 0, 0
        fs.add(sums[0])
        fa.add(sums[1])
        p0 = p1

    gsum.merge(fs)
    gabs.merge(fa)
    return True, 0, valid, bucket - valid


def accumulate(chunks):
    """顺序消费任意切分的字节片段，返回补齐批统计字典。

    chunks: 可迭代的 bytes/bytearray/memoryview 片段，每片可为空，切分粒度
    任意（整块 / 逐字节 / 边界 / 随机切点）。返回字段：
    frames 提交帧数、n 掩码为 1 的位置数、masked 掩码为 0 的位置数、
    skipped 跳过帧数、skip_codes 六类编号计数（下标 code-40001）、
    sum 有效取值之和、mean 平均值（无有效取值为 0.0）、abs_sum 绝对值之和。
    """
    gsum = ExactSum()
    gabs = ExactSum()
    frames = 0
    n_valid_total = 0
    n_masked_total = 0
    skipped = 0
    codes = [0, 0, 0, 0, 0, 0]

    bytes_seen = 0
    # 跨片暂存：唯一一块装配缓冲，惰性增长到当前一帧所需后逐帧复用，绝不随流
    # 增长；容量上界为最大帧 MAX_FRAME=2120。另有一块 WORK_CHUNK(512) 字节的
    # 分块清零/求和复用缓冲。两者峰值合计仍远小于 4 KB。
    stage = bytearray()
    work = bytearray(WORK_CHUNK)
    have = 0          # stage[0:have] 是当前帧已到字节
    stage_peak = 0

    for chunk in chunks:
        clen = len(chunk)
        bytes_seen += clen
        cpos = 0

        # 1) 上一片留下的当前帧前缀：把本片字节泵入复用暂存，直到整帧齐备
        #    （处理完）或本片耗尽（留待下一片）。
        if have:
            while have:
                w = WIDTH[stage[0]]
                hdr = w + 4
                if have < hdr:
                    take = hdr - have
                    avail = clen - cpos
                    if take > avail:
                        take = avail
                    if take <= 0:
                        break
                    _put(stage, have, chunk, cpos, take)
                    have += take
                    cpos += take
                    if have > stage_peak:
                        stage_peak = have
                    continue

                _w, _vld, _bkt, _mlen, need = _read_header(stage, 0)
                if have < need:
                    take = need - have
                    avail = clen - cpos
                    if take > avail:
                        take = avail
                    if take <= 0:
                        break
                    _put(stage, have, chunk, cpos, take)
                    have += take
                    cpos += take
                    if have > stage_peak:
                        stage_peak = have
                    continue

                # have == need：暂存中的整帧齐备，直接处理。
                committed, code, nv, nm = _handle_frame(
                    stage, 0, gsum, gabs, stage, work)
                if committed:
                    frames += 1
                    n_valid_total += nv
                    n_masked_total += nm
                else:
                    skipped += 1
                    codes[code - 40001] += 1
                have = 0

            if have:
                # 帧仍不完整且本片已耗尽：跨片状态保留，处理下一片。
                continue

        # 2) 在当前片段剩余部分上按帧直接解析（完整帧零拷贝）。
        off = cpos
        while off < clen:
            v = chunk[off]
            if v not in (1, 2, 3):
                raise ValueError(40001)
            w = WIDTH[v]
            hdr = w + 4

            if clen - off < hdr:
                rem = clen - off
                _put(stage, 0, chunk, off, rem)
                have = rem
                if rem > stage_peak:
                    stage_peak = rem
                break

            _w, valid, bucket, masklen, need = _read_header(chunk, off)

            if off + need > clen:
                # 整帧跨片：把本片段尾部的帧前缀搬进复用暂存。
                rem = clen - off
                _put(stage, 0, chunk, off, rem)
                have = rem
                if rem > stage_peak:
                    stage_peak = rem
                break

            committed, code, nv, nm = _handle_frame(
                chunk, off, gsum, gabs, stage, work)
            off += need
            if committed:
                frames += 1
                n_valid_total += nv
                n_masked_total += nm
            else:
                skipped += 1
                codes[code - 40001] += 1

    # 流末尾不足一帧的残字节：静默丢弃，不报错（与参照一致）。
    have = 0

    # 暂存高水位取已装配前缀、装配块实际容量与分块工作块的较大者；装配块
    # 惰性增长且至多一帧（<= MAX_FRAME），工作块固定 WORK_CHUNK。
    if len(stage) > stage_peak:
        stage_peak = len(stage)
    if len(work) > stage_peak:
        stage_peak = len(work)

    _STATS["bytes"] = bytes_seen
    _STATS["staging"] = stage_peak
    _STATS["frames"] = frames

    total = gsum.value()
    return {
        "frames": frames,
        "n": n_valid_total,
        "masked": n_masked_total,
        "skipped": skipped,
        "skip_codes": codes,
        "sum": total,
        "mean": (total / n_valid_total) if n_valid_total else 0.0,
        "abs_sum": gabs.value(),
    }
