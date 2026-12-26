# HANDOFF.md — Door Kickers 2 AI Commander

> 更新日期：2026-12-26 | 当前阶段：**Phase 2（Python 战术几何副官与 CQB 语义编译器）已完成离线单测与真机实测验收并提交，准备进入 Phase 3（Lean MCP 指挥官与闭环实战）**

## 历史总账（已验收）
- **Phase 0（立项侦察）**：核实 DK2 v1.16.00 x64（PE `0x6B2BADA8`）+ 43.68MB 私有 PDB + MSVC/CMake/Ninja/Python 3.15(`py`) + `dk2ml v2.1.0 (API v3)`，沉淀 `AGENTS.md` 与 `CONTEXT_MAP.md`。
- **Phase 1A（只读桥接 + 暂停闭环）**：实现 `dk2_ai_bridge` v0.1.2 原生 C++20 DLL 与冒烟脚本，验证主线程队列、只读观测、FOW 公平过滤与遇新敌自动暂停。
- **Phase 1B（原生路径/动作/Go-Code/ROE 写入 + 事件自动暂停升级）**：升级至 `dk2_ai_bridge` v0.2.0（`0.2.0-phase1b`），Release 编译 0 error / 0 warning、`symtest.exe` 退码 0，在 `wooddoorsareeasy.xml` 完成两轮互补真机冒烟全绿验收（`DOOR_OPEN` + Go-Code A + 遇新敌暂停；`DOOR_KICK` + ROE 双向同步 + `trooper_path_done` 精准收尾）。
- **Phase 2（Python 战术几何副官与 CQB 语义编译器，`native/` 冻结零改动）**：
  - 建立隔离虚拟环境 `.venv`（Python 3.15.2），仅使用预编译 Wheel：`httpx 0.29.0`、`numpy 2.5.5`、`pillow 13.0.0`（零源码编译、无重型 GIS 依赖）。
  - 离线测试全绿：`.\.venv\Scripts\python.exe -W error::SyntaxWarning -m unittest discover -s tests -v` **20/20 全绿**（含基于真机录制快照 `reports/snapshot_wooddoors.json` 的回归断言）。
  - `wooddoorsareeasy.xml` 两轮真机实测验证：零硬编码自动分出 `R0..R6` 7 房 / 7 门 / 10 窗并自动识别前门 `D212`；即使人为改动开局干员站位也能动态选出就近破门手（`400:AZIL`，`1.15m <= 2.48m`，`GO:A`）与对侧纵深架枪手（`401:FORD`，`3.31m` 跨房就位，`GO:B`）；`t=2009ms` 双人集结 → 放行 `GO:A` → `t=2820ms` 开门并自动放行 `GO:B` → `t=2888ms` 架枪视野穿透门洞瞬间发现隐藏敌人 `E77` 并触发 `new_visible_enemy` 自动暂停，且开门后 `refresh()` 门框锚点零漂移、墙体白线像素级对齐、进房切角箭头全部向前/向盲角与室内门洞横扫。

## 已完成核心文件
- **原生桥接插件（`127.0.0.1:18765`，v0.2.0-phase1b，已冻结）**：
  - `native/CMakeLists.txt`、`native/mod/mod.xml`、`native/dk2ml/dk2ml.h(.hpp)`（官方原样拷贝，禁改）
  - `native/src/plugin.cpp`、`native/src/game_bindings.{hpp,cpp}`、`native/src/json_util.hpp`、`native/src/game_state.{hpp,cpp}`、`native/src/http_server.{hpp,cpp}`
- **Python 战术几何副官与 CQB 编译器（Phase 2 新增，`tactics/`）**：
  - `tactics/__init__.py`：统一导出全部核心类型与原语（供 Phase 3 MCP 直接薄壳复用）
  - `tactics/bridge.py`：`BridgeClient`（封装全部 Phase 1B HTTP 端点 + 路径回读 + 新 ID 动作点同步短轮询）与 `Snapshot`（离线 `(state, geometry)` JSON 录制/加载）
  - `tactics/map_graph.py`：`MapGraph`（0.25m 网格解析、`Wall_Client::m_outlines` 局部→世界平移、封门 4-连通分房 + 保守狭口/破墙切分、`refresh()` 门框锚点防摆开漂移）与 `ExplorationTracker`（严格仅累积己方 `m_fov` 多边形，输出 `unexplored`/`partial`/`cleared_visual` 覆盖率与待清盲区点）
  - `tactics/geometry.py`：2D 网格 Amanatides-Woo DDA 射线（`cast_ray_dda` / `has_line_of_sight`）、碰撞安全 8 邻域 A*（`find_path`：Chebyshev 软安全边距并在 Portal 区域降级防封死 0.75m 窄门 + `passable_door_ids` 虚拟透门 + 视线拉直与 `<=0.50m` 重采样）、贴门位计算（`compute_door_stack`：避致命漏斗 + `<=2.48m` 硬门禁 + 掩护位退距支持）、进房点计算（`compute_entry_destination`）与自动切角（`generate_pie_lookats`：前进半球 Portal 关注 + 排除已穿过门洞 + 友军射界检查）
  - `tactics/orders.py`：`TacticalCompiler`（`move_and_scan`、`stack_on_door`、`breach_and_enter`、`hold_angle`、`throw_utility` 五个强类型 CQB 原语 + 完整前置合法性预检）与 `project_actions_to_engine_waypoints`（写入 `/path` 并回读引擎真实 `path_points` 后单调投影重映射 `wp_index`，自动错开同点 `LOOK_AT < WAIT_FOR_GOCODE < DOOR_*` 并复验 `<=2.48m`）
  - `tactics/visualizer.py`：`TacticalVisualizer`（Pillow 渲染房间探索度、墙体白线、门窗态、视野锥、可见敌情/残影、路径折线、贴门菱形、Go-Code 与 LookAt 箭头）
- **部署、验收与离线测试**：
  - `scripts/deploy_phase1a.ps1`、`scripts/smoke_phase1a.py`、`scripts/smoke_phase1b.py`
  - `scripts/smoke_phase2.py`（支持 `--record-only` 只读录制完整快照与叠图，以及无硬编码双干员 `GO:A`/`GO:B` 协同突入冒烟）
  - `tests/fixtures.py`、`tests/test_map_graph.py`、`tests/test_geometry.py`、`tests/test_orders_bridge_viz.py`（20 项离线单测）

## 已确认架构决策与关键踩坑（不可遗忘）
- **原生桥接铁律**（详见 `AGENTS.md` / `CONTEXT_MAP.md`）：主线程 Hook 必挂 `GameClient::UpdateGame` Post；路径写单次发包；动作点线协议前置 1-bit `isTempBranch=0`；`trooper_path_done` 须同时判 `m_currentCommand >= 42` 且无待触发交互动作点；真机测试避开前 3 关互动教学关。
- **Phase 2 真机实证沉淀（4 条）**：
  1. **`Wall_Client::m_outlines` 是局部坐标**：必须加上 `wall["pos"]` 的 `(x, z)` 才能与 0.25m 网格世界坐标对齐。
  2. **开门后门扇 AABB 摆动漂移**：`Door_Client` 打开后实体 `pos`/`aabb` 随门扇旋转偏离原门洞，`MapGraph.refresh()` 必须保留门首次关闭时的门框锚点，避免门打开后 Portal 偏移或房间合并。
  3. **动作点真实 `wp_index` 重映射与错开**：必须先写 `/path` 并回读真实 `path_points`，再按世界坐标单调投影；同位置多动作需错开 `wp_index`（如 `LOOK_AT < WAIT_FOR_GOCODE < DOOR_OPEN`）防服务端合并覆盖。
  4. **过门后切角排除身后的门 + 双人 Go-Code A/B 错峰**：进房段 LookAt 必须限制在前进半球并排除刚穿过的入口门（否则干员回头盯门）；双人协同破门时 2 号架枪/跟进手用 `GO:B`（在开门后释放）可避免无门动作的 2 号抢跑截胡 1 号破门手。
- **公平与安全红线**：纯 Client 视角、`!m_bHiddenInFOW` 白名单、`IsPlayableHuman()` 强校验、探索度仅由己方 `m_fov` 累积、Python 必用 `py`/`.venv`、严禁 Agent 启停或强杀 `DoorKickers2.exe`（Rule R23）。

## 下一步：Phase 3（Lean MCP 指挥官与整关多房间实战）
1. 基于 `tactics/` 封装精简、强类型、Token 高效的 **Lean MCP Server**（暴露战局摘要 + 房间/门洞拓扑 + 探索盲区 + 可选俯视叠加图，以及 `move_and_scan`、`stack_on_door`、`breach_and_enter`、`hold_angle`、`throw_utility`、`execute_gocode`、`set_roe`、`resume_until_event` 等高层战术工具）。
2. 在常规单人关（如 `wooddoorsareeasy.xml`、`alltogethernow.xml`）完成由外部 AI 指挥官驱动的多房间、全队 `1..N` 干员自适应分兵清房端到端实战验收。
3. **可选增量增强（按需排期）**：如需战前自动部署人手（免人工点 Deploy/Start），可另开小补丁调研 PDB 中 `Deploy Slot` 与 `CCMD_REQUEST_DEPLOY_FINISHED` 补齐轻量 Deploy 桥接端点。
