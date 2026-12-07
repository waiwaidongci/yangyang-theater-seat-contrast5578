# 下一站校准交接说明（后区急交接 · 侧楼层散点）

- 交接时间：2026-12-07 班次
- 选定校准版本：`pooled_rear_slope`（信息加权部分池化，版本目录中标记 `chosen=true`）
- 对应批次：`tour-venue-next-stop-sparse.csv`（固定种子 17，114 行；前/中/后/侧楼层 = 42/38/30/4）
- 机器可读报告：`next-stop-calibration.json`（含逐区统计、误差线、交付判定与复核清单）

## 为什么选这一版

- `unified_common_slope`（统一混响斜率）最稳，但四区共用一条斜率，后区“随混响变陡”的偏差被强制为 0，差异被抹平。
- `separate_zone_slopes`（后区/各区独立斜率）保留差异，但侧楼层只有 4 个散点时，其单区斜率标准误很大（本例 OLS 斜率 −4.39 dB/s，明显偏离约 −2.85 的生成真值），会把差值估夸张。
- 选定版对每个区做 `s_z = s_common + κ_z·(s_z^OLS − s_common)` 的部分池化，`κ_z = τ²/(τ² + SE(s_z)²)`：
  - 后区 30 点、斜率信息充分，`κ≈0.81`，真实变陡差异保留：偏差 −0.501 → −0.405 dB/s（保留率 0.81，符号为负即更陡，`difference_preserved=true`）。
  - 侧楼层 4 个散点信息量极小，`κ≈0.14`，夸张的 −4.39 被收缩到 −2.35（公共斜率 −2.02）；池化偏差在数学上不超过原始偏差，散点无法放大差异。
  - 先验异质性 `τ²` 只从信息核心区估计并以 `slope_prior_sd²=0.25` 为下界，稀疏野值不能反过来抬高收缩先验。

## 交付结论（单区 95% 误差线，门槛 `max_zone_error_db=1.0`，`minimum_zone_size=8`）

| 座区 | 点数 | 采用斜率 dB/s | 与前序平均差 dB | 误差半宽 dB | 结论 |
|---|---:|---:|---:|---:|---|
| front 前沿 | 42 | −1.60 | 0.000（锚区） | 0.193 | ✅ 交付 |
| center 中场 | 38 | −1.96 | −3.258 | 0.279 | ✅ 交付 |
| rear 后区 | 30 | −2.43 | −4.830 | 0.267 | ✅ 交付（变陡差异保留） |
| balcony 侧楼层 | 4 | −2.35（收缩后） | −6.645 | 0.636 | ❌ 不交付 |

## 复核清单

1. **balcony（侧楼层）** — 原因码 `insufficient_points`：测点数量 4 < 最小样本数 8，散点不足以稳定估计座区差值。处置：下一站开场后补测侧楼层（建议至少 8 个、覆盖 0.7–2.3 s 混响范围的测点），重跑同一批次导入即可；重跑使用新的 `Idempotency-Key` 生成新运行，校准版本与参数不变。
   - 其余区若出现 `error_bar_exceeds_limit` / `decay_spread_insufficient` / `no_observations`，会以同样结构进入 `handoff.zone_checklist` 与 `mode=review` 发布视图，并附中文原因。

## 版本与重跑安全语义

- 每个运行的报告固化 `calibration.version`、`calibration.spec_hash`（版本+行+参数的 SHA-256）与完整参数；历史运行不受后续换版影响（旧版本结果始终保留在 runs 报告中）。
- `POST /api/calibration/switch` 对候选版本先在可选 `dataset_id` 上试算；失败返回 422 并记录 `calibration_version_switches(ok=false)`，活动指针不变（已用“未知座区批次”实测：切到 pooled 失败后指针仍为 unified）。
- 同 `Idempotency-Key` 重放返回同一运行（已实测提交后、完成后重放均为同一 run id）；领域注册表的内容哈希台账对相同 `(版本, 批次, 参数)` 复用同一 edition，`created=false`，重跑不新增有效版本。
- 审核闸门：旧 `supported_zone_share≥0.8` 仍保留；本例为 0.75（仅 3/4 区满 8 点），但 `zone_delivery.handoff_ready=true`（3 个核心区过误差线），审核员可在注明“侧楼层补测”后 approve；若把 `max_zone_error_db` 收紧到 0.2 导致核心区也不过线，则 approve 返回 409 `gate_not_met`（已实测）。

## 复现

```bash
cd backend
/opt/solo2611/python/bin/python scripts/calibration_handoff.py --built-in next-stop \
  --out handoff/next-stop-calibration.json
/opt/solo2611/python/bin/python -m pytest tests/ -q
```

全链路（真实 PostgreSQL 15 + ASGI）41 项检查通过：迁移 001–003、双批次播种、登录、幂等提交、worker 计算、审核放行/拦截、release/CSV/分组视图、换版成功/失败保旧/台账/角色权限。
