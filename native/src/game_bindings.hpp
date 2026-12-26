#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

#include "dk2ml.hpp"

namespace bridge {

// Verified exact POD layouts against DoorKickers2.pdb via symtest --type (Rule R7)
struct Vec2 {
    float x;
    float y;
};
static_assert(sizeof(Vec2) == 8, "Vector2 size mismatch");

struct Vec3 {
    float x;
    float y;
    float z;
};
static_assert(sizeof(Vec3) == 12, "Vector3 size mismatch");

struct DkHashedString {
    const char* m_pString;
    uint32_t m_hash;
    uint32_t _pad;
};
static_assert(sizeof(DkHashedString) == 16, "HashedString size mismatch");

struct DkStaticString48 {
    char m_szString[48];
    uint32_t m_hash;
};
static_assert(sizeof(DkStaticString48) == 52, "StaticString<48> size mismatch");

template <typename T> struct DkList {
    int32_t m_size;     // Capacity (verified via List<Vector2>::Reserve/Add disasm)
    uint32_t _pad0;
    T* m_list;          // Data buffer
    int32_t m_elements; // Active element count
    uint8_t m_bUserMemory;
    uint8_t _pad1[3];
};
static_assert(sizeof(DkList<Vec2>) == 24, "List<T> size mismatch");
static_assert(offsetof(DkList<Vec2>, m_list) == 8, "List<T>::m_list offset mismatch");
static_assert(offsetof(DkList<Vec2>, m_elements) == 16, "List<T>::m_elements offset mismatch");
static_assert(offsetof(DkList<Vec2>, m_bUserMemory) == 20, "List<T>::m_bUserMemory offset mismatch");

struct DkLinkedListNode {
    DkLinkedListNode* head;
    DkLinkedListNode* next;
    DkLinkedListNode* prev;
    void* owner;
};
static_assert(sizeof(DkLinkedListNode) == 32, "LinkedList<T> size mismatch");

// Expected PE TimeDateStamp for DoorKickers2.exe v1.16.00 (2026-12-23 11:16:56 UTC)
inline constexpr uint32_t kExpectedExeTimestamp = 0x6B2BADA8u;

bool CheckGameExeTimestamp(const DK2ML_API* api, uint32_t& outActualTimestamp, bool& outIsDryRun);

std::string SafeCString(const char* ptr, size_t maxLen = 256);
std::string SafeStaticString48(const DkStaticString48& s);
std::string SafeHashedString(const DkHashedString& s);

namespace sym {

// Globals & functions (Rule R2/R3/R4: resolved by name via dk2ml::ResolveAll)
extern dk2ml::Global<void*> g_pGameClient;
extern dk2ml::Fn<void(void*, int32_t, const void*)> GameClient_UpdateGame;
extern dk2ml::Fn<void(void*)> GameClient_Dtor;
extern dk2ml::Fn<void(void*, bool)> GameClient_Pause;
extern dk2ml::Fn<void(void*, bool)> GameClient_Resume;
extern dk2ml::Fn<bool()> Tutorial_IsUnpauseBlocked;
extern dk2ml::Fn<bool(const void*)> HumanClient_IsPlayableHuman;

extern dk2ml::Global<DkLinkedListNode> HumanClient_typeList;
extern dk2ml::Global<DkLinkedListNode> DoorClient_typeList;
extern dk2ml::Global<DkLinkedListNode> WallClient_typeList;
extern dk2ml::Global<DkLinkedListNode> WindowClient_typeList;

// GameCommon fields
extern dk2ml::Field<int32_t> GameCommon_m_gameTime;
extern dk2ml::Field<void*> GameCommon_m_pPathfinder;
extern dk2ml::Field<void*> GameCommon_m_pMap;
extern dk2ml::Field<int32_t> GameCommon_m_gameState;
extern dk2ml::Field<uint32_t> GameCommon_m_gameFlags;
extern dk2ml::Field<bool> GameCommon_m_isNightTime;

// GameClient fields
extern dk2ml::Field<int32_t> GameClient_m_state;
extern dk2ml::Field<uint32_t> GameClient_m_flags;
extern dk2ml::Field<uint8_t> GameClient_m_mapEndReason;
extern dk2ml::Field<uint32_t> GameClient_m_clientTime;
extern dk2ml::Field<uint32_t> GameClient_m_clientTimeDt;

// Map & sScenario fields
extern dk2ml::Field<const char*> Map_m_szXMLFileName;
extern dk2ml::Field<const char*> Map_m_szName;
extern dk2ml::Field<int32_t> Map_m_widthMeters;
extern dk2ml::Field<int32_t> Map_m_heightMeters;
extern dk2ml::Field<uint8_t> Map_m_scenario;
extern dk2ml::Field<int32_t> Scenario_type;
extern dk2ml::Field<int32_t> Scenario_numDeployableTroops;
extern dk2ml::Field<bool> Scenario_nightMission;

// Entity_Common / Entity_Template / Entity_Client fields
extern dk2ml::Field<uint32_t> EntityCommon_m_id;
extern dk2ml::Field<const char*> EntityCommon_m_szName;
extern dk2ml::Field<void*> EntityCommon_m_pTemplate;
extern dk2ml::Field<float> EntityCommon_m_health;
extern dk2ml::Field<Vec3> EntityCommon_m_origin;
extern dk2ml::Field<Vec3> EntityCommon_m_forward;
extern dk2ml::Field<uint32_t> EntityCommon_m_flags;
extern dk2ml::Field<Vec3> EntityCommon_m_minWorld;
extern dk2ml::Field<Vec3> EntityCommon_m_maxWorld;

extern dk2ml::Field<DkHashedString> EntityTemplate_nameHash;
extern dk2ml::Field<bool> EntityClient_m_bHiddenInFOW;

// Human_Template / Human_Client / sHumanId fields
extern dk2ml::Field<int32_t> HumanTemplate_type;
extern dk2ml::Field<DkStaticString48> HumanTemplate_unitName;
extern dk2ml::Field<DkStaticString48> HumanTemplate_className;

extern dk2ml::Field<DkLinkedListNode> HumanClient_linkType;
extern dk2ml::Field<bool> HumanClient_m_needsRescue;
extern dk2ml::Field<uint8_t> HumanClient_m_humanId;
extern dk2ml::Field<DkStaticString48> HumanId_name;
extern dk2ml::Field<bool> HumanClient_m_isCrouched;
extern dk2ml::Field<bool> HumanClient_m_isSpotted;
extern dk2ml::Field<bool> HumanClient_m_isSurrendered;
extern dk2ml::Field<bool> HumanClient_m_isControlable;
extern dk2ml::Field<bool> HumanClient_m_isSuppressed;
extern dk2ml::Field<bool> HumanClient_m_isPinned;
extern dk2ml::Field<bool> HumanClient_m_isBurning;
extern dk2ml::Field<Vec3> HumanClient_m_aimDirection;
extern dk2ml::Field<Vec3> HumanClient_m_moveDirection;
extern dk2ml::Field<Vec3> HumanClient_m_headDirection;
extern dk2ml::Field<float> HumanClient_m_moveSpeed;
extern dk2ml::Field<bool> HumanClient_m_sprinting;
extern dk2ml::Field<int32_t> HumanClient_m_currentCommand;
extern dk2ml::Field<bool> HumanClient_m_partiallyVisible;
extern dk2ml::Field<bool> HumanClient_m_isInDarkness;
extern dk2ml::Field<DkList<Vec2>> HumanClient_m_fov;
extern dk2ml::Field<bool> HumanClient_m_isAimingDownSights;
extern dk2ml::Field<uint8_t> HumanClient_m_inventory;
extern dk2ml::Field<void*> HumanClient_m_pEquippedItem;
extern dk2ml::Field<int32_t> HumanClient_m_equippedInventorySlot;
extern dk2ml::Field<uint8_t> HumanClient_m_path;
extern dk2ml::Field<int32_t> HumanClient_m_ghostFadeTime;

// Equipment_Client / Equipment_Template / Path / Waypoints
extern dk2ml::TypeSize EquipmentClient_size;
extern dk2ml::Field<void*> EquipmentClient_pItem;
extern dk2ml::Field<int32_t> EquipmentClient_state;
extern dk2ml::Field<int32_t> EquipmentClient_quantity;
extern dk2ml::Field<int32_t> EquipmentTemplate_type;
extern dk2ml::Field<DkHashedString> EquipmentTemplate_name;

extern dk2ml::Field<uint8_t> Path_m_waypoints;
extern dk2ml::Field<int32_t> Waypoints_m_iCurrentIndex;
extern dk2ml::Field<DkList<Vec3>> Waypoints_m_vPoints;

// Door_Client / Wall_Client / Window_Client / Pathfinder
extern dk2ml::Field<DkLinkedListNode> DoorClient_linkType;
extern dk2ml::Field<bool> DoorClient_m_bOpened;
extern dk2ml::Field<bool> DoorClient_m_bLocked;
extern dk2ml::Field<bool> DoorClient_m_canBeClosed;
extern dk2ml::Field<int32_t> DoorClient_m_totalBreachTime;
extern dk2ml::Field<int32_t> DoorClient_m_remainingBreachTime;

extern dk2ml::Field<DkLinkedListNode> WallClient_linkType;
extern dk2ml::Field<DkList<DkList<Vec2>*>> WallClient_m_outlines;

extern dk2ml::Field<DkLinkedListNode> WindowClient_linkType;

extern dk2ml::Field<int32_t> Pathfinder_m_width;
extern dk2ml::Field<int32_t> Pathfinder_m_height;
extern dk2ml::Field<uint32_t*> Pathfinder_m_cellFlags;

// TypeSize verification guards
extern dk2ml::TypeSize ListVec2_size;
extern dk2ml::TypeSize LinkedListHuman_size;

// Enumerators
extern dk2ml::Enum CGameState_Running;
extern dk2ml::Enum CGameState_MainMenu;
extern dk2ml::Enum CGameState_Loading;

extern dk2ml::Enum GameState_NotRunning;
extern dk2ml::Enum GameState_Running;
extern dk2ml::Enum GameState_Ended;

extern dk2ml::Enum GameFlag_ResumeLock;
extern dk2ml::Enum GameFlag_Paused;
extern dk2ml::Enum GameFlag_Deploy;
extern dk2ml::Enum GameFlag_FirstUnpause;
extern dk2ml::Enum GameFlag_Slowmo;
extern dk2ml::Enum GameFlag_AlarmSounded;
extern dk2ml::Enum GameFlag_CombatStarted;

extern dk2ml::Enum HumanType_GoodGuy;
extern dk2ml::Enum HumanType_BadGuy;
extern dk2ml::Enum HumanType_Hostage;
extern dk2ml::Enum HumanType_Civilian;
extern dk2ml::Enum HumanType_Rescued;

extern dk2ml::Enum EntityFlag_DeleteMe;
extern dk2ml::Enum Inventory_NumValues;

extern dk2ml::Enum Col_World;
extern dk2ml::Enum Col_Solid;
extern dk2ml::Enum Col_MovementBlock;
extern dk2ml::Enum Col_VisionBlock;
extern dk2ml::Enum Col_Cover;
extern dk2ml::Enum Col_Inaccessible;

} // namespace sym
} // namespace bridge
