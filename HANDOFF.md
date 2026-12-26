# HANDOFF.md — Door Kickers 2 AI Commander

> 更新日期：2026-12-26 | 当前阶段：**Phase 3.5A（首秀实战 4 项致死 Bug 定点止血 + 干员画像补齐）已完成构建、`symtest.exe` 干跑、部署与离线全测，准备进入复战验收**

## 历史总账（已验收）
- **Phase 0（立项侦察）**：核实 DK2 v1.16.00 x64（PE `0x6B2BADA8`）+ 43.68MB 私有 PDB + MSVC/CMake/Ninja/Python 3.15(`py`) + `dk2ml v2.1.0 (API v3)`，沉淀 `AGENTS.md` 与 `CONTEXT_MAP.md`。
- **Phase 1A（只读桥接 + 暂停闭环）**：实现 `dk2_ai_bridge` v0.1.2 原生 C++20 DLL 与冒烟脚本，验证主线程队列、只读观测、FOW 公平过滤与遇新敌自动暂停。
- **Phase 1B（原生路径/动作/Go-Code/ROE 写入 + 事件自动暂停升级）**：升级至 `dk2_ai_bridge` v0.2.0（`0.2.0-phase1b`），真机完成 `DOOR_OPEN`/`DOOR_KICK` + Go-Code + ROE + `trooper_path_done` 验收。
- **Phase 2（Python 战术几何副官与 CQB 语义编译器）**：`.venv` 预编译 Wheel（`httpx`/`numpy`/`pillow`），`wooddoorsareeasy.xml` 无硬编码双人 `GO:A`/`GO:B` 错峰破门验收通过。
- **Phase 3（精简 4 工具 Lean MCP 指挥官层）**：`.venv` 安装 `mcp 2.4.1`（`MCPServer`），交付严格 4 工具（`observe`/`inspect`/`plan`/`execute`），已完成首秀实战并产出复盘报告。
- **Phase 3.5A（首秀实战 4 项致死 Bug 定点止血，native 升至 `0.2.1-phase35a`）**：
  1. **致死自动暂停修复（`native/src/game_state.{hpp,cpp}`）**：按帧对比上帧存活己方 ID 集合，捕获 `47 -> 0` 同帧消失/阵亡触发 `trooper_killed`（与掉血 `trooper_injured` 同受 `autoPauseEvents_.trooperInjured` 控制，并增加 `gameTimeMs < prevGameTimeMs_` 自动重置防重开误报）；MCP `delta.trooper_damage` 标记 `killed`、`execute(pause_on=...)` 兼容 `"trooper_killed"` 别名。
  2. **中段持续瞄准 + A\* 可视性 + 姿态幂等（`tactics/orders.py` + `mcp_bridge/`）**：实证 `AZIL` 的 `4.57m` 弯路源自 `x∈[3.75..5.50], z∈[-1.25..+0.25]` 真实家具阻挡（且目标 `[5.35,-0.35]` 落入障碍被吸附），非寻路 Bug；现 `move_and_scan` 传 `look_at_pos`/`look_dir`/`look_at_door_id` 时在起点、沿途 ~1.5m 与终点挂持续瞄准点（`look_dir` 用 `LOOK_AT_DIR_LOCKED`），`plan()` 返回 `sampled_waypoints` 与 `detour_ratio`（`>1.8` 及目标被吸附均明确告警）；`crouch` 默认 `None` 且维持幂等防误触。
  3. **不可中断动作边界（反汇编 Pushback）**：确认 `ActionWP_Client::OnDelete` 仅发 `EV_HUMAN_WAYPOINT_DELETE(0x23)`、`EV_HUMAN_PATH_MODIFY(op=2)` 仅删未触发 `ActionWP`；`eEntityEvent` 无中断已启动 `EQUIP_ITEM`/`THROW_GRENADE` 的客户端事件（遵守公平红线不篡改 `GameServer`）。`plan()` 检测到干员处于此类命令中时显式告警，并在工具说明标注“掩体后投掷”。
  4. **客户端烟雾云可见性（`native/` + `tactics/visualizer.py` + `mcp_bridge/`）**：经 `Projectile_Server::Detonate` 与 `various.xml` 实证烟雾弹起爆后保留 `Projectile_Client` 存活 `14300ms`（`radiusMeters=2.5`、`COL_VISION_BLOCK`）；`GET /state` 新增 `!m_bHiddenInFOW` 过滤的 `active_smokes`（`id`/`pos`/`radius_m`/`duration_ms`/`est_elapsed_ms`/`est_remaining_ms`/`status`），`observe` 透出并在战术图绘制半透明灰圈与剩余秒数。
  5. **干员差异画像补齐**：`observe` 补齐 `class_name`、`secondary_ammo`；`inspect('trooper')` 补齐 `move_speed`。
  - **门禁验收**：Release 编译 0 error / 0 warning，`symtest.exe` 退码 0，已部署至 `mods_upload\dk2_ai_bridge\`；Python 全量 `unittest` **37/37 全绿**，`scripts/smoke_mcp_stdio.py` 握手通过。

## 已完成核心文件
- **原生桥接插件（`127.0.0.1:18765`，`0.2.1-phase35a`）**：
  - `native/CMakeLists.txt`、`native/mod/mod.xml`、`native/dk2ml/dk2ml.h(.hpp)`（官方原样，禁改）
  - `native/src/plugin.cpp`、`native/src/game_bindings.{hpp,cpp}`、`native/src/json_util.hpp`、`native/src/game_state.{hpp,cpp}`、`native/src/http_server.{hpp,cpp}`
- **Python 战术几何副官与 CQB 编译器（`tactics/`）**：
  - `tactics/__init__.py`、`tactics/bridge.py`、`tactics/map_graph.py`、`tactics/geometry.py`、`tactics/orders.py`、`tactics/visualizer.py`
- **Lean 4 工具 MCP 指挥官层（`mcp_bridge/`）**：
  - `mcp_bridge/__init__.py`、`mcp_bridge/session.py`、`mcp_bridge/server.py`
- **部署、验收与离线测试**：
  - `scripts/deploy_phase1a.ps1`、`scripts/smoke_phase1a.py`、`scripts/smoke_phase1b.py`、`scripts/smoke_phase2.py`、`scripts/smoke_mcp_stdio.py`
  - `tests/fixtures.py`、`tests/test_map_graph.py`、`tests/test_geometry.py`、`tests/test_orders_bridge_viz.py`、`tests/test_mcp_server.py`（共 37 项离线单测）

## 下一步：复战验收（`wooddoorsareeasy.xml` 真机实测 Phase 3.5A）
1. 启动 `DoorKickers2.exe`（加载新部署的 `0.2.1-phase35a` 插件）并重载 MCP 客户端服务，验证：
   - `/health` 显示 `plugin_version: "0.2.1-phase35a"`；
   - 投掷烟雾弹后 `observe` 与战术图可见 `active_smokes` 半透明灰圈；
   - 发生干员重伤/阵亡时毫秒级触发 `trooper_injured`/`trooper_killed` 自动暂停；
   - `move_and_scan` 移动/撤退持续预瞄、`plan()` 返回 `sampled_waypoints`/`detour_ratio` 且对 `EQUIP_ITEM` 给出明确提示。
