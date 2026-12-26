# HANDOFF.md — Door Kickers 2 AI Commander

> 更新日期：2026-12-26 | 当前阶段：**Phase 1B 已全绿真机验收并提交，准备进入 Phase 2（Python 战术几何器与房间拓扑/A* 寻路）**

## 历史总账（已验收）
- **Phase 0（立项侦察）**：核实 DK2 v1.16.00 x64（PE `0x6B2BADA8`）+ 43.68MB 私有 PDB + MSVC/CMake/Ninja/Python 3.15(`py`) + `dk2ml v2.1.0 (API v3)`，沉淀 `AGENTS.md` 与 `CONTEXT_MAP.md`。
- **Phase 1A（只读桥接 + 暂停闭环）**：实现 `dk2_ai_bridge` v0.1.2 原生 C++20 DLL 与冒烟脚本，验证主线程队列、只读观测、FOW 公平过滤与遇新敌自动暂停。
- **Phase 1B（原生路径/动作/Go-Code/ROE 写入 + 事件自动暂停升级）**：升级至 `dk2_ai_bridge` v0.2.0（`0.2.0-phase1b`），Release 编译 0 error / 0 warning、`symtest.exe` 退码 0，在 `wooddoorsareeasy.xml` 完成两轮互补真机冒烟全绿验收：
  - `reports/smoke_phase1b.json`（`ok: true`）：实证 29 点折线路径写入、`LOOK_AT_DIR` + `WAIT_FOR_GOCODE(A)` + `DOOR_OPEN` 500ms 内同步回读、`POST /gocode/A` 暂停态自动续跑与放行、以及 `new_visible_enemy` 遇新敌自动暂停。
  - `reports/smoke_phase1b_kick_roe.json`（`ok: true`，16/16 断言全绿）：实证 `POST /control/roe`（`silent: true <-> false` 双向同步回读）、`DOOR_KICK` 破门、Go-Code A 驻留零误报（`remained_unpaused_during_gocode_wait: true`）、以及踹门动画完全收尾后精准触发 `trooper_path_done` 自动暂停。

## 已完成核心文件
- **原生桥接插件（`127.0.0.1:18765`，v0.2.0-phase1b）**：
  - `native/CMakeLists.txt`、`native/mod/mod.xml`、`native/dk2ml/dk2ml.h(.hpp)`（官方原样拷贝，禁改）
  - `native/src/plugin.cpp`：PE 时间戳自检、运行期 `TypeSize` 布局守卫（含 `sActionWP` 84B、`ROE` 2B）、Hook `GameClient::UpdateGame` Post 与 `~GameClient`、完整 REST 路由分发
  - `native/src/game_bindings.{hpp,cpp}`：全量 `dk2ml.hpp` 符号/字段/枚举按名绑定（含路径编辑、可靠事件、`ActionWP_Client::typeList`、`eHumanCommand`、`eActionType`、`eGoCode`）
  - `native/src/json_util.hpp`：递归下降 JSON 解析器（深度限 32）与强类型写入载荷解析
  - `native/src/game_state.{hpp,cpp}`：`/health`、`/state`（补强 `path_points` / `action_waypoints` / `roe` / `mission_ended`）、`/geometry`、`/control/pause`（5 类事件自动暂停 + 仿真 `max_run_ms`）、`/control/roe`、`/trooper/{id}/path`、`/trooper/{id}/action`、`/gocode/{code}`
  - `native/src/http_server.{hpp,cpp}`：WinSock2 循环 `send`/`recv`、1000ms 主线程超时返 503、优雅停机
- **部署与验收脚本**：
  - `scripts/deploy_phase1a.ps1`（编译 + `symtest` 干跑 + 部署 `mods_upload\dk2_ai_bridge\`）
  - `scripts/smoke_phase1a.py`、`scripts/smoke_phase1b.py`（支持常规单人关 `wooddoorsareeasy.xml` / `alltogethernow.xml` / 通用回退、`--door-action DOOR_OPEN|DOOR_KICK`、`--test-roe`）

## 已确认架构决策与关键踩坑（同步沉淀至 `AGENTS.md` / `CONTEXT_MAP.md`）
- **队列泵与发包时机**：必须挂 `GameClient::UpdateGame` Post（`GameClient::Update` 每帧无条件调用之，主菜单 `/health` 200 且同帧后续 `Net_SendServerUpdate` 立即发出新包，避免 `Update` Post 时间戳过期丢包）。
- **路径写入防重发**：清空用 `Path::DeletePathFromIndexOnward(0)` + 单次 `EV_HUMAN_PATH_MODIFY(op=2)`；写入用 `StartPathEdit(0, origin.x, origin.z)` + ≤0.5m 子步 `Path::AddToPath`（传 32 元素 `sActionWP[32]` 缓冲）+ `Path::AddToPath_End` + 复位 `m_pathEditMode` + 单次 `NotifyServerOfPathModification(0, finalCount)`（不调 `FinishPathEdit(true)` 避免重复发包）。
- **动作点线协议**：`EV_HUMAN_REQUEST_WAYPOINT_CREATE (0x22)` 必须在 `sActionWP::Net_SerializeStateWrite` 之前写 1-bit `isTempBranch=0`；非墙/非 LookAt/非手雷目标距路径点须 ≤ 2.48m。
- **`trooper_path_done` 精确边沿**：必须同时要求无剩余路径点、`m_currentCommand >= HUMAN_CMD_NUM_VALUES (42)`（真正回归空闲，杜绝在踹门/开门/丢雷/等 Go-Code 中途误暂停）且无未触发/未禁用交互类 `ActionWP_Client`。
- **真机测试选关**：避开前 3 关互动教学关（存在 `Tutorial_IsUnpauseBlocked()` 硬锁），优先用第 4 关 `WOOD DOORS ARE EASY`（`wooddoorsareeasy.xml`）。
- **公平与安全红线**：纯 Client 视角、`!m_bHiddenInFOW` 白名单、`IsPlayableHuman()` 强校验、Python 必用 `py`、严禁 Agent 启停或强杀 `DoorKickers2.exe`（Rule R23）。

## 下一步：Phase 2（Python 战术几何器与宏观寻路层）
1. 建立 `.venv`（`py -m venv .venv`），按需安装几何/图论依赖（如 `networkx`、`shapely` 等）。
2. 基于 `GET /geometry` 导出的 0.25m `Pathfinder` 静态网格、`Wall_Client::m_outlines`、`Door_Client` / `Window_Client` 世界 AABB 实现：
   - **房间分割与门洞连通拓扑图**（Room-Portal Graph：识别独立房间、门/窗连接、破门后动态拓扑刷新）；
   - **碰撞安全 A* 寻路与路径抽稀**（与桥接 `POST /trooper/{id}/path` 对接，输出干净的 `(x, z)` 折线与贴门站位/切角点）；
   - **基础战术语义原语**（门侧掩护点 `stack_pos`、切饼扫描点、盲区/未探索房间估算，严格只消费 `/state` 与 `/geometry` 公平数据）。
3. 编写纯离线单元测试 + 真机 `wooddoorsareeasy.xml` 端到端自动规划冒烟（验证规划器直接驱动桥接完成多房间推进，为 Phase 3 Lean MCP 指挥官提供高层战术工具）。
