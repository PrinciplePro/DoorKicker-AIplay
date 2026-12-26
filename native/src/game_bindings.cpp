#include "game_bindings.hpp"

#include <windows.h>

#include <algorithm>
#include <cstring>

namespace bridge {

namespace {

bool ReadPeTimestampFromMemory(HMODULE mod, uint32_t& outTimestamp)
{
    if (!mod) {
        return false;
    }
    const auto* base = reinterpret_cast<const uint8_t*>(mod);
    const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) {
        return false;
    }
    const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) {
        return false;
    }
    outTimestamp = nt->FileHeader.TimeDateStamp;
    return true;
}

bool ReadPeTimestampFromFile(const std::wstring& path, uint32_t& outTimestamp)
{
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        return false;
    }
    IMAGE_DOS_HEADER dos{};
    DWORD read = 0;
    bool ok = ReadFile(h, &dos, sizeof(dos), &read, nullptr) && read == sizeof(dos) &&
              dos.e_magic == IMAGE_DOS_SIGNATURE;
    if (ok) {
        LARGE_INTEGER pos{};
        pos.QuadPart = dos.e_lfanew;
        ok = SetFilePointerEx(h, pos, nullptr, FILE_BEGIN) != 0;
    }
    IMAGE_NT_HEADERS64 nt{};
    if (ok) {
        ok = ReadFile(h, &nt, sizeof(nt), &read, nullptr) && read == sizeof(nt) &&
             nt.Signature == IMAGE_NT_SIGNATURE;
    }
    CloseHandle(h);
    if (ok) {
        outTimestamp = nt.FileHeader.TimeDateStamp;
    }
    return ok;
}

} // namespace

bool CheckGameExeTimestamp(const DK2ML_API* api, uint32_t& outActualTimestamp, bool& outIsDryRun)
{
    outActualTimestamp = 0;
    outIsDryRun = false;

    // Inspect the actual host process executable (under symtest.exe, DoorKickers2.exe may also be mapped as an image).
    wchar_t hostPath[MAX_PATH] = {};
    const DWORD pathLen = GetModuleFileNameW(nullptr, hostPath, MAX_PATH);
    std::wstring hostName = (pathLen > 0) ? std::wstring(hostPath, pathLen) : std::wstring();
    const size_t slash = hostName.find_last_of(L"\\/");
    const std::wstring baseName = (slash == std::wstring::npos) ? hostName : hostName.substr(slash + 1);
    const bool hostedInGameExe = (_wcsicmp(baseName.c_str(), L"DoorKickers2.exe") == 0);

    if (hostedInGameExe) {
        if (!ReadPeTimestampFromMemory(GetModuleHandleW(nullptr), outActualTimestamp)) {
            api->Log("ERROR: failed to read PE header from loaded DoorKickers2.exe");
            return false;
        }
    } else {
        // Under symtest.exe dry run, host process is symtest.exe; verify the game exe on disk (read-only).
        outIsDryRun = true;
        const wchar_t* gameDir = api->GetGameDir();
        if (!gameDir || !gameDir[0]) {
            api->Log("ERROR: GetGameDir() returned empty path during dry run");
            return false;
        }
        std::wstring exePath = std::wstring(gameDir) + L"DoorKickers2.exe";
        if (!ReadPeTimestampFromFile(exePath, outActualTimestamp)) {
            api->Log("ERROR: failed to read PE header from %ls", exePath.c_str());
            return false;
        }
    }

    if (outActualTimestamp != kExpectedExeTimestamp) {
        api->Log("ERROR: DoorKickers2.exe PE TimeDateStamp mismatch: actual=0x%08X expected=0x%08X (refusing to hook)",
                 outActualTimestamp, kExpectedExeTimestamp);
        return false;
    }
    return true;
}

std::string SafeCString(const char* ptr, size_t maxLen)
{
    if (!ptr) {
        return {};
    }
    size_t n = 0;
    while (n < maxLen && ptr[n] != '\0') {
        ++n;
    }
    return std::string(ptr, n);
}

std::string SafeStaticString48(const DkStaticString48& s)
{
    return SafeCString(s.m_szString, sizeof(s.m_szString));
}

std::string SafeHashedString(const DkHashedString& s)
{
    return SafeCString(s.m_pString, 128);
}

namespace sym {

dk2ml::Global<void*> g_pGameClient{"g_pGameClient"};
dk2ml::Fn<void(void*, int32_t, const void*)> GameClient_UpdateGame{"GameClient::UpdateGame"};
dk2ml::Fn<void(void*)> GameClient_Dtor{"GameClient::~GameClient"};
dk2ml::Fn<void(void*, bool)> GameClient_Pause{"GameClient::Pause"};
dk2ml::Fn<void(void*, bool)> GameClient_Resume{"GameClient::Resume"};
dk2ml::Fn<void(void*, int32_t)> GameClient_ExecuteGoCode{"GameClient::ExecuteGoCode"};
dk2ml::Fn<void(void*)> GameClient_StealthROEGlobalToggle{"GameClient::StealthROEGlobalToggle"};
dk2ml::Fn<void(void*)> GameClient_StealthROEAllowShoot{"GameClient::StealthROEAllowShoot"};
dk2ml::Fn<bool()> Tutorial_IsUnpauseBlocked{"Tutorial_IsUnpauseBlocked", dk2ml::Optional};
dk2ml::Fn<bool(const void*)> HumanClient_IsPlayableHuman{"Human_Client::IsPlayableHuman"};

dk2ml::Fn<void(void*, int32_t, float, float)> HumanClient_StartPathEdit{"Human_Client::StartPathEdit"};
dk2ml::Fn<void(void*, bool)> HumanClient_FinishPathEdit{"Human_Client::FinishPathEdit"};
dk2ml::Fn<void(void*, int32_t, float, float, bool)> HumanClient_DeletePathFromIndexOnward{
    "Human_Client::DeletePathFromIndexOnward"};
dk2ml::Fn<void(void*, const void*, int32_t, int32_t, int32_t, const DkActionWP*, bool)>
    HumanClient_NotifyServerOfPathModification{"Human_Client::NotifyServerOfPathModification"};
dk2ml::Fn<void(void*, const void*, float, float, int32_t&, int32_t&, DkActionWP*, int32_t, int32_t&)> Path_AddToPath{
    "Path::AddToPath"};
dk2ml::Fn<void(void*)> Path_AddToPathEnd{"Path::AddToPath_End"};
dk2ml::Fn<void(void*, int32_t, float, float, bool&)> Path_DeletePathFromIndexOnward{"Path::DeletePathFromIndexOnward"};

dk2ml::Fn<void*(const void*, int32_t, int32_t)> EntityCommon_Net_AddReliableEvent{
    "Entity_Common::Net_AddReliableEvent"};
dk2ml::Fn<void(void*, int32_t, int32_t)> BitPacker_WriteBits{"BitPacker::WriteBits"};
dk2ml::Fn<void(void*, uint32_t)> BitPacker_WriteVarUInt{"BitPacker::WriteVarUInt"};
dk2ml::Fn<void(const DkActionWP*, void*)> ActionWP_Net_SerializeStateWrite{"sActionWP::Net_SerializeStateWrite"};

dk2ml::Global<DkLinkedListNode> HumanClient_typeList{"Human_Client::typeList"};
dk2ml::Global<DkLinkedListNode> DoorClient_typeList{"Door_Client::typeList"};
dk2ml::Global<DkLinkedListNode> WallClient_typeList{"Wall_Client::typeList"};
dk2ml::Global<DkLinkedListNode> WindowClient_typeList{"Window_Client::typeList"};
dk2ml::Global<DkLinkedListNode> ActionWPClient_typeList{"ActionWP_Client::typeList"};
dk2ml::Global<void*> ActionWPClient_s_potential{"ActionWP_Client::s_potential", dk2ml::Optional};
dk2ml::Global<DkLinkedListNode> ProjectileClient_typeList{"Projectile_Client::typeList"};

dk2ml::Field<int32_t> GameCommon_m_gameTime{"GameCommon", "m_gameTime"};
dk2ml::Field<void*> GameCommon_m_pPathfinder{"GameCommon", "m_pPathfinder"};
dk2ml::Field<void*> GameCommon_m_pMap{"GameCommon", "m_pMap"};
dk2ml::Field<int32_t> GameCommon_m_gameState{"GameCommon", "m_gameState"};
dk2ml::Field<uint32_t> GameCommon_m_gameFlags{"GameCommon", "m_gameFlags"};
dk2ml::Field<bool> GameCommon_m_isNightTime{"GameCommon", "m_isNightTime"};
dk2ml::Field<void*> GameCommon_m_entityPool{"GameCommon", "m_entityPool"};

dk2ml::Field<int32_t> GameClient_m_state{"GameClient", "m_state"};
dk2ml::Field<uint32_t> GameClient_m_flags{"GameClient", "m_flags"};
dk2ml::Field<uint8_t> GameClient_m_mapEndReason{"GameClient", "m_mapEndReason"};
dk2ml::Field<uint32_t> GameClient_m_clientTime{"GameClient", "m_clientTime"};
dk2ml::Field<uint32_t> GameClient_m_clientTimeDt{"GameClient", "m_clientTimeDt"};

dk2ml::Field<const char*> Map_m_szXMLFileName{"Map", "m_szXMLFileName"};
dk2ml::Field<const char*> Map_m_szName{"Map", "m_szName"};
dk2ml::Field<int32_t> Map_m_widthMeters{"Map", "m_widthMeters"};
dk2ml::Field<int32_t> Map_m_heightMeters{"Map", "m_heightMeters"};
dk2ml::Field<uint8_t> Map_m_scenario{"Map", "m_scenario"};
dk2ml::Field<int32_t> Scenario_type{"sScenario", "type"};
dk2ml::Field<int32_t> Scenario_numDeployableTroops{"sScenario", "numDeployableTroops"};
dk2ml::Field<bool> Scenario_nightMission{"sScenario", "nightMission"};

dk2ml::Field<uint32_t> EntityCommon_m_id{"Entity_Common", "m_id"};
dk2ml::Field<const char*> EntityCommon_m_szName{"Entity_Common", "m_szName"};
dk2ml::Field<void*> EntityCommon_m_pTemplate{"Entity_Common", "m_pTemplate"};
dk2ml::Field<float> EntityCommon_m_health{"Entity_Common", "m_health"};
dk2ml::Field<Vec3> EntityCommon_m_origin{"Entity_Common", "m_origin"};
dk2ml::Field<Vec3> EntityCommon_m_forward{"Entity_Common", "m_forward"};
dk2ml::Field<uint32_t> EntityCommon_m_flags{"Entity_Common", "m_flags"};
dk2ml::Field<Vec3> EntityCommon_m_minWorld{"Entity_Common", "m_minWorld"};
dk2ml::Field<Vec3> EntityCommon_m_maxWorld{"Entity_Common", "m_maxWorld"};

dk2ml::Field<DkHashedString> EntityTemplate_nameHash{"Entity_Template", "nameHash"};
dk2ml::Field<bool> EntityClient_m_bHiddenInFOW{"Entity_Client", "m_bHiddenInFOW"};
dk2ml::Field<void*> EntityClient_m_pRenderObject2D{"Entity_Client", "m_pRenderObject2D"};
dk2ml::Field<DkList<uint32_t>> EntityClient_m_renderObjects{"Entity_Client", "m_renderObjects"};

dk2ml::Field<int32_t> HumanTemplate_type{"Human_Template", "type"};
dk2ml::Field<DkStaticString48> HumanTemplate_unitName{"Human_Template", "unitName"};
dk2ml::Field<DkStaticString48> HumanTemplate_className{"Human_Template", "className"};

dk2ml::Field<DkLinkedListNode> HumanClient_linkType{"Human_Client", "linkType"};
dk2ml::Field<bool> HumanClient_m_needsRescue{"Human_Client", "m_needsRescue"};
dk2ml::Field<uint8_t> HumanClient_m_humanId{"Human_Client", "m_humanId"};
dk2ml::Field<DkStaticString48> HumanId_name{"sHumanId", "name"};
dk2ml::Field<bool> HumanClient_m_isCrouched{"Human_Client", "m_isCrouched"};
dk2ml::Field<bool> HumanClient_m_isSpotted{"Human_Client", "m_isSpotted"};
dk2ml::Field<bool> HumanClient_m_isSurrendered{"Human_Client", "m_isSurrendered"};
dk2ml::Field<bool> HumanClient_m_isControlable{"Human_Client", "m_isControlable"};
dk2ml::Field<bool> HumanClient_m_isSuppressed{"Human_Client", "m_isSuppressed"};
dk2ml::Field<bool> HumanClient_m_isPinned{"Human_Client", "m_isPinned"};
dk2ml::Field<bool> HumanClient_m_isBurning{"Human_Client", "m_isBurning"};
dk2ml::Field<Vec3> HumanClient_m_aimDirection{"Human_Client", "m_aimDirection"};
dk2ml::Field<Vec3> HumanClient_m_moveDirection{"Human_Client", "m_moveDirection"};
dk2ml::Field<Vec3> HumanClient_m_headDirection{"Human_Client", "m_headDirection"};
dk2ml::Field<float> HumanClient_m_moveSpeed{"Human_Client", "m_moveSpeed"};
dk2ml::Field<bool> HumanClient_m_sprinting{"Human_Client", "m_sprinting"};
dk2ml::Field<int32_t> HumanClient_m_currentCommand{"Human_Client", "m_currentCommand"};
dk2ml::Field<DkROE> HumanClient_m_roe{"Human_Client", "m_roe"};
dk2ml::Field<bool> HumanClient_m_partiallyVisible{"Human_Client", "m_partiallyVisible"};
dk2ml::Field<bool> HumanClient_m_isInDarkness{"Human_Client", "m_isInDarkness"};
dk2ml::Field<DkList<Vec2>> HumanClient_m_fov{"Human_Client", "m_fov"};
dk2ml::Field<bool> HumanClient_m_isAimingDownSights{"Human_Client", "m_isAimingDownSights"};
dk2ml::Field<uint8_t> HumanClient_m_inventory{"Human_Client", "m_inventory"};
dk2ml::Field<void*> HumanClient_m_pEquippedItem{"Human_Client", "m_pEquippedItem"};
dk2ml::Field<int32_t> HumanClient_m_equippedInventorySlot{"Human_Client", "m_equippedInventorySlot"};
dk2ml::Field<int32_t> HumanClient_m_pathEditMode{"Human_Client", "m_pathEditMode"};
dk2ml::Field<int32_t> HumanClient_m_pathEditBranchIndices{"Human_Client", "m_pathEditBranchIndices"};
dk2ml::Field<uint8_t> HumanClient_m_path{"Human_Client", "m_path"};
dk2ml::Field<int32_t> HumanClient_m_ghostFadeTime{"Human_Client", "m_ghostFadeTime"};

dk2ml::TypeSize EquipmentClient_size{"Equipment_Client"};
dk2ml::Field<void*> EquipmentClient_pItem{"Equipment_Client", "pItem"};
dk2ml::Field<int32_t> EquipmentClient_state{"Equipment_Client", "state"};
dk2ml::Field<int32_t> EquipmentClient_quantity{"Equipment_Client", "quantity"};
dk2ml::Field<int32_t> EquipmentTemplate_type{"Equipment_Template", "type"};
dk2ml::Field<DkHashedString> EquipmentTemplate_name{"Equipment_Template", "name"};

dk2ml::Field<uint8_t> Path_m_waypoints{"Path", "m_waypoints"};
dk2ml::Field<Vec2> Path_m_pathEndPoint{"Path", "m_pathEndPoint"};
dk2ml::Field<uint32_t> Path_m_pathBlockerEntity{"Path", "m_pathBlockerEntity"};
dk2ml::Field<int32_t> Waypoints_m_iCurrentIndex{"Waypoints", "m_iCurrentIndex"};
dk2ml::Field<DkList<Vec3>> Waypoints_m_vPoints{"Waypoints", "m_vPoints"};

dk2ml::Field<DkLinkedListNode> ActionWPClient_linkType{"ActionWP_Client", "linkType"};
dk2ml::Field<DkActionWP> ActionWPClient_m_action{"ActionWP_Client", "m_action"};

dk2ml::Field<DkLinkedListNode> DoorClient_linkType{"Door_Client", "linkType"};
dk2ml::Field<bool> DoorClient_m_bOpened{"Door_Client", "m_bOpened"};
dk2ml::Field<bool> DoorClient_m_bLocked{"Door_Client", "m_bLocked"};
dk2ml::Field<bool> DoorClient_m_canBeClosed{"Door_Client", "m_canBeClosed"};
dk2ml::Field<int32_t> DoorClient_m_totalBreachTime{"Door_Client", "m_totalBreachTime"};
dk2ml::Field<int32_t> DoorClient_m_remainingBreachTime{"Door_Client", "m_remainingBreachTime"};

dk2ml::Field<DkLinkedListNode> WallClient_linkType{"Wall_Client", "linkType"};
dk2ml::Field<DkList<DkList<Vec2>*>> WallClient_m_outlines{"Wall_Client", "m_outlines"};

dk2ml::Field<DkLinkedListNode> WindowClient_linkType{"Window_Client", "linkType"};

dk2ml::Field<DkLinkedListNode> ProjectileClient_linkType{"Projectile_Client", "linkType"};
dk2ml::Field<uint32_t> ProjectileClient_m_ownerId{"Projectile_Client", "m_ownerId"};
dk2ml::Field<void*> ProjectileClient_m_pProjectileParams{"Projectile_Client", "m_pProjectileParams"};
dk2ml::Field<uint8_t> ProjectileParams_effectRanges{"ProjectileParams", "effectRanges"};
dk2ml::Field<int32_t> ProjectileParams_numEffectRanges{"ProjectileParams", "numEffectRanges"};
dk2ml::TypeSize EffectRange_size{"ProjectileParams::sEffectRange"};
dk2ml::Field<float> EffectRange_radiusMeters{"ProjectileParams::sEffectRange", "radiusMeters"};
dk2ml::Field<uint8_t> EffectRange_smoke{"ProjectileParams::sEffectRange", "smoke"};
dk2ml::Field<int32_t> SmokeEffect_duration{"ProjectileParams::sSmokeEffect", "duration"};

dk2ml::Field<int32_t> Pathfinder_m_width{"Pathfinder", "m_width"};
dk2ml::Field<int32_t> Pathfinder_m_height{"Pathfinder", "m_height"};
dk2ml::Field<uint32_t*> Pathfinder_m_cellFlags{"Pathfinder", "m_cellFlags"};

dk2ml::TypeSize ListVec2_size{"List<Vector2>"};
dk2ml::TypeSize LinkedListHuman_size{"LinkedList<Human_Client>"};
dk2ml::TypeSize ActionWP_size{"sActionWP"};
dk2ml::TypeSize ROE_size{"ROE"};

dk2ml::Enum CGameState_Running{"GameClient::eCGameState", "CGAMESTATE_RUNNING"};
dk2ml::Enum CGameState_MainMenu{"GameClient::eCGameState", "CGAMESTATE_MAIN_MENU"};
dk2ml::Enum CGameState_Loading{"GameClient::eCGameState", "CGAMESTATE_LOADING"};

dk2ml::Enum GameState_NotRunning{"GameCommon::eGameState", "GAMESTATE_NOT_RUNNING"};
dk2ml::Enum GameState_Running{"GameCommon::eGameState", "GAMESTATE_RUNNING"};
dk2ml::Enum GameState_Ended{"GameCommon::eGameState", "GAMESTATE_ENDED"};

dk2ml::Enum GameFlag_ResumeLock{"GameCommon::eGameFlags", "GAMEFLAG_RESUME_LOCK"};
dk2ml::Enum GameFlag_Paused{"GameCommon::eGameFlags", "GAMEFLAG_PAUSED"};
dk2ml::Enum GameFlag_Deploy{"GameCommon::eGameFlags", "GAMEFLAG_DEPLOY"};
dk2ml::Enum GameFlag_FirstUnpause{"GameCommon::eGameFlags", "GAMEFLAG_FIRST_UNPAUSE"};
dk2ml::Enum GameFlag_Slowmo{"GameCommon::eGameFlags", "GAMEFLAG_SLOWMO"};
dk2ml::Enum GameFlag_AlarmSounded{"GameCommon::eGameFlags", "GAMEFLAG_ALARM_SOUNDED"};
dk2ml::Enum GameFlag_CombatStarted{"GameCommon::eGameFlags", "GAMEFLAG_COMBAT_STARTED"};

dk2ml::Enum HumanType_GoodGuy{"eHumanType", "HUMAN_GOODGUY"};
dk2ml::Enum HumanType_BadGuy{"eHumanType", "HUMAN_BADGUY"};
dk2ml::Enum HumanType_Hostage{"eHumanType", "HUMAN_HOSTAGE"};
dk2ml::Enum HumanType_Civilian{"eHumanType", "HUMAN_CIVILIAN"};
dk2ml::Enum HumanType_Rescued{"eHumanType", "HUMAN_RESCUED"};

dk2ml::Enum EntityFlag_DeleteMe{"Entity_Common::eEntityFlags", "EF_DELETE_ME"};
dk2ml::Enum Inventory_NumValues{"Inventory::eType", "NUM_VALUES"};
dk2ml::Enum HumanCmd_Wait{"eHumanCommand", "HUMAN_CMD_WAIT"};
dk2ml::Enum HumanCmd_NumValues{"eHumanCommand", "HUMAN_CMD_NUM_VALUES"};

dk2ml::Enum Col_World{"eCollisionFlags", "COL_WORLD"};
dk2ml::Enum Col_Solid{"eCollisionFlags", "COL_SOLID"};
dk2ml::Enum Col_MovementBlock{"eCollisionFlags", "COL_MOVEMENT_BLOCK"};
dk2ml::Enum Col_VisionBlock{"eCollisionFlags", "COL_VISION_BLOCK"};
dk2ml::Enum Col_Cover{"eCollisionFlags", "COL_COVER"};
dk2ml::Enum Col_Inaccessible{"eCollisionFlags", "COL_INACCESSIBLE"};

dk2ml::Enum EntityEvent_HumanPathModify{"Entity_Common::eEntityEvent", "EV_HUMAN_PATH_MODIFY"};
dk2ml::Enum EntityEvent_HumanRequestWaypointCreate{"Entity_Common::eEntityEvent", "EV_HUMAN_REQUEST_WAYPOINT_CREATE"};
dk2ml::Enum EntityEvent_HumanWaypointDelete{"Entity_Common::eEntityEvent", "EV_HUMAN_WAYPOINT_DELETE"};
dk2ml::Enum EntityEvent_HumanRoeAllowShoot{"Entity_Common::eEntityEvent", "EV_HUMAN_ROE_ALLOW_SHOOT"};
dk2ml::Enum EntityEvent_HumanSetRoe{"Entity_Common::eEntityEvent", "EV_HUMAN_SET_ROE"};
dk2ml::Enum NetworkMask_All{"eNetworkMask", "NET_ALL"};

dk2ml::Enum GoCode_None{"eGoCode", "GOCODE_NONE"};
dk2ml::Enum GoCode_A{"eGoCode", "GOCODE_A"};
dk2ml::Enum GoCode_B{"eGoCode", "GOCODE_B"};
dk2ml::Enum GoCode_C{"eGoCode", "GOCODE_C"};
dk2ml::Enum GoCode_D{"eGoCode", "GOCODE_D"};
dk2ml::Enum GoCode_WaitForClear{"eGoCode", "GOCODE_WAIT_FOR_CLEAR"};
dk2ml::Enum GoCode_WaitInPlace{"eGoCode", "GOCODE_WAIT_IN_PLACE"};

dk2ml::Enum ActionFlag_Disabled{"eActionWaypointFlags", "FLAG_DISABLED"};
dk2ml::Enum ActionFlag_Triggered{"eActionWaypointFlags", "FLAG_TRIGGERED"};
dk2ml::Enum ActionFlag_Locked{"eActionWaypointFlags", "FLAG_LOCKED"};
dk2ml::Enum ActionFlag_Orphan{"eActionWaypointFlags", "FLAG_ORPHAN"};
dk2ml::Enum ActionFlag_Invalid{"eActionWaypointFlags", "FLAG_INVALID"};

dk2ml::Enum Action_Ignore{"eActionType", "ACTION_IGNORE"};
dk2ml::Enum Action_ReloadWeapon{"eActionType", "ACTION_RELOAD_WEAPON"};
dk2ml::Enum Action_SwitchWeapon{"eActionType", "ACTION_SWITCH_WEAPON"};
dk2ml::Enum Action_LookAtDir{"eActionType", "ACTION_LOOK_AT_DIR"};
dk2ml::Enum Action_LookAtDirLocked{"eActionType", "ACTION_LOOK_AT_DIR_LOCKED"};
dk2ml::Enum Action_LookAtPoint{"eActionType", "ACTION_LOOK_AT_POINT"};
dk2ml::Enum Action_WaitForGoCode{"eActionType", "ACTION_WAIT_FOR_GOCODE"};
dk2ml::Enum Action_SprintToggle{"eActionType", "ACTION_SPRINT_TOGGLE"};
dk2ml::Enum Action_CrouchToggle{"eActionType", "ACTION_CROUCH_TOGGLE"};
dk2ml::Enum Action_GoSilentToggle{"eActionType", "ACTION_GO_SILENT_TOGGLE"};
dk2ml::Enum Action_AlwaysWaitToggle{"eActionType", "ACTION_ALWAYS_WAIT_TOGGLE"};
dk2ml::Enum Action_SpeedSyncToggle{"eActionType", "ACTION_SPEED_SYNC_TOGGLE"};
dk2ml::Enum Action_DoorKick{"eActionType", "ACTION_DOOR_KICK"};
dk2ml::Enum Action_DoorOpen{"eActionType", "ACTION_DOOR_OPEN"};
dk2ml::Enum Action_DoorClose{"eActionType", "ACTION_DOOR_CLOSE"};
dk2ml::Enum Action_ThrowGrenade{"eActionType", "ACTION_THROW_GRENADE"};
dk2ml::Enum Action_PlantExplosives{"eActionType", "ACTION_PLANT_EXPLOSIVES"};
dk2ml::Enum Action_WaitingForDetonation{"eActionType", "ACTION_WAITING_FOR_DETONATION"};
dk2ml::Enum Action_SpyCamera{"eActionType", "ACTION_SPY_CAMERA"};
dk2ml::Enum Action_Crowbar{"eActionType", "ACTION_CROWBAR"};
dk2ml::Enum Action_DynamicHammer{"eActionType", "ACTION_DYNAMIC_HAMMER"};
dk2ml::Enum Action_PickLock{"eActionType", "ACTION_PICK_LOCK"};
dk2ml::Enum Action_BreacherShotgun{"eActionType", "ACTION_BREACHER_SHOTGUN"};
dk2ml::Enum Action_BoltCutter{"eActionType", "ACTION_BOLT_CUTTER"};
dk2ml::Enum Action_TecTorch{"eActionType", "ACTION_TEC_TORCH"};
dk2ml::Enum Action_TimebombDefuse{"eActionType", "ACTION_TIMEBOMB_DEFUSE"};
dk2ml::Enum Action_Sabotage{"eActionType", "ACTION_SABOTAGE"};
dk2ml::Enum Action_Interact{"eActionType", "ACTION_INTERACT"};
dk2ml::Enum Action_Arrest{"eActionType", "ACTION_ARREST"};
dk2ml::Enum Action_EvacuateHostage{"eActionType", "ACTION_EVACUATE_HOSTAGE"};

} // namespace sym
} // namespace bridge
