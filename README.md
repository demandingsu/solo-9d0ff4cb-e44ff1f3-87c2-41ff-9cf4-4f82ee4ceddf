# 陶壶配盖 API（FastAPI + SQLite）

师傅烧制陶壶后，需要给每个壶身（壶体）配一个口径合适的盖。本服务按**批次**
保存壶身与盖的件号、口径，自动计算余件最多能配多少套，并登记师傅的试配结果。

## 业务规则

1. **录入**：每个壶身登记可接受的盖口径范围 `[min_caliber, max_caliber]`；
   每个盖登记实测口径 `caliber`，件号批次内唯一。
2. **配盖查询**：壶身与盖构成二分图，盖口径落在壶身接受范围内就连边；
   用 **Kuhn 增广路算法求二分图最大匹配**，得到余件能配出的**最多套数**
   和一种达到该套数的配对（`GET /batches/{batch_no}/matching`）。
3. **试配登记**（师傅任选一对尚未成套、口径相合且未被排除的壶身和盖）：
   - **试不合 `fit_ok=false`**：排除这一对（写入 `exclusions`），
     两件仍为余件，可各自另配；
   - **试合 `fit_ok=true`**：先锁定这一对，对剩余余件重新求最大匹配，
     **仅当 `1 + 剩余最大匹配 == 原最大套数`**（即该对属于某个最优匹配）
     才登记成套；否则拒绝，两件保持余件。
4. **拒绝与原记录保留**：已成套、已排除、口径不合、成套会降低最大套数等
   情况一律返回 `409` 并说明 `reason_code` 与中文原因；拒绝只写一条
   `rejected` 审计流水，**不改动任何壶身/盖状态、不递增状态版本**。
5. **旧单 / 并发回报**：所有判定都在写事务内基于**最新已入账状态**重新计算；
   请求可携带 `expected_version`，与当前 `state_version` 不一致时回执标记
   `version_stale=true`，但仍按最新状态决定接受或拒绝。写操作由进程锁 +
   SQLite `BEGIN IMMEDIATE` 写锁串行化。
6. **成套件报损**（抽检发现裂纹）：师傅填该件**曾经配成成套**的试配回执号，
   选择报损壶身或盖。服务端按回执定位实物：
   - 该件当前仍有搭档：**拆开当前这套**，搭档退回余件，报损件标记 `scrapped`；
   - 该件已是余件：直接报损；
   - 报损与退回在**同一事务**内一并入账，任一失败整笔回滚；
   - 回执列出退回的搭档件号；没有搭档时 `returned_piece=null` 并在
     `set_was_broken=false` 中说明；
   - **幂等**：用另一张成套回执再报损同一件，返回 `409 DUPLICATE_SCRAP` 并
     附首次报损的完整回执（`duplicate=true`），状态不再变化；
   - 报损件仍可在壶身/盖清单查询并标明 `scrapped` 状态，配盖建议自动跳过；
     报损后再试配该件返回 `409 BODY_SCRAPPED` / `LID_SCRAPPED`；
   - 试配先登记新成套的，报损按最新状态拆开的是**新配对**；原试配流水仍
     原样显示当时配成的两件。

## 启动

### Docker Compose（推荐）

```bash
docker compose up --build
# 打开演示页
open http://localhost:8000/docs   # Linux: xdg-open http://localhost:8000/docs
```

SQLite 数据保存在命名卷 `teapot-data`（容器内 `/data/teapot.db`）。

### 本地直接运行

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
TEAPOT_DB=data/teapot.db uvicorn app.main:app --reload
```

## /docs 演示流程

Swagger UI（`/docs`）可直接调用全部接口，或运行脚本：

```bash
bash scripts/demo.sh
```

典型顺序：

| 步骤 | 接口 | 说明 |
| --- | --- | --- |
| 1 | `POST /batches` | 建批 |
| 2 | `POST /batches/{b}/bodies` | 录壶身（件号、口径范围） |
| 3 | `POST /batches/{b}/lids` | 录盖（件号、实测口径） |
| 4 | `GET /batches/{b}/matching` | 查最多套数与最优配对、当前版本 |
| 5 | `POST /batches/{b}/attempts` | 登记试合/试不合（可带 `expected_version`） |
| 6 | `GET /batches/{b}/attempts` | 回报流水（含拒绝记录与原因） |
| 7 | `GET /batches/{b}/exclusions` | 已排除配对清单 |
| 8 | `POST /batches/{b}/scraps` | 按成套回执号报损壶身/盖，搭档自动退回余件 |
| 9 | `GET /batches/{b}/scraps` | 报损回执流水（含退回件号、拆套回执号） |

### 试配请求示例

```json
POST /batches/demo/attempts
{
  "body_piece_no": "B2",
  "lid_piece_no": "L1",
  "fit_ok": true,
  "expected_version": 3
}
```

拒绝响应示例（HTTP 409，`receipt` 为已入账的审计回执，原记录保持不变）：

```json
{
  "detail": "拒绝成套：锁定该对后最多只能配 2 套，少于当前余件最多套数 3 套……",
  "reason_code": "WOULD_REDUCE_MAX_SETS",
  "state_version": 2,
  "receipt": { "id": 2, "outcome": "rejected", "observed_version": 2, ... }
}
```

拒绝原因码：`BODY_ALREADY_MATCHED` / `LID_ALREADY_MATCHED` /
`CALIBER_MISMATCH` / `PAIR_EXCLUDED` / `WOULD_REDUCE_MAX_SETS` /
`BODY_SCRAPPED` / `LID_SCRAPPED` / `PIECE_EXISTS` / `BATCH_EXISTS` /
`INVALID_CALIBER_RANGE`。

### 报损请求与回执示例

```json
POST /batches/demo/scraps
{
  "reference_attempt_id": 7,
  "piece_kind": "lid"
}
```

成功响应（HTTP 200，拆套并把搭档退回余件）：

```json
{
  "id": 1,
  "batch_no": "demo",
  "piece_kind": "lid",
  "piece_no": "L1",
  "reference_attempt_id": 7,
  "reference_body_piece_no": "B2",
  "reference_lid_piece_no": "L1",
  "set_was_broken": true,
  "broken_set_attempt_id": 7,
  "returned_piece": { "piece_kind": "body", "piece_no": "B2" },
  "state_version": 5,
  "duplicate": false,
  "created_at": "2026-11-30 06:00:00"
}
```

报损时该件已是余件（没有搭档）：`set_was_broken=false`、
`broken_set_attempt_id=null`、`returned_piece=null`。

重复报损响应（HTTP 409，附首次处置回执，状态不再变化）：

```json
{
  "detail": "盖 'L1' 已在报损回执 1 中处置，重复报损不再入账，仅返回首次处置结果",
  "reason_code": "DUPLICATE_SCRAP",
  "state_version": 5,
  "scrap_receipt": { "id": 1, "duplicate": true, "returned_piece": { "...": "..." } }
}
```

报损原因码：`DUPLICATE_SCRAP`（重复报损）/ `RECEIPT_NOT_MATCHED`
（回执存在但不是成套回执，409）；回执号或批次不存在返回 404。

## 数据模型（SQLite）

- `batches`：批次，含单调递增的 `state_version`（成套/排除/报损成功才 +1）
- `bodies` / `lids`：壶身与盖，含 `status`（`active` / `scrapped`）与
  `scrap_id`（报损回执号）；旧库启动时自动 `ALTER TABLE` 补列
- `exclusions`：试不合排除的壶身-盖对（唯一约束防重复）
- `matched_sets`：已登记成套（壶身、盖各有唯一约束，保证一件只能成套一次）；
  报损拆套时删除当前行，历史配对仍可在 `attempts` 流水中查到
- `attempts`：全部试配回报流水，含 `outcome`、拒绝原因、新旧版本对照
- `scrap_records`：报损回执，记录参考回执、报损件、是否拆套、被拆套的回执号、
  退回余件的搭档件号与入账版本

## 测试

```bash
pip install pytest
python -m pytest tests/ -v
```

- `tests/test_matching.py`：最大匹配、排除边、成套可行性判定、报损件跳过等算法单测；
- `tests/test_api.py`：录入/查询、试合试不合规则、拒绝保留原记录、
  旧单版本标记、并发回报串行化、端到端全流程共 13 个 API 测试；
- `tests/test_scrap.py`：拆套退回、余件直报、重复报损幂等、报损件状态与
  试配拒收、新配对拆套、历史流水保留、非法回执、并发报损/试配等 13 个 API 测试。
