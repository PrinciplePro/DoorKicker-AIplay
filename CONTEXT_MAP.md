# CONTEXT_MAP.md — Door Kickers 2 (v1.16.00) 实证符号、内存布局与地图几何档案

> 本文档中所有 RVA、结构体大小、字段偏移、枚举值、汇编语义与 XML 结构均在 Phase 0 通过本地 DIA SDK (`msdia140.dll`)、`dumpbin.exe` 与只读 ZIP 解析实证提取，**零臆测**。
> 基址约定：静态镜像基址 `ImageBase = 0x140000000`；运行时绝对地址 = `(uintptr_t)GetModuleHandleW(nullptr) + RVA`。

---

## 1. 可执行文件与 PDB 指纹

| 项目 | 实证值 |
| :--- | :--- |
| 安装目录 | `c:\Program Files (x86)\Steam\steamapps\common\DoorKickers2` |
| 游戏版本 | **v1.16.00**（r17295，FileVersion `1.0.16.0`，Steam AppID `1239080`，BuildID `27628156`） |
| `DoorKickers2.exe` | 9,594,296 bytes，**x64 (AMD64)**，`TimeDateStamp = 0x6B2BADA8`（2026-12-23 11:16:56 UTC），`SizeOfImage = 0x1586000` |
| 编译特征 | **LTCG** (`4C544347`) + **CFG** (`DllCharacteristics = 0xC160`) + `/GS` |
| `DoorKickers2.pdb` | 43,683,840 bytes，RSDS GUID **`{B3D355A2-34A2-4CF8-9AAC-29E7BC14587F}`**，Age=`1`（与 exe 100% 一致） |
| PDB 符号规模 | UDT `13,437` / Enum `1,261` / Function `11,665` / PublicSymbol `30,897` / GlobalData `8,655` |
| `DoorKickers2_sandbox.exe` | 413,112 bytes，x64，Windows AppContainer 启动器（Profile：`KillHouseGames.DoorKickers2.Sandbox`） |
| `dk2ml` 状态 | **未安装**（目录中无 `dk2ml.dll` 与 `dbghelp.dll`） |

### 引擎核心架构总览
DK2 在单人模式下同样采用 **Client-Server 分离架构**（同进程内 `GameClient` 与 `GameServer` 通过 `GameCommon::m_netMsgLoopback` 通信）：
- `GameClient` 继承自 `GameCommon`（全局指针 `g_pGameClient` / `GameClient::_instance`）
- `GameServer` 继承自 `GameCommon`（全局指针 `g_pGameServer` / `GameServer::_instance`）
- 几乎所有实体均有 `Entity_Common` 基类，以及 `*_Client` 与 `*_Server` 成对子类；每个子类维护静态侵入式双向循环链表 `T::typeList`。

---

## 2. PDB 核心符号与内存布局（五大优先级区域）

### 2.0 通用基础容器与全局单例

| 符号 | RVA | 类型 / 说明 |
| :--- | :--- | :--- |
| `g_pGameClient` | `0x0110EDE0` | `GameClient*` |
| `GameClient::_instance` | `0x0110EDD8` | `GameClient*` |
| `g_pGameServer` | `0x01110DF8` | `GameServer*`（**公平红线：禁读敌情**） |
| `GameServer::_instance` | `0x01110E00` | `GameServer*` |
| `g_pGameCommon` | `0x0110FF50` | `GameCommon*` |
| `g_pFOV` | `0x0110FF48` | `FieldOfView*` |
| `g_pGameInput` / `GameInput::_instance` | `0x010E4870` / `0x010E4850` | `GameInput*` |
| `g_pGameGUI` / `GameGUI::_instance` | `0x010E2FA8` / `0x010E2310` | `GameGUI*` |

- **`List<T>`**（size `0x18`）：`+0x00 int32_t m_size`（容量？待首帧校验与 `m_elements` 区别），`+0x08 T* m_list`，`+0x10 int32_t m_elements`，`+0x14 bool m_bUserMemory`。
- **`LinkedList<T>`**（size `0x20`，已通过 `GameClient::ExecuteGoCode` 汇编实证遍历逻辑）：
  - `+0x00 LinkedList<T>* head`、`+0x08 LinkedList<T>* next`、`+0x10 LinkedList<T>* prev`、`+0x18 T* owner`
  - **遍历协议**：从 `node = typeList.next` 开始；循环条件 `node != nullptr && node != typeList.head`；取实体 `ent = node->owner`；步进 `node = ent->linkType.next`（`*_Client` 的 `linkType` 位于偏移 `+0x01D0`）。

---

### 2.A 战局主循环、暂停控制与任务状态

#### 关键结构体字段
- **`GameCommon`**（size `0x7E208`）：
  - `+0x0008 int32_t m_gameTime`（仿真毫秒时间）
  - `+0x0010 CollisionWorld* m_pCollisionWorld`
  - `+0x0018 Pathfinder* m_pPathfinder`（0.25m 导航/遮挡网格，见 2.E）
  - `+0x0020 FieldOfView* m_pFOV`
  - `+0x0028 Map* m_pMap`（`+0x00 char* m_szXMLFileName`，`+0x18 char* m_szName`，`+0x20 int32_t m_widthMeters`，`+0x24 int32_t m_heightMeters`，`+0x58 sScenario m_scenario`）
  - `+0x0030 MapStats m_mapStats`（size `0x260`）
  - `+0x0290 GameCommon::eGameState m_gameState`：`GAMESTATE_NOT_RUNNING=0`, `GAMESTATE_RUNNING=1`, `GAMESTATE_ENDED=2`
  - `+0x0294 uint32_t m_gameFlags`（位掩码 `GameCommon::eGameFlags`）：
    - `GAMEFLAG_PAUSED_CLIENT0 = 0x10`，`GAMEFLAG_PAUSED = 0xF0`
    - `GAMEFLAG_DEPLOY_CLIENT0 = 0x200`，`GAMEFLAG_DEPLOY = 0x1E00`
    - `GAMEFLAG_SLOWMO = 0x20000`
    - `GAMEFLAG_ALARM_SOUNDED = 0x40000`
    - `GAMEFLAG_COMBAT_STARTED = 0x80000`
  - `+0x0298 bool m_isNightTime`
  - `+0x02E8 Entity_Common*[12000] m_entityPool`（按 `m_id` O(1) 索引）
- **`GameClient`**（基类 `GameCommon` @ `+0x0000`，总大小 `0x1075C0`）：
  - `+0x7E208 GameClient::eCGameState m_state`（`CGAMESTATE_MAIN_MENU=3`, `LOADING=5`, `RUNNING=8`）
  - `+0x7E210 uint32_t m_flags`（bit `0x80` 在 `IsPlayableHuman`/`Pause` 中用于判断 Replay 模式）
  - `+0x7E21C char[64] m_mapEndReason`
  - `+0x7E260 LinkedList<Entity_Client> m_entities`
  - `+0xFE300 GameClient::Server m_server`（其内部 `+0x753C` 即 `GameClient+0x10583C` 为 `int32_t clientIndex`）
  - `+0x1067E8 uint32_t m_clientTime`，`+0x1067EC uint32_t m_clientTimeDt`
- **`GameServer`**（基类 `GameCommon` @ `+0x0000`，总大小 `0x9C0C8`）：
  - `+0x7E208 uint32_t m_serverTime`，`+0x7E20C int32_t m_gameTimeFrameDT`，`+0x7E210 float m_gameSpeed`

#### 关键非内联函数（均已确认标准 Win64 x64 ABI）

| 函数签名 | RVA | 长度 | 说明 |
| :--- | :--- | :--- | :--- |
| `GameClient::Update(uint64_t)` | `0x0019FC40` | 1384 | VIRT，外层帧循环（先调 `UpdateGame`，后渲染，最后调 `Net_SendServerUpdate`）。**严禁在 `Update` Post 中调用任何 `Net_AddNetworkCommand` / 暂停 / 路径写函数**（详见下方实证说明） |
| `GameClient::UpdateGame(int32_t, InputQueue&)` | `0x001A1780` | 3719 | **推荐主线程 Hook 点（Post 回调）**：每帧无条件调用（含主菜单/加载/战局），入口即递增 `m_clientTime (+0x1067E8)`，内部完成 `Net_PollMessages` + `AdvanceSnapshot` + `UpdateEntitites` + `Tutorial_Update`，且返回时 `Net_SendServerUpdate` (`0x1401A0179`) 尚未发包 |
| `GameClient::Net_SendServerUpdate(int32_t)` | `0x001A4740` | 2794 | 在 `Update` 尾部发送 `outgoingCommands`，每条命令编码 `delta = m_clientTime - cmd->time` |
| `GameClient::Pause(bool)` | `0x001A61A0` | 103 | 发送 `CCMD_PAUSE_GAME (8)` + 1 bit `bLock`（`true` 置 `PAUSED|RESUME_LOCK|USED_PAUSE`，与空格键一致），已汇编验证 |
| `GameClient::Resume(bool)` | `0x001A6210` | 275 | 发送 `CCMD_RESUME_GAME (9)` + 1 bit `bUnlock`（若 `bUnlock=true` 先检 `Tutorial_IsUnpauseBlocked`；服务端据此清除 `RESUME_LOCK|PAUSED` 并置 `FIRST_UNPAUSE`），已汇编验证 |
| `GameClient::TogglePlayPause()` | `0x001A5CE0` | 1214 | 切换暂停/运行（部署期则发 `CCMD_REQUEST_DEPLOY_FINISHED`） |
| `GameClient::OnDeployFinished()` | `0x001A5870` | 660 | 部署完成回调 |
| `GameClient::OnMapEnd(BitPacker&)` | `0x001A2E30` | 1679 | 任务胜负结算 |
| `GameServer::Update(uint64_t)` | `0x00312340` | 4289 | VIRT，服务端主循环 |
| `GameServer::IsGamePaused()` | `0x0031A9A0` | 611 | 查询服务端暂停态 |
| `GameServer::EvaluateWinLoseConditions()` | `0x00313410` | 3541 | 胜负判定 |

> **关键汇编实证（网络命令时间戳铁律 — Phase 1A/1B 通用）**：
> - `GameClient::Net_AddNetworkCommand` (`0x1401A5335`) 将 `cmd->time` 记为当前 `m_clientTime`（`+0x1067E8`）。
> - `GameServer::Net_ReceiveMessage` (`0x140316736`–`0x140316740`) 重算 `cmdTime = packetClientTime - delta`，并与上一包的 `oldClientTime` (`client+0x7588`) 比较：**若 `cmdTime <= oldClientTime` 则直接 `jbe` 静默丢弃（去重）**。
> - 因此若在 `GameClient::Update` **Post** 里发命令，该帧的 `Net_SendServerUpdate` 已将 `T1` 发给服务端（服务端已记录 `lastReceivedClientTime = T1`），而命令被盖上旧戳 `T1`，下一帧到达服务端时因 `T1 <= T1` 会 **100% 被静默丢弃**。
> - 将主线程回调挂载在 **`GameClient::UpdateGame` Post** 后：`m_clientTime` 已前进到 `T1 > T0`，所有快照/实体/FOW 已同步，且同帧后续的 `Net_SendServerUpdate` (`0x1401A0179`) 会立刻以 `delta=0` 将 `cmdTime=T1 > T0` 发往服务端并被立即执行。

> 注：`sScenario::eType`：`CLEAR_HOSTILES=1`, `HOSTAGE_RESCUE=2`, `BOMB_DEFUSAL=3`, `ABDUCTION=4`, `STOP_EXECUTION=5`, `ESCORT_VIP=6`, `EXTRACT_VIP=7`, `RAID_ON_STRONGHOLD=8`。

---

### 2.B 实体列表与干员 / 敌人状态

- **静态实体链表**：`Human_Client::typeList` 位于 **`RVA=0x008B60F8`**（`Human_Client::linkType` 位于 `+0x01D0`）。
- **`Entity_Common`**（size `0x00F0`）：
  - `+0x0010 uint32_t m_id`
  - `+0x0018 char* m_szName`
  - `+0x0020 Entity_Template* m_pTemplate`（其 `+0x0008 HashedString nameHash`；若为人类则可强转为 `Human_Template*`）
  - `+0x0028 float m_health`（`<= 0` 或 `-10000.0f` 表示死亡/失效）
  - `+0x006C Vector3 m_origin`（世界坐标，单位米，`Y` 为高度）
  - `+0x0078 Vector3 m_left` / `+0x0084 Vector3 m_up` / `+0x0090 Vector3 m_forward` / `+0x00A0 Quat m_quatRotation`
  - `+0x00B0 uint32_t m_flags`（`EF_DELETE_ME=1`）
  - `+0x00D0 Vector3 m_minWorld` / `+0x00DC Vector3 m_maxWorld`
- **`Human_Template`**（继承 `Entity_Template`，size `0x3F8`）：
  - `+0x0100 eHumanType type`：`HUMAN_GOODGUY=0`, `HUMAN_BADGUY=1`, `HUMAN_HOSTAGE=2`, `HUMAN_CIVILIAN=3`, `HUMAN_RESCUED=4`
  - `+0x0104 StaticString<48> unitName` / `+0x0138 StaticString<48> className`
- **`Human_Client`**（继承 `Entity_Client` @ `0x0000`，size `0x10C0`）：
  - `+0x0218 bool m_needsRescue`
  - `+0x0220 sHumanId m_humanId`（`+0x00 StaticString<48> name`）
  - `+0x032C eNetworkMask m_ownerMask`
  - `+0x0330 bool m_isCrouched` | `+0x0331 bool m_isSpotted` | `+0x0332 bool m_isSurrendered` | `+0x0333 bool m_isControlable`
  - `+0x0334 bool m_isSuppressed` | `+0x0335 bool m_isPinned` | `+0x0336 bool m_isBurning`
  - `+0x0338 Vector3 m_aimDirection` | `+0x0344 Vector3 m_moveDirection` | `+0x0350 Vector3 m_headDirection`
  - `+0x035C float m_moveSpeed` | `+0x0364 bool m_sprinting`
  - `+0x0368 eHumanCommand m_currentCommand`（0..41：如 `THROW_GRENADE=2`, `OPEN_DOOR=5`, `FIREARM_RELOAD=10`, `PLANT_EXPLOSIVES=11`, `BREACH_DOOR=12`, `WAIT=36`）
  - `+0x0378 ROE m_roe` | `+0x0380 uint32_t m_interactionTargetID`
  - `+0x0410 List<Vector2> m_fov`（客户端当前干员可见多边形顶点列表，`(x, z)` 米）
  - `+0x0429 bool m_isAimingDownSights`
  - `+0x0430 Equipment_Client[27] m_inventory`（每个元素 size `0x58`：`+0x00 Equipment_Template* pItem`，`+0x08 eEquipmentState state`，`+0x0C int32_t quantity`——含主/副武器弹量及投掷物/破门工具余量，槽位索引见 `Inventory::eType`：`PRIMARY_WEAPON=1`, `SECONDARY_WEAPON=5`, `UTILITY_POUCH1=12`, `UTILITY_POUCH2=13`, `SUPPORT_GEAR1..3=14..16`）
  - `+0x0D78 Equipment_Template* m_pEquippedItem` | `+0x0D80 Inventory::eType m_equippedInventorySlot`
  - `+0x0D90 Path m_path`（size `0xB8`，内含 `+0x00 Waypoints m_waypoints`，`m_iCurrentIndex @ +0x14`，`List<Vector3> m_vPoints @ +0x28`——可用于判断干员是否处于“空闲/无剩余路径点”状态）
- **可操控己方干员判定函数**：`Human_Client::IsPlayableHuman()`（`RVA=0x000C68E0`, len=85，已汇编实证检查非 Replay、归属 `clientIndex`、`m_health > 0`、`type == HUMAN_GOODGUY`、`m_isControlable == true`）。

---

### 2.C 战争迷雾与可见性判定（公平性白名单核心）

| 符号 / 字段 | 位置 / RVA | 实证语义 |
| :--- | :--- | :--- |
| **`Entity_Client::m_bHiddenInFOW`** | **`+0x0190` (`bool`)** | **核心公平性白名单开关**。已反汇编 `Entity_Client::Net_SerializeStateRead` (`0x000B01D0`) 实证：由服务端每个快照写入 1 bit 同步；`true` 表示当前处于战争迷雾中不可见，`false` 表示玩家小队可见。 |
| `Entity_Client::IsHiddenInFog()` | `RVA=0x0009D3F0` (8B, VIRT) | 汇编实证为 `movzx eax, byte ptr [rcx+190h]; ret`（直接返回 `m_bHiddenInFOW`）。 |
| `Human_Client::m_isSpotted` | `+0x0331` (`bool`) | 是否已被发现标记 |
| `Human_Client::m_partiallyVisible` | `+0x03A6` (`bool`) | 是否部分可见（微弱提示） |
| `Human_Client::m_isInDarkness` | `+0x03A5` (`bool`) | 是否处于黑暗区域 |
| `Human_Client::m_ghostFadeTime` | `+0x10B0` (`int32_t`) | 敌人脱离视野后的“最后已知残影”淡出计时 |
| `eFogOfWarVisibility` | Enum | `FOG_NORMAL=0`, `FOG_HIDDEN=1`, `FOG_HIDDEN_STATE=2`（门类使用）, `FOG_HIDDEN_INITIALLY=3`, `FOG_HIDDEN_FOREVER=4`, `FOG_FULL=5` |
| `Entity_Server::IsHiddenInFog()` | `RVA=0x002D9FC0` (80B, VIRT) | 仅作机理参考：检查 `+0x110 m_fogVisibility` 与 `+0x114 m_bEyesOnMe`（以及调试作弊标志 `0x1408B4676`）。**项目严禁通过 Server 对象读取敌情。** |
| `GameCommon::HasLineOfSight(...)` | `RVA=0x00241C80` (1584B) | `bool(Vector3&, Vector3&, float, Entity_Common*, uint32_t, bool)`，可用于客户端几何体 LOS 校验 |
| `FieldOfView_Server::Update(bool)` | `RVA=0x0030FE20` (4849B) | 服务端视野更新（参考） |

---

### 2.D 路径点与战术指令注入（LTCG 内联与 ABI 实证）

> **重要实证**：虽然二进制启用了 LTCG，导致部分薄封装函数被内联（`RVA=0`），但**所有核心路径编辑、网络事件发包与动作点同步函数均未被内联，且经汇编序言核实全部遵守标准 Win64 x64 ABI**。

- **已确认被内联（不可直接调用，须改用下表非内联核心函数）**：
  - `Human_Client::AddToPath`、`Human_Client::ResetPath`、`ActionWP_Client::RequestActionWaypointCreation(12 args)`、`ActionWP_Client::DeletePathFromHereOnward`（均 `RVA=0x0`）。

- **可用核心非内联指令接口（全部必须在主线程 `GameClient::Update` 内调用）**：

| 战术能力 | 推荐调用函数（已核实 RVA & 标准 x64 ABI） | 底层机制 |
| :--- | :--- | :--- |
| **暂停 / 恢复** | `GameClient::Pause(bool)` (`0x001A61A0`)<br>`GameClient::Resume(bool)` (`0x001A6210`)<br>`GameClient::TogglePlayPause()` (`0x001A5CE0`) | 发 `CCMD_PAUSE_GAME(8)` / `CCMD_RESUME_GAME(9)` |
| **清空 / 截断路径** | `Human_Client::DeletePathFromIndexOnward(int32_t idx, float x, float z, bool)` (`0x000C2E30`) | 内部调 `Path::DeletePathFromIndexOnward` (`0x001B8BD0`) 并通知服务端 |
| **增量绘制 / 注入路径点** | `Human_Client::StartPathEdit(int32_t, float, float)` (`0x000C2B20`)<br>`Path::AddToPath(Human_Client*, float, float, ...)` (`0x001B96D0`)<br>`Human_Client::FinishPathEdit(bool)` (`0x000C2C20`)<br>**或直接同步**：`Human_Client::NotifyServerOfPathModification(Waypoints&, int32_t, int32_t, int32_t, sActionWP*, bool)` (`0x000C2F30`) | 发可靠实体事件 `EV_HUMAN_PATH_MODIFY (0x21)` → 服务端 `Human_Server::OnPlayerModifedPath` (`0x002FB7B0`) |
| **创建任意动作点**（LookAt / 门交互 / 投掷物 / 破门 / 装填 / 蹲姿 / 等待 Go-Code 等） | 1. `Entity_Common::Net_AddReliableEvent(EV_HUMAN_REQUEST_WAYPOINT_CREATE /*0x22*/, eNetworkMask(0x0F))` (`0x00226390`)<br>2. `BitPacker::WriteBits(...)` (`0x002512A0`)<br>3. `sActionWP::Net_SerializeStateWrite(BitPacker&)` (`0x0020CC00`) | 与 `ActionWP_Client::RequestActionWaypointCreation` (`0x000A2410`) 实证一致，直达服务端 `Human_Server::OnPlayerRequestedWaypointCreation` (`0x002F8C30`)，自动完成合法性校验并回传 `ActionWP_Client` |
| **修改已有动作点 / 枪口朝向 / Go-Code / 删除** | `ActionWP_Client::OnSetLookAt(Vector2, uint32_t)` (`0x000A2770`)<br>`ActionWP_Client::OnChangeGoCode(eGoCode)` (`0x000A2660`)<br>`ActionWP_Client::OnChangeAction(eActionType, Inventory::eType, uint32_t)` (`0x000A18B0`)<br>`ActionWP_Client::OnDelete()` (`0x000A1830`) | 发 `EV_WAYPOINT_CHANGE_ACTION (0x15)` + `sActionWP::Net_SerializeStateWrite` |
| **触发 Go-Code** | `GameClient::ExecuteGoCode(int32_t)` (`0x001A6F90`) | `eGoCode`: `A=1, B=2, C=3, D=4`（会自动 Resume 并广播 `CCMD_EXECUTE_GOCODE=10`） |
| **ROE 切换** | `GameClient::StealthROEGlobalToggle()` (`0x001A99A0`)<br>`GameClient::StealthROEAllowShoot()` (`0x001A9B10`) | 潜行 / 允许开火控制 |

- **`sActionWP` 结构体布局（size `0x54`）**：
  `+0x00 eActionType type` | `+0x04 uint32_t targetId` | `+0x08 Vector3 direction` | `+0x14 Vector3 v1` | `+0x20 Vector3 v2` | `+0x2C Inventory::eType inventoryItem` | `+0x30 uint32_t ownerId` | `+0x34 uint32_t flags` | `+0x38 eGoCode gocode` | `+0x3C Vector3 origin` | `+0x48 int32_t wpIndex` | `+0x4C int32_t state` | `+0x50 int16_t waitForClearTime`。
- **关键 `eActionType` 值**：`RELOAD_WEAPON=1`, `SWITCH_WEAPON=2`, `LOOK_AT_DIR=4`, `LOOK_AT_DIR_LOCKED=5`, `LOOK_AT_POINT=6`, `WAIT_FOR_GOCODE=7`, `SPRINT_TOGGLE=8`, `CROUCH_TOGGLE=9`, `DOOR_KICK=20`, `DOOR_OPEN=21`, `DOOR_CLOSE=22`, `THROW_GRENADE=23`, `PLANT_EXPLOSIVES=24`, `WAITING_FOR_DETONATION=25`, `SPY_CAMERA=26`, `CROWBAR=27`, `DYNAMIC_HAMMER=29`, `PICK_LOCK=30`, `BREACHER_SHOTGUN=34`, `BOLT_CUTTER=35`, `TEC_TORCH=37`, `ARREST=41`, `EVACUATE_HOSTAGE=45`。

---

### 2.E 门、可破坏墙体、窗户与实时导航网格

- **`Door_Client`**（`typeList` @ **`RVA=0x008B5F18`**，size `0x200`）：
  - 继承 `Entity_Client`（`m_id +0x10`, `m_health +0x28`, `m_origin +0x6C`, `m_minWorld +0xD0`, `m_maxWorld +0xDC`, `m_bHiddenInFOW +0x190`）
  - `+0x01F0 bool m_bOpened` | `+0x01F1 bool m_bLocked` | `+0x01F2 bool m_canBeClosed`
  - `+0x01F4 int32_t m_totalBreachTime` | `+0x01F8 int32_t m_remainingBreachTime`
  - 门模板 `Door_Template`：`+0x100 eDoorType type`，`+0x104 bool locked`；若门被炸毁则 `m_health <= 0` 或 `EF_DELETE_ME` / 从 `typeList` 移除。
- **`Wall_Client`**（`typeList` @ **`RVA=0x008B6378`**，size `0x238`）：
  - `+0x01F0 WallTree* m_tree`（`+0x00 List<sWallNode*> trees`，`+0x18 List<sWallBreak> breaks` —— `sWallBreak` 记录炸墙破口点 `p`, `dir`, `len`）
  - `+0x01F8 List<List<Vector2>*> m_outlines`（已裁切门洞与爆破缺口的 2D 墙体多边形轮廓，收到 `EV_WALL_DESTROY=13` 后自动调用 `Rebuild` 更新！）
- **`Window_Client`**（`typeList` @ **`RVA=0x008B5FB8`**，size `0x1F0`）：配合模板 `window_glass`（`BasicEntity`，可被子弹击碎）。
- **运行时 0.25m 导航/掩体/视野网格 `Pathfinder`**（`GameClient->m_pPathfinder` @ `+0x0018`，size `0x3A9D8`）：
  - `+0x0000 int32_t m_width`（`= mapWidthMeters * 4`）
  - `+0x0004 int32_t m_height`（`= mapHeightMeters * 4`）
  - `+0x0010 uint32_t* m_cellFlags`（行主序 `cz * m_width + cx`）
  - 坐标换算（已反汇编 `Pathfinder::InitStart` 与 `Pathfinder::GetRawData_Safe` 实证，`__real@40800000 = 4.0f`）：
    - `cx = int(world.x * 4.0f + m_width / 2)`
    - `cz = int(world.z * 4.0f + m_height / 2)`
  - 单元格位掩码 `eCollisionFlags`：
    - `COL_WORLD=0x1` | `COL_SOLID=0x2` | **`COL_MOVEMENT_BLOCK=0x4`** | **`COL_VISION_BLOCK=0x8`** | **`COL_COVER=0x10`** | `COL_INACCESSIBLE=0x800`
    - 高 14 位（`cell & 0xFFFC0000`，即 `cell >> 18`）：占据该格的 `Entity` ID！

---

## 3. 地图 XML 抽样与坐标体系实证

### 3.1 存储位置
- 官方地图**不是**散落文件，而是无压缩打包于 `data/maps/data_store.zip`（共 474 项；随机图模块在 `data/maps_random/data_store.zip`）。
- 抽样验证关卡：`tuts/tut_basics.xml`（14m × 12m，108 实体）、`tiny_trouble_06.xml`（20m × 16m，193 实体）、`wooddoorsareeasy.xml`（16m × 9m，287 实体）。

### 3.2 坐标体系（XML 与引擎内存 100% 一致）
- **单位**：**米（meters）**。
- **轴向**：**3D X-Z 水平地面，Y 轴竖直向上**（地面 `Y = 0`）。所有 2D `Vector2`（路径点、墙体轮廓、`WallTree` 节点、`OnSetLookAt`、FOV 多边形）均对应 **`(X, Z)`**。
- **原点**：**地图正中心 `(0, 0)`**；对 `widthMeters × heightMeters` 地图，合法地面坐标约为 `X ∈ [-W/2, +W/2]`、`Z ∈ [-H/2, +H/2]`（外景装饰可略超出边界）。

### 3.3 典型 XML 标签结构样本
```xml
<Map name="@map_wooddoorsareeasy">
  <Scenario type="Abduction" numDeployableTroops="2" referenceWinTimeSeconds="20.999001" nightMission="false" />
  <Terrain widthMeters="16" heightMeters="9">...</Terrain>
  <Entities>
    <!-- 墙体：Branch 的 p0..pN 为相对 Entity pos/rot 的 2D (dx, dz) 局部坐标树 -->
    <Entity template="Wall" id="3" pos="-7.875 0 -4.375" rot="1 0 0 0 1 0 0 0 1">
      <Wall numTrees="1" numNodes="32">
        <Branch parent="0" p0="0 0" p1="6.875 0" p2="7.125 0" />
        <Branch parent="1" p3="6.875 2.75" p4="6.875 4.375" />
      </Wall>
    </Entity>
    <!-- 门 / 窗 / 部署点 / 掩体 / 撤离区：仅存 template 名、pos 与 3x3 rot 矩阵 -->
    <Entity template="door_wood_01" id="14" pos="-6.5 0 1.625" rot="1 0 0 0 1 0 0 0 1" group="1" />
    <Entity template="window_glass" id="111" pos="-7.875 0 -1" rot="0 0 1 0 1 0 -1 0 0" group="6" />
    <Entity template="Deploy Slot" id="58" pos="1.75 0.1 -2.25" rot="..." />
    <Entity template="coffee_table_02" id="308" pos="6.125 0.197 1.5" scale="0.9" rot="..." />
    <Entity template="RescueZone" id="362" pos="6.5 0.03 -3.0" rot="1 0 0 0 1 0 0 0 1" />
  </Entities>
</Map>
```

### 3.4 几何解析复杂度评估与架构反驳（Pushback）
- **纯离线解析 XML 的痛点（实证发现）**：
  1. 地图 XML 中的门、窗、桌椅/掩体只写 `template="..."`，其真实属性分散在 `data/entities/` 下 25 个 XML 文件中；
  2. 更关键的是，像 `table_wood_small_03` / `door_wood_01` 等实体模板**不在 XML 中写宽高尺寸**，其碰撞体与 AABB 来自 `.khm` 3D 模型（打包于 `data/models/.../data_store.zip`）；
  3. 离线 XML 无法覆盖随机生成器（RMG）地图，也无法自动反映运行时炸墙、破门后的门洞拓扑变化。
- **推荐升级方案**：由 C++ 薄壳 DLL 在进入关卡时直接从 **`GameClient->m_pPathfinder`（0.25m 精确阻挡/视野/掩体网格）+ `Wall_Client::m_outlines` + `Door_Client` / `Window_Client` 世界 AABB** 导出一次实时几何快照（并在炸墙/破门时增量刷新）；Python 战术几何器基于该精确网格与门窗实体做连通分量分割（Room Segmentation）构建“房间-门洞拓扑图”，复杂度低一个数量级且天然支持官方图、创意工坊图、RMG 图与动态破墙。

---

## 4. 通信通道与 `DoorKickers2_sandbox.exe` 隔离风险实证

### 4.1 沙盒机制实证（来自 `DoorKickers2_sandbox.exe` 导入表与字符串）
- `DoorKickers2_sandbox.exe` 调用 `USERENV.dll::CreateAppContainerProfile`、`DeriveAppContainerSidFromAppContainerName`、`UpdateProcThreadAttribute` 和 `CreateJobObjectA`，将 `DoorKickers2.exe` 置于 **Windows AppContainer**（Profile 名：`KillHouseGames.DoorKickers2.Sandbox`）中运行。
- 二进制字符串与导入分析表明：该沙盒仅显式授予游戏目录（只读）、`%LOCALAPPDATA%\KillHouseGames\DoorKickers2`（读写）、Steam IPC 对象与 `WinSta0` 的 ACL，**未声明任何网络能力（无 `internetClient` / `privateNetworkClientServer` 能力名）**。
- Windows AppContainer 默认策略：
  1. **直接阻断 `127.0.0.1` / `::1` 回环 TCP/HTTP 连接**（除非在系统级显式豁免且具备网络能力）；
  2. **阻断访问外部进程创建的普通 Named Pipe**（除非宿主机服务端显式附带允许 `ALL APPLICATION PACKAGES` (`S-1-15-2-1`) 的 DACL，且处理命名空间隔离）。

### 4.2 通信通道可行性结论与建议

| 方案 | 运行方式 | 可行性 | 结论与建议 |
| :--- | :--- | :--- | :--- |
| **方案 A（推荐开发期默认）**：`127.0.0.1` HTTP JSON | 直跑 `DoorKickers2.exe`（非沙盒） | **高（零阻塞）** | 自研开源 DLL 无第三方恶意风险；游戏仅弹窗提示但不强制拦截。开发调试最直观，可用 `httpx` / `curl` 直接验证接口。 |
| **方案 B（沙盒兼容备选）**：宿主侧 Named Pipe（显式 `S-1-15-2-1` DACL）或 `%LOCALAPPDATA%\KillHouseGames\DoorKickers2` 共享文件/内存映射 | `DoorKickers2_sandbox.exe`（AppContainer） | **中（需 Phase 1 实测）** | 若后续希望在官方沙盒下运行，需通过 `DoorKickers2_sandbox.exe --probe` 及实测验证 AppContainer 对外部 Pipe 或授权目录文件映射的连通性。 |
| **方案 C（否决）**：在沙盒内强开 `127.0.0.1` HTTP | `DoorKickers2_sandbox.exe` | **低 / 不推荐** | 受 AppContainer 无网络能力限制，强行绕过违背沙盒初衷。 |

---

## 5. Bridge HTTP JSON 接口契约（`127.0.0.1:18765`，Phase 1A + 1B 已真机验收）

> 统一 `Connection: close`，主线程队列超时 `1000ms` 返 `503`。只读 `/state`、`/geometry` 允许在 `CGAMESTATE_RUNNING && (GAMESTATE_RUNNING || GAMESTATE_ENDED)` 访问（其余返 `409`）；全部写入端点严格要求 `CGAMESTATE_RUNNING && GAMESTATE_RUNNING`（非回放），且目标干员强制校验 `Human_Client::IsPlayableHuman() == true`。

- **`GET /health`**：返回 `plugin_version`（当前 `0.2.1-phase35a`）、PE 时间戳核验结果、`m_state`/`m_game_state`/`m_game_flags`、`is_paused`、`resume_locked`、`first_unpause_done`、`is_deploying`、`is_replaying`、`unpause_blocked_by_tutorial`（绑定 `Tutorial_IsUnpauseBlocked`）、`update_ticks`、`auto_pause_events`、`max_run_ms`、`last_auto_pause` 及 `list_diag`（实证 `List<T>` 24B、`LinkedList<T>` 32B、`Equipment_Client` 88B、`sActionWP` 84B、`ROE` 2B）。主菜单阶段因 `GameClient::Update` 每帧无条件调用 `GameClient::UpdateGame`，故同样稳定返回 200。
- **`GET /state[?include_fov=1]`**：纯 Client 视角导出：
  - `mission`（新增 `game_state`、`game_state_name`、`mission_ended`、`map_end_reason`）
  - `auto_pause_on_new_enemy`、`auto_pause_events`、`max_run_ms`、`last_auto_pause`
  - `troopers`（含 `roe`、`path_points` 世界 XZ 列表、`action_waypoints` 来自 `ActionWP_Client::typeList` 按 `ownerId` 过滤含 `id/type/type_name/wp_index/origin/direction/v1/v2_x/target_id/inventory_slot/gocode/flags/disabled/triggered/invalid`、`inventory` 与可选 `fov_polygon`）
  - 严格 `!m_bHiddenInFOW` 过滤的 `visible_enemies` / `visible_others`、仅 `m_ghostFadeTime > 0` 的 `last_known_ghosts`、`doors`（Client 自动屏蔽迷雾后门状态）以及 Phase 3.5A 新增的 **`active_smokes`**（来自 `Projectile_Client::typeList` 且严格 `!m_bHiddenInFOW`，含 `id/owner_id/pos/radius_m/duration_ms/est_elapsed_ms/est_remaining_ms/status`）。
- **`GET /geometry`**：导出 `Pathfinder` 0.25m 静态掩码网格（仅保留 `0x081F` 静态位，已剥离高 14 位动态实体 ID）、`Wall_Client::m_outlines`、`Door_Client`/`Window_Client` 世界坐标与 AABB。
- **`POST /control/pause`**：接受 `{"paused"?: bool, "auto_pause_on_new_enemy"?: bool, "reset_seen_enemies"?: bool, "auto_pause_events"?: {"new_enemy"?: bool, "trooper_injured"?: bool, "trooper_path_done"?: bool, "mission_ended"?: bool}, "max_run_ms"?: int}`；主线程调用 `GameClient::Pause(client, true)` / `GameClient::Resume(client, true)`；支持 6 类事件自动暂停（`trooper_killed`、`new_visible_enemy`、`trooper_injured`、`trooper_path_done`、`mission_ended`、`max_run_ms`），其中 `trooper_killed` 由帧间存活己方 ID 差集捕获（受 `trooper_injured` 开关控制，防 `47 -> 0` 同帧失踪漏触发），`max_run_ms` 基于 `m_gameTime` 仿真毫秒计数并在每次解除暂停时重置基准。
- **`POST /trooper/{id}/path`**：接受 `{"points": [[x, z], ...], "auto_actions"?: bool}`；先清空原路径并发单次 `EV_HUMAN_PATH_MODIFY(op=2, start=0, count=0)`（空数组直接返回 `cleared: true`），非空则以干员当前 `m_origin` 调用 `StartPathEdit(0, x, z)` → ≤ 0.5m 子步喂入 `Path::AddToPath` + `Path::AddToPath_End` → 复位 `m_pathEditMode` → **仅发一次** `NotifyServerOfPathModification(0, finalCount)`；返回 `waypoint_count`、`path_start`、`path_end`、`blocked_by_entity`。
- **`POST /trooper/{id}/action`**：接受 `{"type": str|int, "wp_index"?: int, "pos"?: [x,z], "direction"?: [dx,dz], "v1"?: [x,z], "v2_x"?: float, "target_id"?: int, "inventory_slot"?: str|int, "gocode"?: "A".."D"|int}`；支持 `LOOK_AT_DIR`/`LOOK_AT_DIR_LOCKED`/`LOOK_AT_POINT`、`DOOR_OPEN`/`DOOR_KICK`/`DOOR_CLOSE`/`PLANT_EXPLOSIVES`/`CROWBAR`/`BREACHER_SHOTGUN`/`DYNAMIC_HAMMER`/`BOLT_CUTTER`/`TEC_TORCH`/`PICK_LOCK`、`THROW_GRENADE`、`WAIT_FOR_GOCODE`、`CROUCH_TOGGLE`/`SPRINT_TOGGLE`、`RELOAD_WEAPON` 等；强制校验 `target_id` 可见性与 ≤ 2.48m 距离门禁及 `inventory_slot` 装备类型/余量，经 `EV_HUMAN_REQUEST_WAYPOINT_CREATE (0x22)` 写出 1-bit `isTempBranch=0` + `sActionWP::Net_SerializeStateWrite`。
- **`POST /gocode/{code}`**：`code ∈ {A,B,C,D,1..4}`；统计匹配同步 `ActionWP_Client` 后调用 `GameClient::ExecuteGoCode(client, code)`（有匹配项时引擎内部自动调用 `Resume(true)` 并发送 `CCMD_EXECUTE_GOCODE`）。
- **`POST /control/roe`**：支持 `{"silent"?: bool, "always_wait"?: bool, "trooper_id"?: int, "toggle_silent"?: bool, "allow_shoot"?: bool}`，经 `EV_HUMAN_SET_ROE` / `StealthROEGlobalToggle` / `StealthROEAllowShoot` 生效并可在 `GET /state` 的 `troopers[].roe` 实时回读。

---

## 6. Phase 1B 反汇编与真机实证关键结论（不可遗忘）

1. **路径压缩与防重发铁律**：
   - `Utils::CompressContinuousWaypoints` 将路径按 ~0.765m 格量化并用 3-bit 8 邻域差分编码，不可把稀疏折线拐点直接塞入 `Waypoints`，必须经过 `Path::AddToPath`（`MoveAndSlide` + 1/15m 样条插值）；其 `actionBuf` 按 `(*outNumActions) % 32` 写入，调用方必须始终传入 32 元素 `sActionWP[32]` 缓冲。
   - `Human_Client::DeletePathFromIndexOnward` 在 `count <= 1` 时提前返回，彻底清空须直接调用 `Path::DeletePathFromIndexOnward(0, origin.x, origin.z, ...)` + `EV_HUMAN_PATH_MODIFY(op=2, start=0, count=0)`。
   - `Human_Client::FinishPathEdit(true)` 内部会对尾点发一次 `EV_HUMAN_PATH_MODIFY`，因此改为 `Path::AddToPath_End` + 复位 `m_pathEditMode=0` + 单次 `NotifyServerOfPathModification(0, finalCount)`，彻底杜绝重复发包。
2. **`EV_HUMAN_REQUEST_WAYPOINT_CREATE (0x22)` 线协议与服务端约束**：
   - 服务端读取顺序严格为 **1-bit `isTempBranch`（写 `0`）→ `sActionWP::Net_SerializeStateRead`**（漏写前置 1-bit 会导致整包位偏移损坏）。
   - `LOOK_AT_POINT` 直接把世界坐标 `(x, 0, z)` 写入 `direction`；`THROW_GRENADE` 使用 `v1`=落点、`direction`=瞄准点、`v2.x`=距离/力度；非墙/非 LookAt/非手雷目标超过 2.49m 会被服务端自动置 `FLAG_DISABLED`，缺失兼容装备会置 `FLAG_INVALID(0x10)`。
3. **`trooper_path_done` 防提前误暂停铁律（真机踹门实证）**：
   - 干员抵达末端动作点（如 `DOOR_KICK`/`DOOR_OPEN`）时，引擎在动作动画结束前就会清空剩余路径点；因此 `trooper_path_done` **严禁仅凭 `!hasRemainingPath` 判定**，必须同时满足 `m_currentCommand >= eHumanCommand::HUMAN_CMD_NUM_VALUES (42)`（已脱离 `OPEN_DOOR`/`WAIT`/`THROW_GRENADE`/`RELOAD` 等活动指令回归空闲）且无未触发/未禁用的交互类 `ActionWP_Client`。
4. **互动教学关解暂停硬锁**：前 3 关教学关（`tut_basics` 等含 `tutorialInteractive` 属性）存在 `Tutorial_IsUnpauseBlocked()` 硬锁，真机自动化回归测试应优先使用第 4 关 `wooddoorsareeasy.xml`（`WOOD DOORS ARE EASY`）或第 5 关 `alltogethernow.xml` 等常规单人关。
5. **Phase 3.5A 反汇编实证边界（烟雾云 & 不可中断命令）**：
   - **客户端烟雾实体**：`Projectile_Server::Detonate` 在 `effectRanges[i].smoke.duration > 0` 时保留 `Projectile_Server`/`Projectile_Client` 存活（跳过 `DestroySelf`）并置 `COL_VISION_BLOCK(0x8)`，客户端 `Projectile_Client::Net_ReceiveEvent` 起爆时清空 `m_pRenderObject2D` 与 `m_renderObjects`；`various.xml` 烟雾弹参数实证为 `radiusMeters=2.5`、`durationMSec=14300`。因此可零透视风险从 `Projectile_Client::typeList`（`!m_bHiddenInFOW`）导出 `active_smokes`。
   - **无客户端命令取消包**：`ActionWP_Client::OnDelete` 仅发 `EV_HUMAN_WAYPOINT_DELETE(0x23)`，`EV_HUMAN_PATH_MODIFY(op=2)` 仅调 `DeleteActionWaypoints`；`Human_Server::InterruptQueuedCommands` 为服务端私有函数且 `eEntityEvent` 不存在取消进行中 `EQUIP_ITEM`/`THROW_GRENADE` 的客户端事件。遵守公平红线严禁修改 `GameServer`，改由 MCP `plan()` 显式告警。
