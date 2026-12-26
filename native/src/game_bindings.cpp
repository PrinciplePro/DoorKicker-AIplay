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
dk2ml::Fn<bool()> Tutorial_IsUnpauseBlocked{"Tutorial_IsUnpauseBlocked", dk2ml::Optional};
dk2ml::Fn<bool(const void*)> HumanClient_IsPlayableHuman{"Human_Client::IsPlayableHuman"};

dk2ml::Global<DkLinkedListNode> HumanClient_typeList{"Human_Client::typeList"};
dk2ml::Global<DkLinkedListNode> DoorClient_typeList{"Door_Client::typeList"};
dk2ml::Global<DkLinkedListNode> WallClient_typeList{"Wall_Client::typeList"};
dk2ml::Global<DkLinkedListNode> WindowClient_typeList{"Window_Client::typeList"};

dk2ml::Field<int32_t> GameCommon_m_gameTime{"GameCommon", "m_gameTime"};
dk2ml::Field<void*> GameCommon_m_pPathfinder{"GameCommon", "m_pPathfinder"};
dk2ml::Field<void*> GameCommon_m_pMap{"GameCommon", "m_pMap"};
dk2ml::Field<int32_t> GameCommon_m_gameState{"GameCommon", "m_gameState"};
dk2ml::Field<uint32_t> GameCommon_m_gameFlags{"GameCommon", "m_gameFlags"};
dk2ml::Field<bool> GameCommon_m_isNightTime{"GameCommon", "m_isNightTime"};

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
dk2ml::Field<bool> HumanClient_m_partiallyVisible{"Human_Client", "m_partiallyVisible"};
dk2ml::Field<bool> HumanClient_m_isInDarkness{"Human_Client", "m_isInDarkness"};
dk2ml::Field<DkList<Vec2>> HumanClient_m_fov{"Human_Client", "m_fov"};
dk2ml::Field<bool> HumanClient_m_isAimingDownSights{"Human_Client", "m_isAimingDownSights"};
dk2ml::Field<uint8_t> HumanClient_m_inventory{"Human_Client", "m_inventory"};
dk2ml::Field<void*> HumanClient_m_pEquippedItem{"Human_Client", "m_pEquippedItem"};
dk2ml::Field<int32_t> HumanClient_m_equippedInventorySlot{"Human_Client", "m_equippedInventorySlot"};
dk2ml::Field<uint8_t> HumanClient_m_path{"Human_Client", "m_path"};
dk2ml::Field<int32_t> HumanClient_m_ghostFadeTime{"Human_Client", "m_ghostFadeTime"};

dk2ml::TypeSize EquipmentClient_size{"Equipment_Client"};
dk2ml::Field<void*> EquipmentClient_pItem{"Equipment_Client", "pItem"};
dk2ml::Field<int32_t> EquipmentClient_state{"Equipment_Client", "state"};
dk2ml::Field<int32_t> EquipmentClient_quantity{"Equipment_Client", "quantity"};
dk2ml::Field<int32_t> EquipmentTemplate_type{"Equipment_Template", "type"};
dk2ml::Field<DkHashedString> EquipmentTemplate_name{"Equipment_Template", "name"};

dk2ml::Field<uint8_t> Path_m_waypoints{"Path", "m_waypoints"};
dk2ml::Field<int32_t> Waypoints_m_iCurrentIndex{"Waypoints", "m_iCurrentIndex"};
dk2ml::Field<DkList<Vec3>> Waypoints_m_vPoints{"Waypoints", "m_vPoints"};

dk2ml::Field<DkLinkedListNode> DoorClient_linkType{"Door_Client", "linkType"};
dk2ml::Field<bool> DoorClient_m_bOpened{"Door_Client", "m_bOpened"};
dk2ml::Field<bool> DoorClient_m_bLocked{"Door_Client", "m_bLocked"};
dk2ml::Field<bool> DoorClient_m_canBeClosed{"Door_Client", "m_canBeClosed"};
dk2ml::Field<int32_t> DoorClient_m_totalBreachTime{"Door_Client", "m_totalBreachTime"};
dk2ml::Field<int32_t> DoorClient_m_remainingBreachTime{"Door_Client", "m_remainingBreachTime"};

dk2ml::Field<DkLinkedListNode> WallClient_linkType{"Wall_Client", "linkType"};
dk2ml::Field<DkList<DkList<Vec2>*>> WallClient_m_outlines{"Wall_Client", "m_outlines"};

dk2ml::Field<DkLinkedListNode> WindowClient_linkType{"Window_Client", "linkType"};

dk2ml::Field<int32_t> Pathfinder_m_width{"Pathfinder", "m_width"};
dk2ml::Field<int32_t> Pathfinder_m_height{"Pathfinder", "m_height"};
dk2ml::Field<uint32_t*> Pathfinder_m_cellFlags{"Pathfinder", "m_cellFlags"};

dk2ml::TypeSize ListVec2_size{"List<Vector2>"};
dk2ml::TypeSize LinkedListHuman_size{"LinkedList<Human_Client>"};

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

dk2ml::Enum Col_World{"eCollisionFlags", "COL_WORLD"};
dk2ml::Enum Col_Solid{"eCollisionFlags", "COL_SOLID"};
dk2ml::Enum Col_MovementBlock{"eCollisionFlags", "COL_MOVEMENT_BLOCK"};
dk2ml::Enum Col_VisionBlock{"eCollisionFlags", "COL_VISION_BLOCK"};
dk2ml::Enum Col_Cover{"eCollisionFlags", "COL_COVER"};
dk2ml::Enum Col_Inaccessible{"eCollisionFlags", "COL_INACCESSIBLE"};

} // namespace sym
} // namespace bridge
