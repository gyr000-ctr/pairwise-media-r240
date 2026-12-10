# 约束核对表：q25_quantwatch

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

实现文件：`core/core.py`（`core/__init__.py` 已 `from .core import *` 导出
`quantiles / reset_stats / stats`，可直接 `import core; core.quantiles(...)`）。
设计：4096 键定宽统计表 `array('I')` 模块级/线程级复用，单遍顺序聚合，
结果只依赖 `(取值, 权重)` 多重集，与分辨率档位、注入批次/顺序无关。

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 六个形态（uniform/bimodal/tail/same/wide/heavy，另含 tiny/single）在 16/64/256/1024/4096 五档分辨率下九项输出逐位相同，且与 `check.exact`（Fraction 高精度）和只读参照 `witness.quantiles` 逐项一致 | `core/core.py:69` `quantiles`；分辨率仅作闸门 `core/core.py:82-83`；按键聚合 `core/core.py:142`；三 ranks `core/core.py:164-189`；均值 `core/core.py:194` | `check.py:171-184`（第一节：8 形态 × 5 分辨率，`verify` 双参照 + `got != base` 分辨率不变量）；补充全矩阵 `/tmp/qw_inspect/diff_campaign.py` | `cd q25_quantwatch && python check.py` → `OK quantwatch`、`EXIT=0`（连续 3 次，`FAIL lines: 0`）。补充：`multi-seed matrix comparisons OK: 960`、`matrix checks: 320 fails: 0`、`after fuzz checks: 620 fails: 0`（6 形态 × 4 种子 × 5 分辨率 × 4 注入粒度 × 双参照，另加 300 组随机畸形流） |
| C2 | 整块 / 逐条 / 随机八段 / 洗牌四种注入粒度下结果与逐键重算一致，且乱序重放不变 | 单遍流式聚合不保留顺序：`core/core.py:104-144`（`for record in samples` 单趟）；表清零复用 `core/core.py:94-96` | `check.py:186-192`（第二节 tail seed9：whole/single/random k=2,8/shuffle k=3，对 `exact` 校验）；`cases.batches` `cases.py:82-104` | 同一次 `python check.py` 第一节/第二节全部通过（无 `FAIL` 即过）。补充全笛卡尔扫：4 粒度 × 5 档在 C1 的 960/320 次比对中全部 `fails: 0`；`16-thread x5 rounds concurrency OK` |
| C3 | 加权均值与高精度参照相对误差 ≤ 1e-12（权重悬殊 heavy、全同 same、满刻度 wide） | 精确整数加权和 `weighted_sum += value * weight`（`core/core.py:144`）；一次正确舍入除法 `mean = weighted_sum / weight_total`（`core/core.py:194`），等价 `float(Fraction(sx, wsum))` | `check.py:18` `REL=1e-12`；`check.py:122-128` `verify` 均值容差；`check.py:194-197` 第三节 `both(...)` 对 heavy/same/wide 同时比 `exact` 与 witness | `python check.py` → `OK quantwatch`。`python bench.py` 原始均值行：`case=heavy ... mean=2.9949902534113062`、`case=same ... mean=1234`、`case=wide ... mean=2071.7151219512193`；10 万行随机流比对：`large n=100000 OK p50=2043 mean=2044.75036486`（与 Fraction 参照差 < 1e-12） |
| C4 | 分辨率不受支持（40001）、条数 >1048576（40002）为致命型，各返回唯一编号；三类跳过型（40003/40004/40005）丢弃该条计数后继续，编号各归各位 | 40001 `core/core.py:82-83`（先于迭代 samples）；解包保护仅包 `value, weight = record` `core/core.py:108-114`；取值校验 40003 `core/core.py:116-121`；权重校验 40004 `core/core.py:123-128`；超限 40002 `core/core.py:131-139`（位于解包保护外）；计数 `skip_codes=[bad_value,bad_weight,bad_shape]` `core/core.py:148` | `check.py:199-241`（第四节：4 个致命用例断言 `ValueError.args[0]`；8 个跳过用例断言 n/skipped/落码/w_total/p50；`check.py:241` 坏输入后复算） | 可见探针 `python /tmp/qw_inspect/evidence_codes.py` 原始行：`res=0/100/4095 -> ValueError code=40001`；`n=1048577 -> ValueError code=40002`；8 个跳过用例均 `n=2 skipped=1`，落码分别 `[1,0,0]×3`、`[0,1,0]×3`、`[0,0,1]×2`，且 `w_total=5 p50=100`。官方 `python check.py` 第四节通过（EXIT=0） |
| C5 | 1048576 条下单次调用新增内存峰值 ≤ 4096 B；统计表零新增分配并跨调用复用（`stats()["alloc"]==0`） | 复用表：导入期分配主线程表 `core/core.py:46-54`；每线程惰性建表 `core/core.py:88-93`；每次调用逐槽清零而非新建 `core/core.py:94-96`；`array('I')` 定宽 C 存储，槽位上限 2^30 < 2^32（`core/core.py:38-44`）；`alloc` 计数器恒不递增 `core/core.py:57-64` | `check.py:19` `MEM_MAX=4096`；`check.py:161-167` `peak_of`（`tracemalloc.start/reset_peak/get_traced_memory`）；`check.py:243-251` 三档 512/131072/1048576 峰值断言 + `st["alloc"]!=0` 失败 | 与 `check.peak_of` 同实现的探针原始行：`peak 4KB n=512 -> 3352 bytes OK`、`peak 1MB n=131072 -> 3416 bytes OK`、`peak 4MB n=1048576 -> 3356 bytes OK`（均 ≤4096；其中约 3256 B 为 `cases.gen` 内 `random.Random` 状态的输入侧基线）；`stats: {'calls': 3, 'alloc': 0, 'rows': 1180160}`；`python bench.py` 六个形态均打印 `alloc=0` |
| C6 | 单核吞吐 ≥ 只读参照 20 倍；规模 ×10 后每条耗时涨幅 ≤ 10%；50 轮不退化；8 线程并发一致 | 热循环为单趟整数校验 + `array` 聚合（`core/core.py:104-144`），收尾一趟 4096 键扫描（`core/core.py:176-192`）；无排序、无 Fraction、无 per-row 容器分配 | `check.py:20` `ACCEL=20.0`、`check.py:21` `DROP=0.10`；交错计时 `best_pair` `check.py:30-47` 与性能门 `check.py:253-262`；规模比 `per_unit_pair` `check.py:52-71,263-274`；50 轮 `check.py:279-285`；8 线程屏障 `check.py:286-312` | 与 check 同形（reps=5 交错各取最小值）探针四轮：`ratio ... 34.27x / 34.37x / 48.48x / 37.65x`（阈值 20）；`per-unit small=352.5 ns big=306.8 ns growth=-12.97%`（阈值 +10%）。`python bench.py`：`bulk rows=16384 rows_per_s=8286964`（check 内联那次为 8803348）。三次完整 `python check.py` 均 EXIT=0，含全部性能/稳定性/并发门 |
| C7 | 畸形逐类唯一编号；跳过型继续、致命型终止；致命/跳过之后入口仍可继续调用且结果正确 | 同 C4 的控制流；模块级无残留可变调用状态（每调用局部计数 + 线程私有表清零），致命异常不破坏复用表 | `check.py:199-241`（畸形矩阵 + `check.py:241` 坏输入后 `verify(core.quantiles(iter(good),16), exact(good), "坏输入之后复算")`）；`check.py:276-312`（50 轮 + 8 线程后 `check.py:311-312` 并发后复算） | 探针恢复段原始行：`after bad-resolution call: {'n': 1, ..., 'p50': 2048, ..., 'mean': 2048.0, 'top': 2048}`；`after skip call, next call: {'n': 2, 'w_total': 1025, ..., 'p50': 7, 'p90': 7, 'p99': 7, 'mean': 7.0, 'top': 7}`；并发补充 `16-thread x5 rounds concurrency OK`；官方套件连续 3 次 `OK quantwatch` |

## 约定

- 只允许使用 Python 标准库；实现仅 import `threading` 与 `array`（均为标准库）。
- 验收命令：`cd q25_quantwatch && python check.py`（桩必须失败、参考实现必须通过）。
  本机 `python` 为 `/home/gyr/.local/bin/python`（Python 3.12.16），与 `witness.py`
  内嵌 3.12 字节码匹配；`/usr/bin/python3` 为 3.14.4，加载该 witness 字节码会段错误，
  属只读参照产物与解释器版本的既有兼容问题，验收请使用 README 约定的 `python`。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。
- 未修改 `check.py`、`cases.py`、`bench.py`、`witness.py` 及任何测试；
  本次唯一功能改动为 `core/core.py`，本文件为核对表填写。

## 本次验收原始记录（2026-12-11）

```bash
$ cd /home/gyr/feedback/uid79583/q25_quantwatch && python check.py; echo EXIT=$?
case=uniform rows=4000 keys=97 alloc=0 ms=0.515 p50=48 p90=87 p99=96 mean=47.78725
case=bimodal rows=3000 keys=80 alloc=0 ms=0.384 p50=333 p90=3630 p99=3638 mean=1640
case=tail rows=2500 keys=1093 alloc=0 ms=0.371 p50=344 p90=1180 p99=2325 mean=503.5052
case=same rows=500 keys=1 alloc=0 ms=0.187 p50=1234 p90=1234 p99=1234 mean=1234
case=wide rows=4096 keys=4096 alloc=0 ms=0.662 p50=2047 p90=3721 p99=4073 mean=2071.7151219512193
case=heavy rows=600 keys=7 alloc=0 ms=0.184 p50=3 p90=6 p99=6 mean=2.9949902534113062
bulk rows=16384 rows_per_s=8803348
done
OK quantwatch
EXIT=0
```

连续三次重复验收：

```text
run1 EXIT=0 -> OK quantwatch
  FAIL lines: 0
run2 EXIT=0 -> OK quantwatch
  FAIL lines: 0
run3 EXIT=0 -> OK quantwatch
  FAIL lines: 0
```

补充一致性/资源/性能探针（脚本位于会话临时目录 `/tmp/qw_inspect/`，
判定逻辑与 `check.py` 中 `exact/verify/peak_of/best_pair` 相同）：

```text
matrix checks: 320 fails: 0
after fuzz checks: 620 fails: 0
multi-seed matrix comparisons OK: 960
large n=20000 OK p50=2049 mean=2050.4511962
large n=100000 OK p50=2043 mean=2044.75036486
large n=50000 OK p50=3 mean=3.0036920332
16-thread x5 rounds concurrency OK
ALL DIFF CAMPAIGN PASSED, comparisons = 966

peak 4KB n=512 -> 3352 bytes OK
peak 1MB n=131072 -> 3416 bytes OK
peak 4MB n=1048576 -> 3356 bytes OK
stats: {'calls': 3, 'alloc': 0, 'rows': 1180160}

ratio round0: witness=71.716ms core=2.093ms ratio=34.27x
ratio round1: witness=119.245ms core=3.469ms ratio=34.37x
ratio round2: witness=97.598ms core=2.013ms ratio=48.48x
ratio round3: witness=78.330ms core=2.081ms ratio=37.65x
per-unit small=352.5 ns big=306.8 ns growth=-12.97%
```

错误码与恢复探针完整输出见上表 C4/C7 行；只读参照侧交叉确认：
`witness.quantiles` 对 1048577 条有效流同样抛 `ValueError(40002)`，
其分位/均值/top 算法（自定义比较排序 + Fraction 最近秩 + 分组聚合最重键）
与本实现的 4096 键表算法在全部公开/随机矩阵上逐字段一致。
