# 约束核对表：q25_streamexpr2

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 六类语句形态在整块/逐字节/结构边界/随机 1000 组切分下六项输出一致 | `core/core.py:338` `parse()` 分片重组；`_Evaluator._parse_level` `core/core.py:224` 求值 | `check.py` 第一节（ints/floats/unary/nested/shapes/mixed × whole/byte/edge/random2/random7/random1000，与 `exact`、`witness` 双参照 `verify`）；另 `work/fuzz.py` A 段 | `python3.12 check.py` → `OK streamexpr2`；`work/fuzz.py` → `A 语料切分 done, fails = 0` |
| C2 | 短流枚举全部两个切点（分号、括号、运算符、数字中间）结果一致 | `parse()` 内层 `chunk.find(59,...)` 按分号重组、定长缓冲跨片只留当前语句 `core/core.py:338-420` | `check.py` 第二节对 `tiny` 流穷举 `(i,j)` 全切点；`work/fuzz.py` `all_cuts()` | `python3.12 check.py` → `OK streamexpr2`；`work/fuzz.py` 穷举全部单/双切点 `fails = 0` |
| C3 | 与只读参照逐项一致，病态数值与高精度参照相对误差 ≤1e-12 | 取值 Neumaier 补偿求和 `core/core.py:355-393`；运算与参照同序（左结合、同优先级） | `check.py` 第三节 scale/cancel/subnormal × whole/byte/edge 同时对 `exact`(Fraction) 与 `witness`；`work/fuzz2.py` 第 6 节 | 对 `math.fsum` 最大相对误差 `2.17e-16`、对 Fraction `0.000e+00`（限 1e-12）；`check.py` → `OK streamexpr2` |
| C4 | 尾部无分号残句按前缀丢弃不报错；已消费字节数与语句计数自报一致 | 残句 `used/over` 直接作废不报错（`parse()` 收尾 `core/core.py:412-416`）；`reset_stats/stats` `core/core.py:327-335`，字节累计 `n_total` | `check.py` 第四节截断 `good[:cut]` 对 `exact`；第五节校验 `stats()['bytes']==len(blob)`、`['stmts']==got['stmts']` | 三档均 `bytes_ok=True stmts_ok=True`；截断 0/1/2/5/11/len-1/len 全过；`check.py` → `OK streamexpr2` |
| C5 | 4 KB / 1 MB / 4 MB 三档新增内存峰值与暂存峰值 ≤4 KB，工作缓冲零新增分配 | 线程局部定长 `bytearray(4000)` 与求值器单例 `_local_objs()` `core/core.py:316-324`；帧列表 `__init__` 一次建 65 个复用 `core/core.py:71-72`；逐语句零对象（跳过型走负返回码，无异常 traceback） | `check.py` 第五节 `tracemalloc` 峰值 + `stats()['staging']`；`work` 分配审计 | 预热后测量窗口峰值 `4KB=762B 1MB=1048B 4MB=890B`、`staging=30B`（均 ≤4096）；4000 语句仅 10 个固定分配块、与语句数无关 |
| C6 | 吞吐 ≥ 只读参照 20 倍，规模放大 10 倍每字节耗时上升 ≤10%；8 线程并发一致 | 热路径 C 级 `bytes.find`/切片、迭代式求值无递归无闭包；线程局部状态保证并发隔离 `core/core.py:37-47,316` | `check.py` 第六节 `best_pair`/`per_unit_pair`、第七节 8 线程 Barrier；`work/fuzz2.py` 第 4/5/7 节 | 吞吐 `witness 41.99ms / core 1.60ms = 26.28x`（限 20x）；缩放 `258.1→269.6 ns/B，+4.45%`（限 +10%）；8 线程 `并发一致 OK` |
| C7 | 畸形逐类唯一编号，跳过型继续 / 致命型终止，之后入口仍可继续 | 编号常量 `40001..40007`；致命 `_Fatal`→`ValueError` `core/core.py:39-46,374-376`；跳过型负码累计 `core/core.py:377-381`；词法裁决 `_lexical_code` `core/core.py:183`；超长丢弃模式 `over` `core/core.py:397` | `check.py` 第四节 3 致命 + 9 跳过（整块与逐字节）、跳过后 `1/0;2+3;` 复用、致命后新调用复用；`work/fuzz.py` C 段、`work/fuzz3.py` | `check.py` → `OK streamexpr2`；`work/fuzz3.py` 215628 畸形语句 `REAL FAILS = 0`（多余右括号按 check.py 判致命 40001，与只读参照的 40005 差异以 check.py 为准） |

## 约定

- 只允许使用 Python 标准库；不允许引入第三方依赖。
- 验收命令：`cd q25_streamexpr2 && python check.py`（桩必须失败、参考实现必须通过）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。

## 备注

- 多余右括号（栈深为 0 时遇 `)`）：只读参照 `witness.py` 判跳过型 40005，而 `check.py`
  第四节致命用例 `b"1+2)*3;"` 明确要求 `core` 抛 `ValueError(40001)`。两者冲突时以
  `check.py` 为准，本实现按致命 40001 终止整条流；缺右括号（未闭合 `(`）三方一致判 40001。
- 多小数点等字面量在 `witness` 与 `check.exact` 之间本身编号不同（40005 vs 40004），
  此类输入 `check.py` 不可能要求同时等于两参照；本实现与 `check.py` 的 `_tokens` 词法
  规则对齐（判 40004）。差分 fuzz 中单独统计为“两参照自身分歧”，不计失败。
- 验证脚本位于仓库外 `../work/`（fuzz/fuzz2/fuzz3），不修改任务目录内任何检查脚本或测试。
