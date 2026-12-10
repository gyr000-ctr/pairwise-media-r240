"""第二轮 fuzz：字节级畸形注入、深度边界、线程一致性、缩放曲线、精度对照 Fraction。"""
import random
import sys
import threading
import time
from fractions import Fraction

TASK = "/home/gyr/feedback/uid79581/q25_streamexpr2"
sys.path.insert(0, TASK)
import core  # noqa: E402
import witness  # noqa: E402
import cases  # noqa: E402

REL = 1e-12
rnd = random.Random(778899)
fails = 0


def close(g, w):
    if (g["stmts"], g["skipped"], g["skip_codes"], g["max_depth"],
            g["ops"], g["unary"]) != (w["stmts"], w["skipped"], w["skip_codes"],
                                      w["max_depth"], w["ops"], w["unary"]):
        return False
    for k in ("value_sum", "abs_sum"):
        e = float(w[k])
        if abs(float(g[k]) - e) > REL * max(abs(e), 1e-300):
            return False
    return True


# 1) 字节级畸形注入：在合法流随机位置替换/插入 0..255 字节，逐字节喂入
def has_extra_close(blob):
    """扫描全流，若任一语句在栈深为 0 时遇到 ')' 即存在“多余右括号”。
    check.py 明确要求此类由 core 判致命 40001（witness 判跳过 40005，以 check 为准）。"""
    depth = 0
    for b in blob:
        if b == 59:  # 分号：每条语句独立计深
            depth = 0
        elif b == 40:
            depth += 1
        elif b == 41:
            if depth == 0:
                return True
            depth -= 1
    return False


base, _ = cases.stream("mixed", 11)
blessed = 0
for trial in range(3000):
    blob = bytearray(base)
    for _ in range(rnd.randint(1, 3)):
        pos = rnd.randrange(len(blob))
        if rnd.random() < 0.5:
            blob[pos] = rnd.randrange(256)          # 替换
        else:
            blob.insert(pos, rnd.randrange(256))    # 插入
    blob = bytes(blob)
    try:
        w = witness.parse([blob])
    except ValueError:
        # 参照致命：core 也必须致命且同码
        try:
            core.parse([blob[i:i + 1] for i in range(len(blob))])
            fails += 1
            print("FAIL: witness fatal but core not", blob[:60])
        except ValueError as e2:
            if e2.args[0] not in (40001, 40002):
                fails += 1
                print("FAIL: fatal code mismatch", e2.args)
        continue
    # witness 非致命
    try:
        g = core.parse([blob[i:i + 1] for i in range(len(blob))])
    except ValueError as e:
        # 仅当属于 check.py 认可的“多余右括号致命”分歧时允许，且必须是 40001
        if e.args[0] == 40001 and has_extra_close(blob):
            blessed += 1
            continue
        fails += 1
        print("FAIL: core fatal %r but witness non-fatal, blob=" % e.args, blob[:80])
        continue
    if not close(g, w):
        fails += 1
        print("FAIL byte-inject", blob[:80])
        print("  core", g)
        print("  wit ", w)
        if fails > 10:
            break
print("1) 字节级畸形注入 fails =", fails, "受认可的多余右括号致命分歧 =", blessed)

# 2) 深度边界：恰好 64 / 65 / 66 层，且切点落在括号上
for d in (1, 2, 63, 64, 65, 66):
    s = b"(" * d + b"1" + b")" * d + b";"
    wcode = None
    try:
        w = witness.parse([s])
    except ValueError as e:
        wcode = e.args[0]
    for parts in ([s], [s[i:i + 1] for i in range(len(s))]):
        try:
            g = core.parse(parts)
            if wcode is not None:
                fails += 1
                print("FAIL depth", d, "expected fatal", wcode)
            else:
                ww = witness.parse([s])
                if g["max_depth"] != ww["max_depth"] or g["stmts"] != ww["stmts"]:
                    fails += 1
                    print("FAIL depth count", d, g, ww)
        except ValueError as e:
            if wcode is None or e.args[0] != wcode:
                fails += 1
                print("FAIL depth fatal", d, e.args, "want", wcode)
print("2) 深度边界 fails =", fails)

# 3) 超长语句边界：3999/4000/4001/4002 字节的单语句
for L in (3999, 4000, 4001, 4002, 5000):
    # 构造合法但很长的表达式：1+1+1... 控制总长
    s = (b"1+" * ((L // 2) + 1))[:L]
    s = s + b";"
    w = witness.parse([s])
    g = core.parse([s[i:i + 1] for i in range(len(s))])
    if not close(g, w):
        fails += 1
        print("FAIL long stmt L=", L, g["skipped"], w["skipped"],
              g["skip_codes"], w["skip_codes"])
print("3) 超长语句 fails =", fails)

# 4) 8 线程并发一致性（与单线程 witness 对照）
docs = []
for case in ("ints", "floats", "unary", "nested", "shapes", "mixed"):
    raw, _ = cases.stream(case, 41)
    docs.append((raw, witness.parse([raw])))
errors = []
barrier = threading.Barrier(8)


def work(k):
    try:
        barrier.wait()
        for r in range(4):
            raw, exp = docs[(k + r) % len(docs)]
            mode = ("whole", "byte", "edge", "random")[r]
            parts = cases.split(raw, mode, seed=k + r)
            if not close(core.parse(parts), exp):
                errors.append("thread %d mismatch %s" % (k, mode))
    except Exception as e:  # noqa: BLE001
        errors.append("thread %d exc %r" % (k, e))


ts = [threading.Thread(target=work, args=(k,)) for k in range(8)]
for t in ts:
    t.start()
for t in ts:
    t.join()
if errors:
    fails += 1
    print("4) 线程错误:", errors[:3])
else:
    print("4) 8 线程并发一致 OK")

# 5) 缩放曲线：每字节耗时随规模的变化（1x -> 10x -> 100x）
blob = cases.stream("big", 22)[0]
gc = __import__("gc")
gc.disable()
rates = []
for mult in (2048, 20480, 204800):
    head = cases.head(blob, mult)
    if not head:
        continue
    for _ in range(2):
        core.parse([head])
    best = 1e9
    for _ in range(7):
        t0 = time.perf_counter()
        core.parse([head])
        best = min(best, time.perf_counter() - t0)
    per_byte = best / len(head)
    rates.append((len(head), per_byte))
gc.enable()
for ln_, pb in rates:
    print("   n=%7d  %.3f ns/byte" % (ln_, pb * 1e9))
base_pb = rates[0][1]
for ln_, pb in rates[1:]:
    rise = (pb - base_pb) / base_pb
    print("   相对 2KB 档涨幅 @%d: %+.2f%% (限 +10%%)" % (ln_, rise * 100))
    if rise > 0.10:
        fails += 1
        print("FAIL 缩放涨幅超限")

# 6) 精度：与 check.exact 的 Fraction 高精度参照对照（病态数值）
sys.path.insert(0, TASK)
import check as checkmod  # noqa: E402
for case in ("scale", "cancel", "subnormal"):
    raw, _ = cases.stream(case, 9)
    exp = checkmod.exact(raw)
    for mode in ("whole", "byte", "edge"):
        g = core.parse(cases.split(raw, mode))
        for k in ("value_sum", "abs_sum"):
            e = exp[k]
            if abs(float(g[k]) - e) > REL * max(abs(e), 1e-300):
                fails += 1
                print("FAIL precision", case, mode, k, g[k], e)
print("6) 高精度 Fraction 对照 fails =", fails)

# 7) 吞吐倍数（与 witness 同条件交错）
raw, _ = cases.stream("bulk", 12)
parts = cases.split(raw, "whole")
gc.disable()
tw = tn = 1e9
for _ in range(5):
    t0 = time.perf_counter(); witness.parse(parts); tw = min(tw, time.perf_counter() - t0)
    t0 = time.perf_counter(); core.parse(parts); tn = min(tn, time.perf_counter() - t0)
gc.enable()
print("7) 吞吐: witness %.2f ms, core %.3f ms, 倍数 %.1fx (限 20x)"
      % (tw * 1e3, tn * 1e3, tw / tn))
if tw / tn < 20.0:
    fails += 1
    print("FAIL 吞吐不足")

print("TOTAL FAILS =", fails)
sys.exit(1 if fails else 0)
