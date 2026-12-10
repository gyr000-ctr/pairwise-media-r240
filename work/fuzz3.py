"""第三轮 fuzz：跳过码分类以 witness 与 check.exact 双参照为准。
只有 core 与【两个参照都不同】才算失败；两参照自身分歧的输入 check.py 不可能
同时要求相等，单独统计。致命括号按 check.py 硬性测试处理（core 判 40001）。"""
import random
import sys

TASK = "/home/gyr/feedback/uid79581/q25_streamexpr2"
sys.path.insert(0, TASK)
import core  # noqa: E402
import witness  # noqa: E402
import cases  # noqa: E402
import check as checkmod  # noqa: E402

rnd = random.Random(424242)
real_fail = 0
ref_disagree = 0
checked = 0
paren_blessed = 0


def codes_of(fn, s, takes_bytes=False):
    """返回 (fatal_code 或 None, skip_codes 元组)。"""
    try:
        r = fn(s) if takes_bytes else fn([s])
        return None, tuple(r["skip_codes"])
    except ValueError as e:
        return e.args[0], None


def has_extra_close(stmt):
    depth = 0
    for b in stmt:
        if b == 40:
            depth += 1
        elif b == 41:
            if depth == 0:
                return True
            depth -= 1
    return False


base, _ = cases.stream("mixed", 11)
for trial in range(6000):
    blob = bytearray(base)
    for _ in range(rnd.randint(1, 3)):
        pos = rnd.randrange(len(blob))
        if rnd.random() < 0.5:
            blob[pos] = rnd.randrange(256)
        else:
            blob.insert(pos, rnd.randrange(256))
    blob = bytes(blob)
    for stmt in blob.split(b";")[:-1]:
        s = stmt + b";"
        wf, wc = codes_of(witness.parse, s)
        xf, xc = codes_of(checkmod.exact, s, takes_bytes=True)
        try:
            gr = core.parse([s])
            gf, gc = None, tuple(gr["skip_codes"])
        except ValueError as e:
            gf, gc = e.args[0], None
        checked += 1

        # check.py 认可的致命括号分歧：core 40001，而参照判跳过
        if gf == 40001 and has_extra_close(stmt) and gf != wf and gf != xf:
            paren_blessed += 1
            continue

        if wf != xf or wc != xc:
            # 两参照自身分歧：check.py 无法同时满足，不计 core 失败，
            # 但记录 core 是否至少与其中一方一致
            if (gf, gc) not in ((wf, wc), (xf, xc)):
                real_fail += 1
                print("FAIL(core 与两参照都不同，且两参照自身也分歧):", repr(stmt[:60]))
                print("   witness", wf, wc, " exact", xf, xc, " core", gf, gc)
            else:
                ref_disagree += 1
            continue

        # 两参照一致：core 必须相同
        if (gf, gc) != (wf, wc):
            real_fail += 1
            print("FAIL(两参照一致但 core 不同):", repr(stmt[:60]))
            print("   refs", wf, wc, " core", gf, gc)
            if real_fail > 20:
                break
    if real_fail > 20:
        break

print("checked stmts =", checked)
print("两参照自身分歧(不可测, core 至少随一方) =", ref_disagree)
print("check.py 认可的多余右括号致命 =", paren_blessed)
print("REAL FAILS =", real_fail)
sys.exit(1 if real_fail else 0)
