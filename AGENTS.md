# AGENTS.md — Door Kickers 2 AI Commander (Route 2: Native DLL Bridge + Python Tactical Geometer + Lean MCP)

> 本文件固化本机实证环境、真实构建/检验命令、游戏目录安全规范以及不可逾越的公平性红线。后续所有 Phase 的 Agent 与开发者必须严格遵守。

---

## 1. 工程与游戏路径（已实证）

- **干净工程目录（Git 根目录）**：`d:\My Coding\DoorKicker-AIplay`
  - 分支：`main`（初始提交 `3959d35`）
- **游戏安装目录（开发期除部署已批准的构建产物外严禁随意修改）**：
  - `c:\Program Files (x86)\Steam\steamapps\common\DoorKickers2`
  - Steam AppID：`1239080` | BuildID：`27628156`
  - 游戏版本：**v1.16.00**（r17295，PE FileVersion `1.0.16.0`，UTC 编译时间戳 `2026-12-23 11:16:56`，**x64 / AMD64**）
  - 随包附带完整私有符号：`DoorKickers2.pdb`（43.68 MB，GUID `{B3D355A2-34A2-4CF8-9AAC-29E7BC14587F}`，Age=`1`，与 `DoorKickers2.exe` RSDS 100% 匹配）
- **用户存档与本地 Mod 目录**：`%LOCALAPPDATA%\KillHouseGames\DoorKickers2\`
  - 沙盒日志：`%LOCALAPPDATA%\KillHouseGames\dk2sandbox.log`

---

## 2. 本机真实工具链与命令（已实证）

### 2.1 C++ 原生编译工具链（x64 DLL）
- **IDE / 编译器**：Visual Studio 2026 Community (`18.12.12412.261`)
  - MSVC 工具集：`14.52.37025`（`cl.exe 19.52.37029 for x64`）
  - 路径：`C:\Program Files\Microsoft Visual Studio\18\Community\VC\Tools\MSVC\14.52.37025\bin\Hostx64\x64`
  - 环境初始化脚本：`C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat`
- **构建系统**：
  - CMake：`C:\Program Files\CMake\bin\cmake.exe`（v4.5.1）
  - Ninja：`C:\Program Files\Microsoft Visual Studio\18\Community\Common7\IDE\CommonExtensions\Microsoft\CMake\Ninja\ninja.exe`
- **符号与逆向工具**：
  - `dumpbin.exe`：`C:\Program Files\Microsoft Visual Studio\18\Community\VC\Tools\MSVC\14.52.37025\bin\Hostx64\x64\dumpbin.exe`
  - Microsoft DIA SDK：`C:\Program Files\Microsoft Visual Studio\18\Community\DIA SDK`（含 `include\dia2.h`、`include\diacreate.h`、`lib\amd64\diaguids.lib`、`bin\amd64\msdia140.dll`，可用 `NoRegCoCreate` 免注册直载查询 PDB）
- **标准 CMake + Ninja 构建与一键部署命令（Phase 1 起启用）**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File scripts\deploy_phase1a.ps1 -Config Release
  ```
  （底层自动调用 `vcvars64.bat` + `cmake -S native -B build -G Ninja` 编译、执行 `symtest.exe` 干跑验收、并部署到 `mods_upload\dk2_ai_bridge\`；严禁在游戏运行时强杀 `DoorKickers2.exe`，须由人工关闭游戏后再部署。）

### 2.2 Python 工具链（注意 PATH 陷阱！）
- **陷阱警告**：本机 PATH 中的 `python` 指向微软商店占位符 `C:\Users\Admin\AppData\Local\Microsoft\WindowsApps\python.exe`（执行会失败）。
- **正确调用方式**：使用 `py` 或显式路径 `C:\Users\Admin\AppData\Local\Python\pythoncore-3.15-64\python.exe`（**Python 3.15.2 x64**）。
- **已预装依赖**：`mcp`、`uvicorn`、`httpx`。
- **尚未安装（Phase 2 按需在 `.venv` 中安装）**：`networkx`、`shapely`、`fastapi`（或直接用标准库/轻量 ASGI + `uvicorn`）。
- **创建隔离虚拟环境命令**：
  ```powershell
  py -m venv .venv
  .\.venv\Scripts\python.exe --version
  ```

### 2.3 原生加载器 `dk2ml` 状态与配置备忘（已安装 v2.1.0 / API v3）
- **实证现状**：游戏目录已安装 **`dk2ml v2.1.0`（Plugin API v3）**：
  - `c:\Program Files (x86)\Steam\steamapps\common\DoorKickers2\dk2ml.dll`（838,144 B）
  - `c:\Program Files (x86)\Steam\steamapps\common\DoorKickers2\dbghelp.dll`（166,400 B）
- **非沙盒开发开关**：`%LOCALAPPDATA%\KillHouseGames\dk2ml.ini` 的 `[loader]` 下已配置 `enabled=1` 与 `allow_unsandboxed=1`，开发期直跑 `DoorKickers2.exe` 即可加载本地 DLL 并使用 `127.0.0.1` HTTP JSON（进主菜单忽略“建议沙盒重启”提示即可；如需停用改 `enabled=0`）。
- **日志与开发部署目录（严禁随意写入游戏安装目录）**：
  - 插件日志：`%LOCALAPPDATA%\KillHouseGames\DoorKickers2\dk2ml\dk2ml.log`（崩溃报告：`dk2ml-crash-*.log`）
  - 开发期一键部署目录：`%LOCALAPPDATA%\KillHouseGames\DoorKickers2\mods_upload\dk2_ai_bridge\`（含 `mod.xml` 与 `native\dk2_ai_bridge.dll`，在游戏内 Mods 菜单勾选启用一次即可，免 Workshop 弹窗）。
- **干跑验收工具**：`_reference\dk2ml-template-for-devs-v2.1.0\tools\symtest.exe`（本地参考目录，已 `.gitignore`），每次构建后必须通过 `symtest.exe <GameDir> build\dk2_ai_bridge.dll` 干跑且退出码为 `0`。

---

## 3. 公平性红线（Non-Negotiable Fair-Play Rules）

本项目目标是打造**与人类玩家信息完全对等**的 AI 战术指挥官，严禁任何形式的“全图透视 / 战争迷雾外挂”：

1. **只读 Client 视角，禁读 Server 敌人真值**：
   - 所有战场感知（敌人、人质、平民、门状态、地图事件）**必须且只能**从客户端对象（`GameClient`、`Human_Client::typeList`、`Door_Client::typeList`、`Wall_Client::typeList`、`ActionWP_Client::typeList`）读取。
   - **严禁**读取 `GameServer` / `Human_Server` / `Door_Server` 中的未暴露敌人坐标、朝向、装备、AI 行为树状态或迷雾后门开关状态。
2. **强制战争迷雾白名单过滤**：
   - 对所有非我方单位（`Human_Template::type != HUMAN_GOODGUY`，含 `BADGUY` / `HOSTAGE` / `CIVILIAN`），导出到外部 IPC 之前**必须**强制校验 `Entity_Client::m_bHiddenInFOW == false`（偏移 `+0x190`，对应虚函数 `Entity_Client::IsHiddenInFog()`）。
   - 若 `m_bHiddenInFOW == true`：禁止导出任何当前位置、朝向、动作或血量；仅当游戏内本身渲染“最后已知位置残影”（`m_ghostFadeTime > 0`）时，允许以独立字段 `last_known_ghost` 标注并沿用客户端冻结坐标（与人类屏幕视觉严格一致）。
3. **地图静态拓扑公平边界**：
   - 人类在规划期即能看到完整建筑平面图（墙体、门洞、窗户、家具掩体、部署位与撤离区），因此允许导出 `GameClient` 侧的静态几何与 `Pathfinder` 阻挡/掩体网格；但动态门状态必须取自 `Door_Client`（引擎已按 `fogOfWarVisibility="hiddenState"` 自动屏蔽迷雾后门的动态变化）。
4. **合法操作边界**：
   - AI 仅允许通过游戏正常客户端操作路径下达指令（暂停/继续、增删路径点、设置 LookAt/动作点/Go-Code、切换 ROE），**严禁**修改血量、弹药、无敌、透视标志（如 `0x1408B4676` 调试开关）或调用 `GameServer::DoCheats`。

---

## 4. 工程与线程安全铁律

1. **知识用于定向，实证用于定案**：所有偏移、签名、枚举值必须直接取自 `CONTEXT_MAP.md` 中经 DIA SDK / `dumpbin` 核实的条目，严禁凭空猜测或跨版本复用未校验偏移。
2. **版本指纹自检**：DLL 启动初始化时必须校验 `DoorKickers2.exe` 的 PE Timestamp (`0x6B2BADA8`) 或 RSDS GUID (`{B3D355A2-34A2-4CF8-9AAC-29E7BC14587F}`)，版本不匹配时立即降级拒绝挂钩，防止游戏更新后写坏内存或崩溃。
3. **主线程调度与网络时间戳铁律（实证定案）**：
   - 任何游戏函数调用（`Pause`、`Resume`、`ExecuteGoCode`、路径修改、`Net_AddReliableEvent`）以及客户端链表遍历，**必须**通过线程安全队列投递，在 **`GameClient::UpdateGame` Post** 主线程钩子内同步执行，严禁在 HTTP / IPC 工作线程直接读写游戏对象。
   - **严禁在 `GameClient::Update` Post 中发客户端网络命令**：`Update` 尾部已执行 `Net_SendServerUpdate` 将本帧 `m_clientTime` 发往服务端，若在 `Update` Post 再发包会盖上已发送的旧时间戳，被 `GameServer::Net_ReceiveMessage` (`cmdTime <= oldClientTime`) 100% 静默丢弃；必须挂在 `GameClient::UpdateGame` Post（`m_clientTime` 已递增、快照已同步，且同帧后续 `Net_SendServerUpdate` 立即发出）。
   - **干跑与生命周期安全**：识别宿主进程须用 `GetModuleFileNameW(nullptr, ...)`（`symtest.exe` 会映射 `DoorKickers2.exe` 映像），`std::atexit` 仅在 `DK2ML_EVENT_PLUGINS_LOADED` 启动 HTTP 后注册且析构阶段禁止调用 `g_api->Log`；遵循 `dk2ml` Rule R23，Agent 严禁自行启动或强杀 `DoorKickers2.exe`。
4. **LTCG / Control Flow Guard (CFG) 与 `dk2ml` Hook 铁律（规则 R1/R2/R3/R26）**：
   - `DoorKickers2.exe` 启用了 LTCG 与 CFG（`DllCharacteristics = 0xC160`）。**必须且只能**使用 `dk2ml v2.1.0` 提供的安全钩子 `CreateSafeHook` / `dk2ml::Hook`（全寄存器保存 + 崩溃隔离），**严禁引入 MinHook / Detours 或手写裸 Hook / 改虚表**。
   - 符号、字段偏移、类型大小与枚举值一律通过 `dk2ml.hpp` 按名称从 PDB 动态解析，严禁硬编码偏移或修改官方 `native/dk2ml/dk2ml.h(.hpp)`。
5. **沙盒隔离说明**：开发调试期直接启动 `DoorKickers2.exe`（非沙盒）以支持 `127.0.0.1` HTTP JSON；若需运行于 `DoorKickers2_sandbox.exe`（Windows AppContainer `KillHouseGames.DoorKickers2.Sandbox`），必须切换为经 AppContainer 验证的 IPC（详见 `CONTEXT_MAP.md` 第 4 节）。
