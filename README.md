# 巡演座位分区对比

巡演团队的三人声场联调组的纯后端工作流。卸车后按座区登记语音清晰度，前沿、中场、后沿和侧楼层各有缺席测点。原表以任意基准区比较，基线一换差值命名就错，房间衰减对后区的作用又被主效应掩盖。交接 Helmert 座区对比、混响交互项、各区与前序座区的平均差和稀疏测点复核名单。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            巡演座位分区对比的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围、计算参数与校准版本枚举
│   │   │   ├── algorithm.py   Helmert 对比编码与逐区交付字段编排
│   │   │   ├── calibration.py 三版混响斜率校准、单区误差线、交付判定与版本注册表
│   │   │   ├── decision.py    交接门槛、单区交付清单和复核原因
│   │   │   └── fixture.py     生成演示数据与“下一站稀疏批次”合成观测
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务、审核和校准版本记录
│   │   ├── routes/            提供登录、数据集导入、任务查询、结果审核和校准换版接口
│   │   ├── schemas/           校验数据集、计算任务和校准换版的请求字段
│   │   └── services/          处理数据导入、执行计算、校准换版，并导出审核通过的结果
│   ├── tests/                 校准行为与 HTTP 契约的 pytest 验收用例（纯领域，无需数据库）
│   ├── handoff/               交接脚本产出的 JSON 校准报告样例
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18276/healthz
curl --fail http://127.0.0.1:18276/api/workflow
```

直接访问 API 使用端口 19276，通过网关使用 18276，PostgreSQL 映射至 17776。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `tour-venue-speech-v25.csv`（180 行完整批）与 `tour-venue-next-stop-sparse.csv`（114 行下一站稀疏批）的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-theater-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/seat-speech-probes` 定位 `tour-venue-speech-v25.csv`（完整演示批）或 `tour-venue-next-stop-sparse.csv`（下一站：后区测点充足、侧楼层仅 4 个散点）。自有批次通过 `POST /api/seat-speech-probes` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。默认 `calibration_version=pooled_rear_slope`（选定交接版）。重复请求复用 `Idempotency-Key`，重放返回同一运行，不新增运行或有效版本。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。报告的 `handoff.zone_delivery` 给出逐区交付结论，`handoff.review_zones`/`zone_checklist` 列出未达标座区及原因，`handoff.review_ids` 列出待复核观测行。
5. 审核员检查 Helmert 对比编码指标 `supported_zone_share`。原门槛为 ≥ 0.8（要求四区都达到 `minimum_zone_size`）；新的单区误差线闸允许“核心座区全部达标、未达标区已入清单”的交接包获批（`zone_delivery.handoff_ready`，默认至少 3 区交付）。低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付；`release/seating-contrasts?mode=review` 只取复核行，`group_totals` 按座区给数量与复核数，`calibration.zone_calibration` 带每区斜率、误差线和交付判定。

校准版本管理（分析员）：

- `GET /api/calibration/versions`、`GET /api/calibration/state` 查看四个版本与当前指针。
- `POST /api/calibration/switch`（analyst）可带 `dataset_id` 先试算候选版：试算失败返回 422 并写 `calibration_version_switches(ok=false)`，**活动指针保留旧版本**；成功才事务切换并记录交付/复核区摘要。同版本重复切换记为 `already_active` 空操作。
- `GET /api/calibration/switches`（reviewer）查看换版台账。
- 不依赖服务也可直接跑交接脚本：`python scripts/calibration_handoff.py --built-in next-stop --out handoff/next-stop-calibration.json`，或 `--csv 批次.csv --version unified_common_slope|separate_zone_slopes|pooled_rear_slope|legacy_helmert_ridge`。

## 校准版本与单区误差线

下一站交接的矛盾是偏差-方差权衡：

| 版本 slug | 做法 | 后区随混响变陡 | 少量散点 |
|---|---|---|---|
| `unified_common_slope` | 四区共用一条精度加权公共衰减斜率 | 被抹平（偏差恒为 0） | 最稳 |
| `separate_zone_slopes` | 每区独立 OLS 斜率 | 完整保留 | 点少时斜率方差大，会估出夸张差值 |
| `pooled_rear_slope`（**选定**） | 公共斜率 + 各区按信息量部分池化：`s_z = s_common + κ_z(s_z^OLS - s_common)`，`κ_z = τ²/(τ²+SE(s_z)²)` | 测点充足的后区 κ≈0.8–1，差异方向与量级保留 | 散点区 SE 大、κ≈0.1–0.4，偏差被收缩，数学上 `|收缩偏差| ≤ |原始偏差|`，不可能被放大 |
| `legacy_helmert_ridge` | 原仓库 Helmert×decay 全交互 Ridge(α=0.25) | 保留（全局正则） | 正则不按区信息量自适应，散点斜率仍偏野 |

池化先验方差 `τ²` 只从“斜率标准误不大于 `slope_prior_sd` 且点数达 `minimum_zone_size`”的信息核心做矩估计，并以 `slope_prior_sd²` 为下界，避免稀疏野值反过来抬高先验。每区输出基准衰减点（批次中位数）处交付差值的 95% t 误差半宽；座区 `delivered=true` 当且仅当：有观测、点数 ≥ `minimum_zone_size`、衰减跨度可识别、`delivery_error_bar_db ≤ max_zone_error_db`。未达标原因码：`no_observations`、`insufficient_points`、`decay_spread_insufficient`、`error_bar_exceeds_limit`、`statistic_non_finite`，均附中文说明。

内置 `tour-venue-next-stop-sparse.csv`（固定种子 17，114 行）的交接结论：`front/center/rear` 交付（误差半宽 0.19/0.28/0.27 dB）；后区斜率偏差 −0.501→池化 −0.405 dB/s（保留率 0.81，`difference_preserved=true`）；`balcony` 仅 4 个散点，独立斜率 −4.39 dB/s 被收缩到 −2.35（公共斜率 −2.02），因 `insufficient_points` 进入复核清单。该批 `supported_zone_share=0.75`，但单区闸 `handoff_ready=true`，后区可先交接、侧楼层补测后再交付。

验收测试在 `backend/tests/test_calibration.py`（13 项，含三版对比、误差线闸、换版失败保旧、重跑幂等和 HTTP 契约），用 `/opt/solo2611/python/bin/python -m pytest tests/ -q` 运行。

登录请求样例

```bash
curl --fail http://127.0.0.1:18276/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-theater-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/seating-contrasts` 发布巡演座位分区对比的交接结果，主字段为 `zone_mean_gap_db`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。可通过 `fields=id,zone_mean_gap_db` 选择交付字段。
按 `seat_zone` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `seat_zone` | 类别字符串 |
| `decay_s` | 0.1–8 |
| `clarity_db` | -30–40 |

调优字段为 `minimum_zone_size`，以及校准相关的 `calibration_version`（默认 `pooled_rear_slope`）、`error_bar_confidence`（默认 0.95）、`max_zone_error_db`（默认 1.0）、`slope_prior_sd`（默认 0.5 dB/s）、`min_delivered_zones`（默认 3）。可查阅 `backend/src/domain/algorithm.py`、`backend/src/domain/calibration.py` 中的拟合、误差线、交付判定和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数；`migrations/003_calibration_versions.sql` 保存活动校准版本与换版台账。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法（含 `calibration.py` 的池化校准与版本注册表）、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询；`routes/calibration.py` 提供版本目录与原子换版。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列、租约、校准版本指针与换版台账，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束（`003_calibration_versions.sql` 为校准版本表）。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。
- `backend/tests/test_calibration.py` 是校准验收测试；`backend/scripts/calibration_handoff.py` 可脱离服务生成交接报告。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
