# 约束核对表：q25_padmerge

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

本次交付只实现 `core/core.py`（`core/__init__.py` 仍为 `from .core import *`）；
`check.py` / `cases.py` / `witness.py` / `bench.py` 均未修改，仅运行。
验收解释器：`/home/gyr/.local/bin/python3.12`（CPython 3.12.16；`python` 与
`python3` 在当前 PATH 下也指向同一 uv CPython 3.12）。注意 `/usr/bin/python3`
是 3.14，只读参照 `witness.py` 内嵌字节码在 3.14 下段错误，验收一律用 3.12。

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 六类掩码形态（全有效/四分之一/隔位/非整字节桶长/全掩掉/残留非有限）× 整块/逐字节/掩码边界/随机千组四类切分（另含随机 2、7 组）与短流全部切点，六项输出一致 | 流式状态机 `accumulate`（`core/core.py:248`）；帧分发 `_handle_frame`（`core/core.py:170`）；任意切点泵入复用暂存（`core/core.py:290-360`）；切点矩阵由 `cases.split` 生成 | `check.py` 一、功能矩阵 `check.py:226-235`（8 形态 × 6 切分，逐组与 `exact` 及 `witness` 双比对）；短流全切点 `check.py:242-251`（tail 每 5 字节两段；tiny 全部 i,j 三段） | `python check.py` → `EXIT=0`，末行 `OK padmerge`（见附录 A）。追加 60 种子 ×15 语料 ×6 切分差分：`seed matrix done, fails= 0`；4000 组随机帧+随机切点（每 20 组对 witness）：`frame fuzz done, fails= 0` |
| C2 | 被掩位置不计入；桶长非整字节时超出桶长的位必须为零（超长位置位走 40006） | 超长位判定 `m >> bucket`（`core/core.py:186-187`）；置位数核对 `m.bit_count()!=valid`（`core/core.py:189-190`）；非全有效帧把被掩槽位清零后再求和（暂存就地 `core/core.py:205-210`，分块工作块 `core/core.py:228-235`）；计数 `n += valid`、`masked += bucket-valid`（`core/core.py:307-311,352-356`） | `check.py:238-241`（none：`n==0 && masked==6*48 && sum==0.0`）；`check.py:106-143` 参照的掩码逐位语义；C1 全部用例的 `verify` 六项比对 | `python check.py` 全过（`OK padmerge`）；`bench.py` 原始行 `case=none bytes=1236 frames=6 valid=0 masked=288 ... sum=0`、`case=sparse ... valid=288 masked=864`、`case=half ... valid=640 masked=640` |
| C3 | 1e20 尺度混排、近零抵消、次正规与高精度参照相对误差 ≤1e-12 | 帧/块内 C 级 `math.fsum`（Shewchuk 补偿）`_frame_sums`（`core/core.py:147-167`）；全局流式 Shewchuk 部分和 `ExactSum`（`core/core.py:55-91`）跨帧合并、末次 `fsum` 舍入（`core/core.py:384-391`）；v=1 int8 整数和精确乘 1/128（`core/core.py:155-158`） | `check.py` 三、精度 `check.py:253-257`（scale/cancel/subnormal × whole/byte/edge，`both()` 同时比 `exact` 的 Fraction 累加与 witness）；容差 `REL=1e-12`（`check.py:164`） | `python check.py` → `OK padmerge`（精度断言失败会 `FAIL ...` 并 exit 1）。累加器独立性质测试 `python /tmp/padwork/exact_test2.py`：`max plist len seen: 16 FAILS: 0`（约 1.3 万组对抗序列与 `Fraction`/`math.fsum` 逐位一致）；4MB 非稠密语料对 `check.exact`：`verify big nondense half/sparse/alt ... OK`，sum 与 Fraction 参照逐位相同 |
| C4 | 掩码为 1 位置含 NaN/无穷、超长位被置位各返回唯一编号（40005/40006）并计为跳过，整帧丢弃后继续 | 40006 提前返回（`core/core.py:186-187`）；非有限由 `_frame_sums` 结果/异常判定并返回 40005（`core/core.py:160-166,198-199,237-239`）；跳过计数与六类编号 `codes[code-40001]`（`core/core.py:313-315,358-360`）；坏帧帧内 `ExactSum` 弃用、不并入全局 | `check.py:270-292`（4 个跳过畸形 × 整块/逐字节，前置好帧后断言 `frames==1,skipped==1,skip_codes[code-40001]==1`）；`check.py:293-297` 跳过之后仍正确（2 帧提交、sum=2.5） | `python check.py` → `OK padmerge`；扩展畸形矩阵（11 类片段 × 整块/逐字节 + 恢复链）：`malformed done, fails= 0`；并发压测中该路径亦被覆盖 |
| C5 | 4 KB / 1 MB / 4 MB 三档单次调用新增内存峰值与暂存峰值 ≤4 KB，暂存只留当前一帧并复用 | 装配块 `stage=bytearray()` 惰性增长、逐帧复用、上界 MAX_FRAME=2120（`core/core.py:269,373-376`）；分块工作块固定 `work=bytearray(512)`（`core/core.py:122,270`）；拷贝按 256 字节分片压低赋值瞬时双缓冲 `_put`（`core/core.py:130-145`）；计数器 `_STATS`/`reset_stats`/`stats`（`core/core.py:40-52,379-381`） | `check.py` 五、资源 `check.py:301-315`：`peak_of` 用 `tracemalloc` 量新增峰值并断言 `peak>4096` 失败、`stats()["staging"]>4096` 失败、`bytes==len(blob)`、`frames==got["frames"]` | 用 `check.peak_of` 同法复测（附录 B）原始行：`4KB blob_bytes=2520 tracemalloc_peak=2030 staging_peak=512`；`1MB blob_bytes=1048576 tracemalloc_peak=3375 staging_peak=1296`；`4MB blob_bytes=4194304 tracemalloc_peak=2959 staging_peak=944`，均 ≤4096。另加测 4MB **非全有效**（half/sparse/alt 各约 3355 帧）：峰值 2966/2998/2998、staging=674，`MEM ... TOTAL FAILS: 0` |
| C6 | 单核吞吐 ≥ 只读参照 20 倍；规模放大 10 倍每字节耗时涨幅 ≤10%；8 线程并发一致 | 全有效帧走 `memoryview.cast` + C 级 `math.fsum`/`map(abs,...)` 零 Python 逐值循环（`core/core.py:193-203`）；非全有效帧分块 C 求和（`core/core.py:217-246`）；解析无整条流拷贝、无第三方依赖（仅 `import math`） | `check.py` 六、性能 `check.py:319-342`（`best_pair` 交错各 5 次取 min，`ratio>=20`；`per_unit_pair` 8 vs 80 帧、reps=11，`t_big<=1.10*t_small`）；`check.py` 七、稳定性 `check.py:344-371`（Barrier 8 线程 ×2 轮 edge 切分对 `exact`，再主线程复算）；`bench.py` 指标 | 最终代码同法测量（附录 B）：`witness_min_ms=21.076 core_min_ms=0.795 ratio=26.52 threshold=20`；`per_byte_ns small=5.099 big=5.038 ratio_big/small=0.9882 limit=1.10`。`python bench.py`：`bulk bytes=39625 valid=14336 valid_per_s=19273324`（参照约 1.43e6 valid/s 量级，见 witness 计时）。`python check.py` 含 8 线程段 → `OK padmerge`；扩展并发压测：`concurrency errors: []` |
| C7 | 畸形矩阵六类各给唯一编号；40001 版本不支持 / 40002 填充非零 / 40003 置位数不符 / 40004 桶长 0 或 >512 为致命型终止；40005 非有限 / 40006 超长位置位为跳过型整帧丢弃计数后继续；之后入口仍可继续 | 帧头唯一校验顺序 `_read_header`：版本→填充→桶长(40004)→有效长度(40003)（`core/core.py:94-110`）；掩码 40006/40003（`core/core.py:186-190`）；致命错误以 `ValueError(编号)` 直接抛出（驱动不捕获，`core/core.py:292-293,305`）；跳过型只累加 `skipped` 与 `codes` 后继续循环；无模块级可变解析状态，每次调用独立 | `check.py:260-285`（7 个致命片段 × 整块/逐字节，断言 `ValueError.args[0]==code`）；`check.py:286-297`（4 个跳过片段 + 跳过后续算）；`check.py:298-299` 截断流切点 | `python check.py` → `EXIT=0` / `OK padmerge`（任一编号错误或漏抛都会 `FAIL 致命畸形帧 ...` 并 exit 1）；扩展畸形脚本全过：`malformed done, fails= 0`，且致命/跳过之后的新 `accumulate` 调用结果正确（`RECOVERY` 用例 frames=2、sum=2.5） |

## 约定核对

- 只使用 Python 标准库：`core/core.py` 仅 `import math`（`memoryview`/`bytearray`/`ValueError` 均为内置）；无第三方依赖。
- 验收命令（仓库约定）：`cd q25_padmerge && python check.py`；本机 `python` 为 CPython 3.12.16（uv 安装），`~/.local/bin/python3.12` 同一解释器。两次完整运行均 `EXIT=0` 并打印 `OK padmerge`（运行 1 日志 `/tmp/padwork/check_final1.log`，运行 2 `~/.local/bin/python3.12 check.py` 耗时 0.729s，日志 `/tmp/padwork/check_final2.log`）。
- 指标只认 `check.py` 与 `bench.py` 原始输出；上表 C5/C6 的附加数字由
  `check.py` 自带的 `peak_of / best_pair / per_unit_pair` 函数在同一解释器下
  现场测得（命令见附录 B），未修改任何检查脚本。

## 附录 A：`python check.py` 成功运行的原始尾部输出（运行 2，python3.12）

```text
case=dense bytes=3264 frames=12 valid=768 masked=0 staging=512 ms=0.040 sum=70.488282211357728
case=sparse bytes=2520 frames=12 valid=288 masked=864 staging=512 ms=0.142 sum=-5.7803487777709961
case=half bytes=1490 frames=10 valid=640 masked=640 staging=512 ms=0.127 sum=2.4609375
case=alt bytes=3260 frames=10 valid=310 masked=460 staging=512 ms=0.092 sum=-7.2539978575659916
case=none bytes=1236 frames=6 valid=0 masked=288 staging=512 ms=0.039 sum=0
case=tail bytes=2210 frames=10 valid=170 masked=840 staging=512 ms=0.135 sum=14.322402954101562
case=garbage bytes=1201 frames=8 valid=256 masked=256 staging=512 ms=0.066 sum=22.728381074965
bulk bytes=39625 valid=14336 valid_per_s=18517514
done
OK padmerge
```

进程退出码 `0`（`grep -E "FAIL|OK padmerge|Traceback"` 仅命中末行 `OK padmerge`）。
`bench.py` 单独运行的 bulk 行：`bulk bytes=39625 valid=14336 valid_per_s=19273324`（`done`）。

## 附录 B：用 check.py 自身计时/资源函数测得的 C5/C6 原始行

命令（在 `q25_padmerge/` 下，`~/.local/bin/python3.12 -` 执行内联脚本，
复用 `cases/core/witness/check`）：

```text
== C6 throughput ratio (check.best_pair reps=5, min-of-interleaved) ==
witness_min_ms=21.076 core_min_ms=0.795 ratio=26.52 threshold=20
== C6 scale-up per-byte cost (8 vs 80 frames of mid, reps=11) ==
small_bytes=16960 big_bytes=169600
per_byte_ns small=5.099 big=5.038 ratio_big/small=0.9882 limit=1.10
== C5 tracemalloc new peak per tier (check.peak_of methodology) ==
4KB blob_bytes=2520 tracemalloc_peak=2030 staging_peak=512 bytes_counter=2520 frames=12
1MB blob_bytes=1048576 tracemalloc_peak=3375 staging_peak=1296 bytes_counter=1048576 frames=494
4MB blob_bytes=4194304 tracemalloc_peak=2959 staging_peak=944 bytes_counter=4194304 frames=1978
```

## 附录 C：超出公开 check 的差分/压力自测（脚本在仓库外 `/tmp/padwork/`，不改动仓库）

- `exact_test2.py`：流式精确求和 vs `Fraction`/`math.fsum`，约 1.3 万组
  随机/对抗序列（同尺度、1e20~5e-324 混排、抵消、次正规、逆序大尺度）：
  `max plist len seen: 16 FAILS: 0`。
- `stress.py`：60 种子 × 15 语料 × 6 切分（对 `check.exact`，部分对 witness）、
  4000 组随机版本/桶长(含非整字节)/掩码/尺度帧 × 随机切点、11 类畸形整段与
  逐字节、3 档 4MB 非全有效内存、8 线程 ×5 轮并发：
  `TOTAL FAILS: 0`（日志 `/tmp/padwork/stress2.log`）。
