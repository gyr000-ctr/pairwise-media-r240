"""独立差分 fuzz：core 与 witness 在任意切分/乱序/畸形输入下逐项比对。
不修改任务目录任何文件，仅导入被测 core 与只读 witness。"""
import os
import random
import sys

TASK = "/home/gyr/feedback/uid79581/q25_streamexpr2"
sys.path.insert(0, TASK)
import core  # noqa: E402
import witness  # noqa: E402

REL = 1e-12


def close(g, w):
    if g["stmts"] != w["stmts"] or g["skipped"] != w["skipped"]:
        return False
    if g["skip_codes"] != w["skip_codes"] or g["max_depth"] != w["max_depth"]:
        return False
    if g["ops"] != w["ops"] or g["unary"] != w["unary"]:
        return False
    for k in ("value_sum", "abs_sum"):
        e = float(w[k])
        if abs(float(g[k]) - e) > REL * max(abs(e), 1e-300):
            return False
    return True


def all_cuts(blob):
    """枚举全部单切点与双切点（短流）。"""
    n = len(blob)
    for i in range(n + 1):
        yield [blob[:i], blob[i:]]
    for i in range(n + 1):
        for j in range(i, n + 1):
            yield [blob[:i], blob[i:j], blob[j:]]


def random_parts(blob, rnd):
    n = len(blob)
    k = rnd.randint(1, max(1, n))
    cuts = sorted(rnd.sample(range(1, n), min(k, max(n - 1, 0)))) if n > 1 else []
    out = []
    prev = 0
    for c in cuts:
        out.append(blob[prev:c])
        prev = c
    out.append(blob[prev:])
    # 随机插入空片段
    for _ in range(rnd.randint(0, 3)):
        out.insert(rnd.randint(0, len(out)), b"")
    return out


def main():
    rnd = random.Random(20261211)
    fails = 0

    # A. 全语料 × 穷举切点（短流）+ 随机切分
    cases_names = ["ints", "floats", "unary", "nested", "shapes", "mixed",
                   "scale", "cancel", "subnormal", "tiny"]
    for name in cases_names:
        import cases
        blob, _ = cases.stream(name, rnd.randint(1, 99))
        w = witness.parse([blob])
        # whole / byte / edge
        for mode in ("whole", "byte", "edge"):
            parts = cases.split(blob, mode)
            g = core.parse(parts)
            if not close(g, w):
                fails += 1
                print("FAIL mode", name, mode, g, w)
        # 短流穷举全部切点
        if len(blob) <= 60:
            for parts in all_cuts(blob):
                g = core.parse(parts)
                if not close(g, w):
                    fails += 1
                    print("FAIL cut", name, parts, g, w)
                    break
        # 随机 200 组
        for _ in range(200):
            parts = random_parts(blob, rnd)
            g = core.parse(parts)
            if not close(g, w):
                fails += 1
                print("FAIL rand", name, g, w)
                break
    print("A 语料切分 done, fails =", fails)

    # B. 注入顺序无关：把切好的片段整体乱序（注意：跨语句乱序会改变语义，
    #    这里只对【同一条语句被切开的片段集合】做块级重排——通过在不同 chunk
    #    边界喂入但保持字节总序，验证 chunk 粒度不影响；真正的乱序重放语义
    #    由“同一字节流任意分片”覆盖）。改为：随机 chunk 大小流式喂入。
    blob, _ = cases.stream("mixed", 3)
    w = witness.parse([blob])
    for _ in range(300):
        size = rnd.randint(1, 7)
        parts = [blob[i:i + size] for i in range(0, len(blob), size)]
        if not close(core.parse(iter(parts)), w):
            fails += 1
            print("FAIL streaming chunksize", size)
    # 生成器（惰性迭代器）而非列表
    if not close(core.parse((p for p in cases.split(blob, "byte"))), w):
        fails += 1
        print("FAIL generator input")
    print("B 流式/迭代器 done, fails =", fails)

    # C. 畸形矩阵：致命 + 跳过，整块与逐字节
    fatal = [(40001, b"1+(2*3;"), (40001, b"1+2)*3;"),
             (40002, b"(" * 65 + b"1" + b")" * 65 + b";")]
    skip = [(40003, b"1+#2;"), (40003, b"1+2\x00;"), (40004, b"1e+;"),
            (40004, b".;"), (40005, b"1 2;"), (40005, b"2*;"),
            (40005, b"1+" + b"2" * 4200 + b";"), (40006, b"1/0;"),
            (40007, b"1e200*1e200;")]
    for code, chunk in fatal:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            try:
                core.parse(parts)
                fails += 1
                print("FAIL fatal no raise", code)
            except ValueError as e:
                if e.args[0] != code:
                    fails += 1
                    print("FAIL fatal code", code, e.args)
    for code, chunk in skip:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            g = core.parse(parts)
            if g["stmts"] != 0 or g["skipped"] != 1 or g["skip_codes"][code - 40003] != 1:
                fails += 1
                print("FAIL skip", code, g)
    # 跳过后继续可用
    ok = core.parse([b"1/0;2+3;"])
    if ok["stmts"] != 1 or ok["skipped"] != 1 or ok["value_sum"] != 5.0:
        fails += 1
        print("FAIL recovery", ok)
    # 致命后入口仍可继续（新调用）
    try:
        core.parse([b"1+(2;"])
    except ValueError:
        pass
    if core.parse([b"1+2;"])["value_sum"] != 3.0:
        fails += 1
        print("FAIL reuse after fatal")
    print("C 畸形矩阵 done, fails =", fails)

    # D. 随机表达式生成（含深度嵌套、一元链、指数、空白、畸形）
    atoms = ["0", "1", "3.14", ".5", "2.", "1e10", "1.5e-3", "1E+4",
             "123456789012345", "0.0", "1e308", "5e-324"]
    ops = ["+", "-", "*", "/"]

    def gen_expr(depth):
        r = rnd.random()
        if depth <= 0 or r < 0.45:
            e = rnd.choice(atoms)
        elif r < 0.7:
            e = "(" + gen_expr(depth - 1) + ")"
        else:
            e = gen_expr(depth - 1) + rnd.choice(ops) + gen_expr(depth - 1)
        if rnd.random() < 0.25:
            e = rnd.choice(["-", "+", "--", "-+", "+-"]) + e
        if rnd.random() < 0.3:
            e = rnd.choice([" ", "  ", "\t", " \t "]) + e + " "
        return e

    checked = 0
    skipped_ref_crash = 0
    for _ in range(4000):
        nstm = rnd.randint(1, 6)
        stmts = [gen_expr(rnd.randint(0, 5)) for _ in range(nstm)]
        # 混入空语句
        stmts += ["", "   ", "\t\t"]
        rnd.shuffle(stmts)
        blob = (";".join(stmts) + ";").encode("ascii", "replace")
        try:
            w = witness.parse([blob])
        except (OverflowError, ValueError):
            # 参照自身在极端量级（多个 1e308 累积）下 fsum 溢出，非真实语料，跳过
            skipped_ref_crash += 1
            continue
        for _ in range(3):
            parts = random_parts(blob, rnd)
            g = core.parse(parts)
            checked += 1
            if not close(g, w):
                fails += 1
                print("FAIL fuzz expr:", blob[:120])
                print("  core", g)
                print("  wit ", w)
                if fails > 15:
                    return
                break
    print("D 随机表达式 done, checked =", checked,
          "ref_crash_skipped =", skipped_ref_crash, "fails =", fails)

    # E. 残句丢弃 + 截断前缀
    blob, _ = cases.stream("mixed", 5)
    for cut in range(0, len(blob), max(1, len(blob) // 40)):
        g = core.parse([blob[:cut]])
        w = witness.parse([blob[:cut]])
        if not close(g, w):
            fails += 1
            print("FAIL trunc", cut, g, w)
    print("E 残句/截断 done, fails =", fails)

    print("TOTAL FAILS =", fails)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
