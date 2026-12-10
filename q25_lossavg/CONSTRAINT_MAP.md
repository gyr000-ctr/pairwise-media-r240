# 约束核对表：q25_lossavg

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

本文件由实现会话据实填写；`check.py` / `cases.py` / `witness.py` / `bench.py` 均未修改
（`git diff --stat` 对这四个文件无输出），唯一实现改动是 `core/core.py`。

环境：验收解释器必须是 CPython 3.12（`python` 与 `~/.local/bin/python3.12` 均指向
uv 安装的 cpython-3.12.16）。`witness.py` 是 3.12 的 marshal 字节码载荷，系统
`/usr/bin/python3`（3.14）导入会 SIGSEGV，不能用它跑验收。

验收主命令（本会话共跑 7 次，退出码全为 0，末行均为 `OK lossavg`）：

```bash
cd q25_lossavg && python check.py
# 末段原始输出（check.py 第八节会顺带执行 bench.main()）：
# case=cancel  bytes=68   frames=4  values=14   staging=0 ms=0.020 sum=10.0078125
# case=subnormal bytes=38 frames=3 values=9  staging=0 ms=0.010 sum=2.384185791015625e-07
# bulk bytes=37513 values=16384 values_per_s=25496222
# OK lossavg
```

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 三种取值宽度混排与整块/逐字节/帧头边界/随机 1000 组切分下六项输出一致 | 入口分发 `core/core.py:356`；单帧 walks `_iter_frames` `core/core.py:66`（零拷贝直解 `:126-162`，跨片组装复用 `pend` `:82-123`）；精确整数内核 `_accumulate_exact` `:187-265`；C-fsum 快速内核 `_accumulate_fast` `:293-342`；结果装配 `_finalize` `:173-184` | `check.py:206-216` 第一节：7 个语料 × whole/byte/edge/random(2,7,1000)，每组同时对 `check.exact`（Fraction 参照）与 `witness.accumulate`（只读字节码参照）`verify` | `python check.py` → 退出码 0、`OK lossavg`（本会话修复前后各连跑 3 次 + 首跑，共 7 次全过）。另：`python -I /tmp/la_rebuild/stress_extra.py 3000` → `DONE iters=3000 comparisons=38479 witness_checks=400 failures=0`，覆盖随机千组 × 7 种切分 + 生成器入口 |
| C2 | 短流穷举全部切点（版本、填充、计数、取值中间）结果一致 | 切点无关性由 `_iter_frames` 的任意切片重组保证：帧头不齐 `:133-139`、帧体不齐 `:153-159` 把当前帧前缀按缺口封顶拷入同一 `pend`；跨片帧 `:87-121` | `check.py:218-231` 第二节：`mix/13` 每 3 字节两切点（0..len）；`tiny/19` 对 `len(tiny)+1` 个位置做全部 (i,j) 三段穷举（tiny 流 30 字节，496 对） | `python check.py` → `OK lossavg`（穷举断言任一不符即 `FAIL 切点(...)` 并 `sys.exit(1)`）。扩展对拍中对 ≤48B 随机流穷举全部两段切点、≤24B 穷举全部三段切点，38479 项比较 0 失败 |
| C3 | 1e20 尺度混排、近零抵消、次正规与跨单精度上限累计与高精度参照相对误差 ≤1e-12 | 统一缩放 2^149 的逐位精确整数内核：int8 `sb<<142` `:203`；half 次正规 `frac<<125`（步长 2^-24）`:218`、half 正规 `(frac|0x400)<<(124+e)` `:220`；f32 次正规 `frac` `:239`、f32 正规 `(frac|0x800000)<<(e-1)` `:241`；全局整数求和后一次 `total_k / _SCALE` 正确舍入 `:176-177`，与 `float(Fraction(S,2^149))` 同结果 | `check.py:233-237` 第三节：scale/cancel/subnormal × whole/byte/edge，经 `both()` 同时比对 exact 与 witness，容差 `REL=1e-12`（`check.py:158`） | bench 原始行：`case=cancel ... sum=10.0078125`（1e16 对抵消 + int8 钳位 -127/128 后精确剩 1/128 的构造）；`case=subnormal ... sum=2.384185791015625e-07`（=2^-22，half 次正规步长修复 `<<125` 后的正确值；旧的 `<<124` 错误实现此处为 1.1920928955078125e-07，check 必 FAIL）；`OK lossavg` |
| C4 | 尾部残帧按前缀丢弃不报错；已消费字节数与帧计数自报一致 | 残帧前缀留在 `pend`，流结束后随生成器关闭丢弃，不抛错（`_iter_frames` 末尾 `info["peak"]=peak` `:164`）；字节计数 `_counted` `:57-63` 经 `info["bytes"]` 回传，`accumulate` 累计入 `_STATS` `:367`；`stats()` `:52-54` | `check.py:276-278` 截断 5 种 cut 对 `exact(good[:cut])`；`check.py:289-294` 三档资源档断言 `stats()["bytes"]==len(blob)`、`stats()["frames"]==got["frames"]` | `python -I /tmp/la_rebuild/metrics_final.py` 原始行：`MEM 4KB: input=2052 ... bytes_consumed=2052 frames=48 got_frames=48`；`MEM 1MB: input=1048576 ... bytes_consumed=1048576 frames=510 got_frames=510`；`MEM 4MB: input=4194304 ... bytes_consumed=4194304 frames=2042 got_frames=2042` |
| C5 | 4 KB / 1 MB / 4 MB 三档新增内存峰值与暂存峰值 ≤4 KB，暂存只留当前一帧 | 暂存为单个复用 `bytearray pend`（`core/core.py:74`），每次只按当前帧缺口 `extend`（`:90,:111,:135,:155`），完整帧产出后 `pend.clear()` 复用 `:122`；4MB 单块输入走零拷贝直解，不把整串拷进暂存；精确内核按 16 元素小批 `struct.unpack_from`（`_EXACT_BATCH=16` `:39`，`:200,:209,:230`），快速内核批 32（`:40`，`:305-306`），不物化取值列表；`tracemalloc` 口径峰值由 check 的 `peak_of` 测量 | `check.py:280-295`：`peak_of(lambda: core.accumulate([blob]))` 断言 `peak <= 4096`，`core.stats()["staging"] <= 4096` | `metrics_final.py`（同 `check.peak_of` 口径）原始行：`MEM 4KB: tracemalloc_new_peak=2974B (limit 4096) staging_peak=0B`；`MEM 1MB: ... peak=3582B staging_peak=1036B`（=1MB 被 2054B 帧长截断后的尾帧前缀）；`MEM 4MB: ... peak=1804B staging_peak=36B`（4194304 mod 2054 = 36）。check 内断言 7 次运行全部通过 |
| C6 | 吞吐 ≥ 只读参照的 20 倍，规模放大 10 倍每字节耗时涨幅 ≤10%；8 线程并发一致 | 性能来自：大列表（>1024B）走 C 层 `struct` 批解码 + `math.fsum`（`_accumulate_fast`），小流/生成器走无 Fraction 的整数内核；参照 witness 是逐元素 Fraction 的慢实现。并发安全：所有解析状态（`pend`/`acc`/`info`）均为调用内局部变量，模块级只有只读常量表与 `_STATS` 计数 | `check.py:297-307` `best_pair` 交错计时 min-of-5 断言 `ratio>=20`；`check.py:308-321` 8 帧 vs 80 帧（mid/22，10× 字节）`per_unit_pair` 断言涨幅 ≤10%；`check.py:323-350` 8 线程 Barrier 各跑 2 轮 edge 切分并复算 | `metrics_final.py` 原始行：`PERF bulk: ... witness_best=22.126ms core_best=0.646ms ratio=34.27x (need >=20)`；`SCALE: small=16432B t/byte=7.212ns ; big=164320B t/byte=7.133ns ; rise=-1.10% (need <=10%)`；`THREADS 8x3 edge-split consistency: OK`。check 自带阈值断言 7 次运行全过；`bench.py`：`bulk ... values_per_s=25496222` |
| C7 | 畸形逐类唯一编号，跳过型继续 / 致命型终止，之后入口仍可继续 | 致命码在帧头校验处直接 `raise ValueError(40001/40002/40003/40004)`：直解路径 `:129,:143,:147,:149`，跨片组装路径 `:100,:103,:105`（错误码与 `check.exact` 判定顺序一致：先版本、再帧头完整、再填充、再 cnt）；跳过型 40005（half 指数域 31 `:213`、f32 指数域 255 `:234`；快速内核用批 fsum 非有限判定 `:312-315`）与 40006（精确整数绝对值和 `fak > _LIMIT_K` `:254`；快速内核临界带由 `_f32_frame_abs_k` `:271-289` 精确终判 `:325-336`）整帧丢弃、`codes[4]`/`codes[5]` 计数后 `continue`；无跨调用解析状态，致命异常后新调用照常 | `check.py:239-275` 第四节：6 个致命用例（40001×2、40002×2、40003、40004）各跑整块与逐字节两种片段并断言 `ValueError.args[0]==code`；4 个跳过用例（40005×3、40006×1）断言 frames/skipped/编号；`check.py:272-275` 跳过帧后再喂好帧断言 `frames==2 skipped==1 sum==2.5` | `python check.py` → `OK lossavg`（任一编号/计数不符即 `FAIL 跳过型畸形帧 ...` 退出 1）。另加的回归探针：混合符号 `[1e35,-1e35,1e35,-1e35,2e30]` 大列表走快速内核时 exact 与 core 均为 `skipped=1 skip_codes=[0,0,0,0,0,1]`；阈值两侧 `[2.01e29]*5`（跳过）/`[1.99e29]*5`（提交）编号与 exact 一致 |

## 本会话相对前序草稿的一处正确性加固（如实记录）

从历史会话记录复原的初版终稿中，快速内核的 `_f32_frame_abs_k` 误按符号位累加
（`fak += kx if 正 else -kx`），算的是带符号净值而非绝对值和：当 >1024B 列表走
快速内核且某 f32 帧含 ±1e30 量级抵消取值时，40006 终判可能把抵消后的小净值与
正界比较，导致应整帧跳过的畸形帧被提交。公开 `check.py` 的 40006 用例是全正
`[1e35]*8` 且小列表走精确内核，故公开验收不受影响；本会话的 3000 组随机对拍
（`/tmp/la_rebuild/stress_extra.py`，含混合符号大尺度帧）立即暴露了它。
已修复为直接累加绝对值缩放整数（`core/core.py:278-289`），并把快速内核的 40006
终判带从 `fa > 1e30` 放宽到 `fa > 1e29` 且对 w==4 一律以精确整数比较为权威
（`core/core.py:325-336`）；常规性能/资源语料 `fa` 仅约 1e3 量级，不触发额外扫描，
修复后 `check.py` 连跑 3 次仍全部 `OK lossavg`，38479 项扩展对拍 0 失败。

## 约定

- 只允许使用 Python 标准库；不允许引入第三方依赖（实现仅 `import math`、`import struct`）。
- 验收命令：`cd q25_lossavg && python check.py`（桩必须失败、参考实现必须通过）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。
- 辅助脚本（仓库外，不影响验收）：`/tmp/la_rebuild/stress_extra.py`（扩展对拍）、
  `/tmp/la_rebuild/metrics_final.py`（内存/倍数/缩放/线程指标）、
  `/tmp/la_rebuild/replay_final.py`（从会话转录复原初版终稿的回放脚本）。
