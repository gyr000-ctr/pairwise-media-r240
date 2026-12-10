
"""表达式流的流式解析（现象：按网络分片切开后语句数、括号深度与取值都对不上，
切点落进括号或数字中间时整条语句被算错）。

流由若干语句拼成，语句之间以分号分隔；一条语句是一个算术表达式，允许整数、
小数与指数字面量、一元正负号、四则运算与圆括号，空白字符可出现在任意位置。
只含空白的语句不计入语句数；流末尾没有分号的残句静默丢弃。
返回 {"stmts", "skipped", "skip_codes", "max_depth", "ops", "unary", "value_sum",
"abs_sum"}：已求值语句数、被跳过的语句数、五类跳过型编号各自计数、
嵌套深度峰值、加/减/乘/除四类二元运算各自计数、一元符号个数、
各语句取值之和、各语句取值绝对值之和。
错误码：40001 语句内括号不匹配、40002 嵌套深度超过 64（两类致命，终止整条流）、
40003 出现允许字符集之外的字节、40004 数值字面量畸形、40005 语法错误（相邻操作数、
运算符相邻或单条语句超过 4000 字节）、40006 除数为零、40007 求值出现非有限值。
命中跳过型错误时该语句丢弃、按编号计数后继续下一条。

实现要点（资源约束）：
- 语句暂存缓冲是定长 4000 字节的线程局部 bytearray，跨调用复用、零扩容；
  单条语句超过 4000 字节立即进入丢弃模式，只等下一个分号。
- 求值器是模块级 __slots__ 类的线程局部单例，迭代式两级优先级状态机 +
  可复用帧列表（嵌套上限 64），逐语句零对象分配；跳过型错误用返回码而非异常，
  避免 traceback 分配。
- 取值之和用 Neumaier 补偿求和在线累加，不保存任何语句取值，暂存与输入规模无关。
"""
import threading

_MAXSTMT = 4000
_MAXDEPTH = 64
_INF = float("inf")
_SPACE = frozenset((32, 9, 13, 10, 12, 11))  # 空格 \t \r \n \f \v
# 语法上合法的非空白、非数字、非小数点字节：括号与四则/一元符号
_GRAMMAR = frozenset((40, 41, 43, 45, 42, 47))

_STATS = {"bytes": 0, "staging": 0, "stmts": 0}

_local = threading.local()


class _Fatal(Exception):
    """仅用于 40001/40002 两类致命错误，携带编号并终止整条流。"""

    __slots__ = ("code",)

    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code


class _Evaluator(object):
    """单条语句的迭代式求值器；线程局部单例，暂存跨语句复用、不重新分配。

    每个圆括号开一个帧（fr[0]=expr 累加值，fr[1]=当前 term 累加值）。
    run() 返回 None 表示空白语句；非空语句返回
    (取值, 嵌套峰值, 加, 减, 乘, 除, 一元负号数)；跳过型错误返回负编号 -code。
    致命型（40001/40002）抛 _Fatal。
    """

    __slots__ = ("view", "n", "pos", "depth", "maxd",
                 "c1", "c2", "c3", "c4", "cu", "frames", "nfr")

    def __init__(self):
        self.view = None
        self.n = 0
        self.pos = 0
        self.depth = 0
        self.maxd = 0
        self.c1 = self.c2 = self.c3 = self.c4 = self.cu = 0
        # 每帧 [expr 累加值, term 累加值]；第 0 帧为顶层，嵌套上限 _MAXDEPTH
        self.frames = [[0.0, 0.0] for _ in range(_MAXDEPTH + 1)]
        self.nfr = 0

    def reset(self, view, n):
        self.view = view
        self.n = n
        self.pos = 0
        self.depth = 0
        self.maxd = 0
        self.c1 = self.c2 = self.c3 = self.c4 = self.cu = 0
        self.nfr = 0

    def _skip_ws(self):
        view = self.view
        n = self.n
        pos = self.pos
        while pos < n and view[pos] in _SPACE:
            pos += 1
        self.pos = pos

    @staticmethod
    def _nonfinite(v):
        return v != v or v == _INF or v == -_INF

    def _number(self):
        """扫描数字字面量并返回 float；畸形/非有限返回负错误码。"""
        view = self.view
        n = self.n
        pos = self.pos
        start = pos
        while pos < n:
            ch = view[pos]
            if 48 <= ch <= 57 or ch == 46:  # [0-9] 或 '.'
                pos += 1
            else:
                break
        if pos < n and (view[pos] == 101 or view[pos] == 69):  # e / E
            pos += 1
            if pos < n and (view[pos] == 43 or view[pos] == 45):
                pos += 1
            while pos < n and 48 <= view[pos] <= 57:
                pos += 1
        self.pos = pos
        if pos - start > 512:
            return -40004
        try:
            x = float(view[start:pos])
        except ValueError:
            return -40004
        if self._nonfinite(x):
            return -40007
        return x

    def _factor(self):
        """读取一个因子（含一元符号链与分组），返回 float 或负错误码。"""
        neg = 0
        while True:
            self._skip_ws()
            if self.pos >= self.n:
                return -40005
            ch = self.view[self.pos]
            if ch == 45 or ch == 43:  # 一元符号：仅 '-' 计数
                self.pos += 1
                if ch == 45:
                    neg += 1
                continue
            break
        ch = self.view[self.pos]
        if 48 <= ch <= 57 or ch == 46:
            x = self._number()
            if isinstance(x, int):
                return x
        elif ch == 40:  # 分组：开新帧，组内表达式作为本因子
            self.pos += 1
            self.depth += 1
            if self.depth > _MAXDEPTH:
                self.depth -= 1
                raise _Fatal(40002)
            if self.depth > self.maxd:
                self.maxd = self.depth
            x = self._parse_group()  # 正常返回时新帧已闭合弹出
            if isinstance(x, int):
                return x
        elif ch == 41:  # 因子位遇 ')'：栈外多余右括号致命，栈内语法错误
            if self.depth == 0:
                raise _Fatal(40001)
            return -40005
        elif ch in (42, 47):  # 运算符出现在因子位
            return -40005
        else:  # 字符集之外的字节
            return -40003
        self.cu += neg
        return -x if (neg & 1) else x

    def _parse_group(self):
        """解析一个括号分组（进入时 depth 已加、'(' 已消费），返回组值或负错误码。"""
        self._open_frame()
        r = self._parse_level()
        if isinstance(r, int):
            return r
        self._skip_ws()
        if self.pos >= self.n or self.view[self.pos] != 41:
            self.depth -= 1
            raise _Fatal(40001)
        self.pos += 1
        self.depth -= 1
        return r

    def _open_frame(self):
        fr = self.frames[self.nfr]
        fr[0] = 0.0
        fr[1] = 0.0
        self.nfr += 1

    def _lexical_code(self, start=0):
        """全句词法裁决，忠实复刻 check.py 的 _tokens：从左到右首个词法错误优先。

        优先级：允许字符集之外的字节 40003 > 超长/畸形字面量 40004 >
        字面量非有限 40007；全部合法则返回 40005（说明是纯语法错误）。
        仅在求值已失败时调用，不进热路径。
        """
        view = self.view
        n = self.n
        i = start
        while i < n:
            c = view[i]
            if c in _SPACE:
                i += 1
                continue
            if c in _GRAMMAR:  # 括号与运算符，合法 token
                i += 1
                continue
            if 48 <= c <= 57 or c == 46:  # 数字字面量：与 _tokens 完全一致的贪心扫描
                j = i
                while j < n:
                    d = view[j]
                    if 48 <= d <= 57 or d == 46 or d in (101, 69):
                        j += 1
                    elif d in (43, 45) and j > i and view[j - 1] in (101, 69):
                        j += 1
                    else:
                        break
                if j - i > 512:
                    return -40004
                try:
                    x = float(view[i:j])
                except ValueError:
                    return -40004
                if self._nonfinite(x):
                    return -40007
                i = j
                continue
            return -40003  # 字符集之外的字节
        return -40005

    def _parse_level(self):
        """解析一层表达式（expr 管加减，term 管乘除），返回该层取值或负错误码。

        进入前本层帧已打开；遇组内 ')' 或语句结束即收尾并弹出本帧。
        """
        frames = self.frames
        # 首个 term
        v = self._factor()
        if isinstance(v, int):
            self.nfr -= 1
            return v
        fr = frames[self.nfr - 1]
        fr[1] = v
        while True:
            self._skip_ws()
            if self.pos >= self.n:
                break
            ch = self.view[self.pos]
            if ch == 42 or ch == 47:  # term 内乘除
                self.pos += 1
                r = self._factor()
                if isinstance(r, int):
                    self.nfr -= 1
                    return r
                if ch == 42:
                    self.c3 += 1
                    fr[1] = fr[1] * r
                else:
                    self.c4 += 1
                    if r == 0.0:
                        self.nfr -= 1
                        return -40006
                    fr[1] = fr[1] / r
                if self._nonfinite(fr[1]):
                    self.nfr -= 1
                    return -40007
                continue
            if ch == 43 or ch == 45:  # term 结束，并入 expr 后开始新 term
                # 先把当前 term 合并进 expr
                fr[0] += fr[1]
                if self._nonfinite(fr[0]):
                    self.nfr -= 1
                    return -40007
                self.pos += 1
                r = self._factor()
                if isinstance(r, int):
                    self.nfr -= 1
                    return r
                if ch == 43:
                    self.c1 += 1
                    fr[1] = r
                else:
                    self.c2 += 1
                    fr[1] = -r
                continue
            if ch == 41:  # 本层结束
                if self.depth == 0:  # 栈外多余右括号，致命
                    raise _Fatal(40001)
                break
            if 48 <= ch <= 57 or ch == 46 or ch == 40:
                self.nfr -= 1
                # 词法优先：后段可能含非法字节或畸形字面量
                return self._lexical_code(self.pos)
            self.nfr -= 1
            return -40003  # 字符集之外的字节
        result = fr[0] + fr[1]
        if self._nonfinite(result):
            self.nfr -= 1
            return -40007
        self.nfr -= 1
        return result

    def run(self, view, n):
        self.reset(view, n)
        self._skip_ws()
        if self.pos == n:
            return None  # 空白语句
        self._open_frame()
        r = self._parse_level()
        if isinstance(r, int):
            # 40003/40004/40005 走全句词法裁决（词法错误优先于语法错误）；
            # 40006/40007 是只有求值才能发现的语义错误，原样返回
            return self._lexical_code() if -40005 <= r <= -40003 else r
        self._skip_ws()
        if self.pos != n:  # 残留字节：词法裁决区分非法字节/畸形字面量/语法错误
            ch = self.view[self.pos]
            if ch == 41 and self.depth == 0:
                raise _Fatal(40001)
            return self._lexical_code()
        return (r, self.maxd, self.c1, self.c2, self.c3, self.c4, self.cu)


def _local_objs():
    """返回本线程专属、跨调用复用的 (定长缓冲, 内存视图, 求值器)。"""
    buf = getattr(_local, "buf", None)
    if buf is None:
        buf = bytearray(_MAXSTMT)
        _local.buf = buf
        _local.view = memoryview(buf)
        _local.ev = _Evaluator()
    return buf, _local.view, _local.ev


def reset_stats():
    _STATS["bytes"] = 0
    _STATS["staging"] = 0
    _STATS["stmts"] = 0


def stats():
    """返回本模块计数器：已消费字节数、暂存区峰值字节数、已求值语句数。"""
    return dict(_STATS)


def parse(chunks):
    """chunks: 可迭代的字节片段（任意切分，每片可为空）。

    跨片只保留当前一条语句的字节（定长缓冲复用，超过 4000 字节即丢弃该语句），
    同一条语句无论被切到多少片、以什么顺序喂入，结果与整块输入完全一致。
    """
    buf, view, ev = _local_objs()
    n_total = 0
    staging_peak = 0
    used = 0          # 缓冲内当前语句已保留的逻辑长度（<= _MAXSTMT）
    over = False      # 当前语句已超长，进入只等分号的丢弃模式

    n = 0
    skipped = 0
    sc = [0, 0, 0, 0, 0]
    maxd = 0
    ca = cb = cc = cd = cu = 0
    # Neumaier 补偿求和：O(1) 暂存，精度对齐 math.fsum 量级
    sv = 0.0
    scorr = 0.0
    av = 0.0
    acorr = 0.0

    def _finish_stats():
        _STATS["bytes"] = n_total
        _STATS["staging"] = staging_peak
        _STATS["stmts"] = n

    for chunk in chunks:
        n_total += len(chunk)
        offset = 0
        clen = len(chunk)
        while offset < clen:
            semi = chunk.find(59, offset)
            end = clen if semi < 0 else semi

            if over:
                # 丢弃模式：除分号外的字节一律不保留
                if semi < 0:
                    offset = clen
                    break
                over = False
                offset = semi + 1
                skipped += 1
                sc[2] += 1
                continue

            seg_len = end - offset
            if seg_len:
                room = _MAXSTMT - used
                if seg_len <= room:
                    buf[used:used + seg_len] = chunk[offset:end]
                    used += seg_len
                    if used > staging_peak:
                        staging_peak = used
                else:
                    # 先填满到 _MAXSTMT，再多一个字节即超长：清空并等下一个分号
                    buf[used:_MAXSTMT] = chunk[offset:offset + room]
                    staging_peak = _MAXSTMT
                    over = True
                    used = 0
                    if semi < 0:
                        offset = clen
                        break
                    over = False
                    offset = semi + 1
                    skipped += 1
                    sc[2] += 1
                    continue

            if semi < 0:
                offset = clen
                break

            # 分号收尾：对当前语句求值
            offset = semi + 1
            try:
                r = ev.run(view, used)
            except _Fatal as e:
                _finish_stats()
                raise ValueError(e.code)
            used = 0
            if r is None:  # 空白语句：不计语句数
                continue
            if isinstance(r, int):  # 负编号：跳过型错误
                skipped += 1
                sc[-r - 40003] += 1
                continue
            n += 1
            val, stmt_maxd, k1, k2, k3, k4, kun = r
            if stmt_maxd > maxd:
                maxd = stmt_maxd
            ca += k1
            cb += k2
            cc += k3
            cd += k4
            cu += kun
            t = sv + val
            if abs(sv) >= abs(val):
                scorr += (sv - t) + val
            else:
                scorr += (val - t) + sv
            sv = t
            a = -val if val < 0.0 else val
            t = av + a
            if abs(av) >= abs(a):
                acorr += (av - t) + a
            else:
                acorr += (a - t) + av
            av = t

    # 末尾无分号的残句：静默丢弃（used/over 直接作废，不报错）
    _finish_stats()
    return {"stmts": n, "skipped": skipped, "skip_codes": sc,
            "max_depth": maxd, "ops": [ca, cb, cc, cd], "unary": cu,
            "value_sum": sv + scorr, "abs_sum": av + acorr}
