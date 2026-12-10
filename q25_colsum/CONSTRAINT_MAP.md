# 约束核对表：q25_colsum

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 单列 / 多列 / 四种取值宽度混排 / 含跳过列的结果与现状实现逐项一致 | `src/lib.rs:332` `scan` 主循环（`width_of` 分派，各宽度独立复位）；`walk` 逐列解析 | `tests/spec.rs:single_and_multi_column`、`widths_reset_per_column`、`large_and_skewed_columns`、`skip_columns_and_continue`、`golden_reference_block` | 见下方「运行输出 · C1」 |
| C2 | 同一份块上比现状实现快 20 倍以上 | `src/lib.rs:332` 流式累加（无 `Vec`、无 `format!/parse`） | `tests/spec.rs:speedup_over_baseline` | `colsum ratio=62.34x ... base_ms=26.223 scan_ms=0.421` |
| C3 | 单次调用堆分配次数为 0、分配峰值 0 字节，且不随行数增长 | `src/lib.rs:332` 仅借用 `data` 与 `out`，无临时容器 | `tests/spec.rs:zero_heap_allocation`、`size_matrix` | `4KB ... allocs=0 peak=0` / `1MB ... allocs=0 peak=0` / `4MB ... allocs=0 peak=0` |
| C4 | 整型列合计与 128 位整数精确参照相对误差 ≤1e-12；双精度列病态取值同上 | `src/lib.rs:332` 整型走 `i128` 精确累加、双精度走 Neumaier（`kahan`） | `tests/spec.rs:precision_on_pathological_columns`；另附独立 Python `math.fsum` 参照（见「运行输出 · C4」） | `huge_col_sum=1.00000000000000005e300`（fsum 同值，rel=0）；`mixed_col_sum=2.35754000000000000e11`（fsum 同值，rel=0） |
| C5 | 头部过短 / 字段越界 / 长度不符 / 校验值不符 / 输出缓冲过小各返回唯一编号，不 panic | `src/lib.rs:97` `Code` 固定编号、`header`(167) 与 `walk`(201) 校验 | `tests/spec.rs:error_codes_are_fixed_numbers` | 见下方「运行输出 · C5」 |
| C6 | 未知列类型与非有限取值整列跳过并计数，之后仍可继续 | `src/lib.rs:332` `w==0` 与 `!v.is_finite()` 两支各 `skipped += 1` 后 `return Ok(())` | `tests/spec.rs:skip_columns_and_continue` | `r.skipped==3`、`r.cols==1`、`r.total≈100.0`，坏块后同入口仍可复用 |
| C7 | 8 线程并发结果与单线程一致 | `src/lib.rs:332` 纯函数、无共享可变状态 | `tests/spec.rs:concurrent_matches_single` | 8 线程 × 2 复用均为 `test result: ok` |

## 运行输出（原始行）

验收命令：`cd q25_colsum && cargo test --release --offline -q -- --nocapture`

### C1 / C3 / 规模矩阵
```
4KB bytes=5158 rows=1024 rate=572.067 Mrow/s allocs=0 peak=0
1MB bytes=1310758 rows=262144 rate=635.434 Mrow/s allocs=0 peak=0
4MB bytes=5242918 rows=1048576 rate=645.397 Mrow/s allocs=0 peak=0
test result: ok. 11 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.16s
```

### C2（`cargo run --release --offline --bin bench`）
```
colsum bytes=1572908 rows=262144 cols=2 base_ms=26.223 scan_ms=0.421 Mrow_per_s=623.183
colsum ratio=62.34x peak_extra=0 B allocs=0 total=4.91784200000000000e6 base_total=4.91784200000000000e6
```

### 规模放大每字节耗时（独立验证，`/tmp` 外部程序，未改动仓库脚本）
```
scale rows=1024 bytes=5158 ns/byte=0.3121 growth_vs_prev=+0.00%
scale rows=10240 bytes=51238 ns/byte=0.3070 growth_vs_prev=-1.65%
scale rows=102400 bytes=512038 ns/byte=0.3067 growth_vs_prev=-0.10%
scale rows=1048576 bytes=5242918 ns/byte=0.3088 growth_vs_prev=+0.70%
per_byte_growth_ok=true
```

### C4（`math.fsum` 独立参照，rel = |got-ref|/|ref|）
```
huge_col_sum=1.00000000000000005e300   fsum=1.00000000000000005e300   rel=0.0
mixed_col_sum=2.35754000000000000e11   fsum=2.35754000000000000e11   rel=0.0
adv_col_sum=1.00000000000000000e5      （1e16/1/-1e16 交错 30 万项，朴素累加会丢 1e5）
```
整型列（C4 前半）：`precision_on_pathological_columns` 用 262144 项接近 32 位上限的随机
取值，与 `i128` 精确参照相对误差 ≤1e-12 通过（`test result: ok`）。

### C5（`error_codes_are_fixed_numbers` 断言）
`[]`/23 字节 → 40001；标志、保留字段、列数为 0、列数 >4096、行数 >1048576 → 40002；
列内长度不足、整块多 1 字节 → 40003；头部校验值翻位 → 40004；输出缓冲 1 < 2 列 → 40005；
未知类型、NaN/∞ → 40006/40007 仅作计数口径（不入 `Err`），坏块后同入口仍可用。

## 约定

- 只允许使用标准库，不引入第三方 crate，离线构建。
- 验收命令：`cd q25_colsum && cargo test --release --offline -q`。
- 指标只认测试与 `bench` 打印的原始输出，不接受口头结论。
