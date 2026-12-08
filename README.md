# 古树名木保护管理系统

古树保护工程师、巡护技师和养护专员共同管理古树名木保护信息，记录生长监测数据，制定养护方案后按规程编制保护档案。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 古树登记 | `tree_register` | 古树档案 | 古树编号、树种名称、树龄估算 |
| 生长监测 | `growth_monitor` | 监测记录 | 监测编号、古树编号、新梢长度 |
| 土壤检测 | `soil_test` | 检测记录 | 检测编号、古树编号、有机质含量 |
| 养护方案 | `conserve_plan` | 养护方案 | 方案编号、古树编号、养护类型 |
| 病虫害防治 | `pest_control` | 防治记录 | 防治编号、古树编号、害虫种类 |
| 空洞探测 | `cavity_detect` | 探测记录 | 探测编号、古树编号、探测方法 |
| 修剪记录 | `pruning_record` | 修剪记录 | 修剪编号、古树编号、修剪部位 |
| 支撑加固 | `support_install` | 加固记录 | 加固编号、古树编号、支撑类型 |
| 根系保护 | `root_protect` | 保护记录 | 记录编号、古树编号、根系裸露 |
| 树干测量 | `trunk_measure` | 测量记录 | 测量编号、古树编号、胸径CM |
| 叶片分析 | `leaf_analysis` | 分析记录 | 分析编号、古树编号、叶片含氮 |
| 灌溉记录 | `irrigation_log` | 灌溉记录 | 灌溉编号、古树编号、灌溉方式 |
| 铭牌管理 | `heritage_sign` | 铭牌档案 | 铭牌编号、古树编号、铭牌材质 |
| 光照条件 | `light_condition` | 光照记录 | 记录编号、古树编号、光照强度 |
| 风险评估 | `risk_assess` | 评估记录 | 评估编号、古树编号、倒伏风险 |
| 施肥方案 | `fertilizer_plan` | 施肥记录 | 施肥编号、古树编号、肥料类型 |
| 周边环境 | `surround_env` | 环境记录 | 记录编号、古树编号、硬化面积 |
| 繁殖培育 | `propagation` | 繁殖记录 | 繁殖编号、母树编号、繁殖方式 |
| 应急救护 | `emergency_rescue` | 救护记录 | 救护编号、古树编号、受灾类型 |
| 保护档案 | `archive_report` | 档案记录 | 档案编号、古树编号、档案类型 |

## 铭牌换号迁移与扫码查验（001-东 → TAG-88 场景）

`backend/app/services/plaque_migration.py` 在同一个 SQLite 库中以独立表承载铭牌旧编号迁移域，
把旧格式的单一 `铭牌编号` 迁移为**新格式身份**（`plaque_identities.current_code` 当前编号
+ `plaque_aliases` 旧牌别名及时间范围），并配套换号映射凭据核验、扫码/申领查验凭据、
权限冲突裁决与可续跑迁移作业。前端控制台路由：`/plaque-migration`
（`frontend/src/views/PlaqueMigrationView.vue`）。

固定场景：A 树 `TREE-0001` 东侧安装点 `INST-TREE-0001-EAST`，旧牌 `001-东` 于
`2026-11-20 11:00` 换成 `TAG-88`（凭据 `PMC-20261120-001`，HMAC-SHA256 证明）；
同号 `001-东` 2008–2019 年曾用于另一树 `TREE-0006`，两段时间范围都保留在
`plaque_code_usages`，后写只追加不覆盖。

主要接口（kebab 与 snake 两套路径别名均可用）：

| 接口 | 作用 |
| --- | --- |
| `POST /api/plaque-migration/start` | 启动分阶段迁移，`stop_after=fetch_original` 表示取到旧牌原值后停住 |
| `POST /api/plaque-migration/bootstrap` | 幂等执行场景首段：迁移 `001-东` 并停在原值检查点 |
| `POST /api/plaque-migration/jobs/{id}/resume` | 从检查点续跑；已完成作业幂等重放，不改查验凭据 |
| `POST /api/plaque-migration/restart` | 重启/续跑规范场景作业，返回刷新后的两个在用信息 |
| `GET  /api/plaque-migration/overview` | 作业、计数与在用快照 |
| `GET  /api/plaque/codes/{code}` | 旧码/新码全部原事实：时间区间、历史登记、映射、新格式身份、旧值快照 |
| `GET  /api/plaque/codes/{code}/processability?at=...` | 查询某编号在指定时刻是否仍可办理（扫描当时审计） |
| `GET  /api/plaque/claimable?code=` | 未开始者核对现在实际可领的查验项与持有状态 |
| `POST /api/plaque/scans` | 巡护员扫旧号取得复核权限凭据（`SCN-*`） |
| `POST /api/plaque/claims` | 从铭牌列表领取查验项（旧牌现场核查 / 新号查验），同安装点在办项触发权限冲突 |
| `GET  /api/plaque/claims/{id}/continuity` | 铭牌管理侧查询古树登记回传的延续结论 |
| `POST /api/tree_register/plaque-mapping/verify` | 古树登记用映射凭据做实际核验（重算 HMAC、核对持久化映射与现场安装），可带 `claim_id` 一并裁决并回传 |
| `POST /api/tree_register/plaque-mapping/adjudicate` | 核对同一安装点全部在办查验，给出谁能继续办理 |
| `POST /api/plaque/integrity-check` | 唯一有效在用编号↔现场安装、历史区间不可覆盖等完整性检查 |
| `POST /api/heritage_sign/{id}/actions`、`POST /api/tree_register/{id}/actions` | 通用动作入口同样支持 `扫描旧号/申领查验/续跑迁移/核对换号映射凭据/核对谁能继续办理` 等中文动作（上下文经 `ActionPayload` 扩展字段传入） |

验收：

```bash
cd backend
.venv/bin/python -m pytest tests/test_plaque_migration.py -q   # 场景测试
.venv/bin/python scripts/plaque_scenario.py --temp            # 40 项叙述断言的端到端脚本
.venv/bin/python scripts/plaque_scenario.py                    # 写入 runtime 库并演示完整情节
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
