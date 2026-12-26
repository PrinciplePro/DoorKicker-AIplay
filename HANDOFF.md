# HANDOFF.md — Door Kickers 2 AI Commander

> 更新日期：2026-12-26 | 当前阶段：**Phase 3（精简 4 工具 Lean MCP 指挥官层，`native/` 冻结零改动）已完成离线单测与 stdio 握手验收，准备接入客户端开展真机端到端实战**

## 历史总账（已验收）
- **Phase 0（立项侦察）**：核实 DK2 v1.16.00 x64（PE `0x6B2BADA8`）+ 43.68MB 私有 PDB + MSVC/CMake/Ninja/Python 3.15(`py`) + `dk2ml v2.1.0 (API v3)`，沉淀 `AGENTS.md` 与 `CONTEXT_MAP.md`。
- **Phase 1A（只读桥接 + 暂停闭环）**：实现 `dk2_ai_bridge` v0.1.2 原生 C++20 DLL 与冒烟脚本，验证主线程队列、只读观测、FOW 公平过滤与遇新敌自动暂停。
- **Phase 1B（原生路径/动作/Go-Code/ROE 写入 + 事件自动暂停升级）**：升级至 `dk2_ai_bridge` v0.2.0（`0.2.0-phase1b`），Release 编译 0 error / 0 warning、`symtest.exe` 退码 0，在 `wooddoorsareeasy.xml` 完成两轮互补真机冒烟全绿验收（`DOOR_OPEN` + Go-Code A + 遇新敌暂停；`DOOR_KICK` + ROE 双向同步 + `trooper_path_done` 精准收尾）。
- **Phase 2（Python 战术几何副官与 CQB 语义编译器，`native/` 冻结零改动）**：
  - 建立隔离虚拟环境 `.venv`（Python 3.15.2），仅使用预编译 Wheel：`httpx 0.29.0`、`numpy 2.5.5`、`pillow 13.0.0`。
  - 在 `wooddoorsareeasy.xml` 完成两轮无硬编码真机协同突入验收（`R0..R6` 自动分房、自动选前门 `D212`、双人 `GO:A`/`GO:B` 错峰破门、遇隐藏敌 `E77` 毫秒级自动暂停、门框锚点零漂移、墙体轮廓像素级对齐）。
- **Phase 3（精简 4 工具 Lean MCP 指挥官层，`native/` 继续冻结零改动）**：
  - `.venv`（Python 3.15.2）通过 `--only-binary=:all:` 安装预编译 Wheel `mcp 2.4.1`（`from mcp.server.mcpserver import MCPServer`、`from mcp.types import TextContent, ImageContent`）。
  - 交付严格 4 工具 Lean MCP Server（`observe`、`inspect`、`plan`、`execute`）：
    - **stdio 零污染**：`mcp_bridge/` 全程零 `print()`，所有日志定向 `sys.stderr`，`structured_output=False` 紧凑 JSON 节省约一半 Wire Token；
    - **`plan()` 全量预检原子性**：先校验全部 `1..N` 条指令、重复干员与 `roe`，任一失败即整批拒绝并给出具体修复建议，零部分脏写入；
    - **`execute()` 防第 0 帧假暂停与断连保护**：记录 `game_time_ms` 与 `last_auto_pause` 基准防 Loopback 1–2 帧假暂停，兼容单帧极速自动暂停与终局，全程累积己方 `m_fov` 探索度，并在桥接断连/主菜单 409 时返回结构化错误 JSON 不崩溃；
    - **战术图分辨率约束**：`observe(include_tactical_map=True)` 自动缩放长边 `<= 1024px`，落盘 `reports/latest_tactical_map.png` 并以 `[TextContent, ImageContent]` 返回；
  - 验收全绿：`.\.venv\Scripts\python.exe -W error::SyntaxWarning -m unittest discover -s tests -v` **34/34 全绿**；`.\.venv\Scripts\python.exe scripts\smoke_mcp_stdio.py` 真实子进程 `stdio` JSON-RPC 握手通过、精确列出 4 工具且离线断连返回结构化错误。

## 已完成核心文件
- **原生桥接插件（`127.0.0.1:18765`，v0.2.0-phase1b，已冻结）**：
  - `native/CMakeLists.txt`、`native/mod/mod.xml`、`native/dk2ml/dk2ml.h(.hpp)`（官方原样拷贝，禁改）
  - `native/src/plugin.cpp`、`native/src/game_bindings.{hpp,cpp}`、`native/src/json_util.hpp`、`native/src/game_state.{hpp,cpp}`、`native/src/http_server.{hpp,cpp}`
- **Python 战术几何副官与 CQB 编译器（Phase 2，`tactics/`）**：
  - `tactics/__init__.py`、`tactics/bridge.py`、`tactics/map_graph.py`、`tactics/geometry.py`、`tactics/orders.py`、`tactics/visualizer.py`
- **Lean 4 工具 MCP 指挥官层（Phase 3 新增，`mcp_bridge/`）**：
  - `mcp_bridge/__init__.py`：统一导出 `TacticalSession`、`create_mcp_server` 与默认常量
  - `mcp_bridge/session.py`：`TacticalSession`（Deploy 检测、切关/重开自动重置、公平 `!hidden_in_fow` 双重守卫、增量 `delta`、冷数据 `inspect`、原子预检 `plan`、防第 0 帧假暂停 `execute`、`<=1024px` 战术图渲染落盘）
  - `mcp_bridge/server.py`：`mcp 2.4.1` `MCPServer` `stdio` 入口与严格 4 工具注册（`observe`、`inspect`、`plan`、`execute`），支持 `DK2_BRIDGE_URL` / `--bridge-url` 与纯 stderr 日志
- **部署、验收与离线测试**：
  - `scripts/deploy_phase1a.ps1`、`scripts/smoke_phase1a.py`、`scripts/smoke_phase1b.py`、`scripts/smoke_phase2.py`
  - `scripts/smoke_mcp_stdio.py`（真实 `stdio` 子进程 JSON-RPC 握手、精确 4 工具与离线断连冒烟）
  - `tests/fixtures.py`、`tests/test_map_graph.py`、`tests/test_geometry.py`、`tests/test_orders_bridge_viz.py`、`tests/test_mcp_server.py`（共 34 项离线单测）

## 已确认架构决策与关键踩坑（不可遗忘）
- **原生桥接铁律**（详见 `AGENTS.md` / `CONTEXT_MAP.md`）：主线程 Hook 必挂 `GameClient::UpdateGame` Post；路径写单次发包；动作点线协议前置 1-bit `isTempBranch=0`；`trooper_path_done` 须同时判 `m_currentCommand >= 42` 且无待触发交互动作点；真机测试避开前 3 关互动教学关。
- **Phase 2 真机实证沉淀（4 条）**：`Wall_Client::m_outlines` 局部坐标须加 `wall["pos"]`；`MapGraph.refresh()` 保留首次关门门框锚点防摆开漂移；写入 `/path` 后回读真实 `path_points` 单调投影 `wp_index` 并错开 `LOOK_AT < WAIT_FOR_GOCODE < DOOR_*`；过门切角限制前进半球并排除入口门，双人协同错峰用 `GO:A`/`GO:B`。
- **Phase 3 MCP 工程约束（4 条）**：`mcp 2.4.1` 使用 `MCPServer`（非 1.x `FastMCP`）；`stdio` 严禁 stdout 输出（日志全走 stderr）；`plan()` 全量预检原子拒绝杜绝半写入脏路径；`execute()` 须守卫 Loopback 第 0 帧假暂停与桥接断连，返回结构化 JSON 不崩溃。
- **公平与安全红线**：纯 Client 视角、`!m_bHiddenInFOW` 白名单、`IsPlayableHuman()` 强校验、探索度仅由己方 `m_fov` 累积、Python 必用 `py`/`.venv`、严禁 Agent 启停或强杀 `DoorKickers2.exe`（Rule R23）。

## 下一步：Phase 3 真机闭环实战验收（及可选 Phase 3.5）
1. 用户将提供的 `mcp_config.json` 片段合并至本机 MCP 客户端配置，在 `wooddoorsareeasy.xml` / `alltogethernow.xml` 等常规单人关由 AI 指挥官仅凭这 4 个 MCP 工具完成整关多房间清房实战验收。
2. **可选增量增强（Phase 3.5 按需排期）**：如需战前自动部署人手（免人工点 Deploy/Start），另开小补丁调研 PDB 中 `Deploy Slot` 与 `CCMD_REQUEST_DEPLOY_FINISHED` 补齐轻量 Deploy 桥接端点。
