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

// Verified exact layout against DoorKickers2.pdb via symtest --type sActionWP (84 bytes)
struct DkActionWP {
    int32_t type;             // +0x00 eActionType
    uint32_t targetId;        // +0x04
    Vec3 direction;           // +0x08
    Vec3 v1;                  // +0x14
    Vec3 v2;                  // +0x20
    int32_t inventoryItem;    // +0x2C Inventory::eType
    uint32_t ownerId;         // +0x30
    uint32_t flags;           // +0x34 eActionWaypointFlags
    int32_t gocode;           // +0x38 eGoCode
    Vec3 origin;              // +0x3C
    int32_t wpIndex;          // +0x48
    int32_t state;            // +0x4C
    int16_t waitForClearTime; // +0x50
    int16_t _pad;             // +0x52
};
static_assert(sizeof(DkActionWP) == 84, "sActionWP size mismatch");
static_assert(offsetof(DkActionWP, direction) == 8, "sActionWP::direction offset mismatch");
static_assert(offsetof(DkActionWP, inventoryItem) == 44, "sActionWP::inventoryItem offset mismatch");
static_assert(offsetof(DkActionWP, ownerId) == 48, "sActionWP::ownerId offset mismatch");
static_assert(offsetof(DkActionWP, gocode) == 56, "sActionWP::gocode offset mismatch");
static_assert(offsetof(DkActionWP, origin) == 60, "sActionWP::origin offset mismatch");
static_assert(offsetof(DkActionWP, wpIndex) == 72, "sActionWP::wpIndex offset mismatch");

// Verified exact layout against DoorKickers2.pdb via symtest --type ROE (2 bytes)
struct DkROE {
    uint8_t silent;
    uint8_t alwaysWait;
};
static_assert(sizeof(DkROE) == 2, "ROE size mismatch");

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
extern dk2ml::Fn<void(void*, int32_t)> GameClient_ExecuteGoCode;
extern dk2ml::Fn<void(void*)> GameClient_StealthROEGlobalToggle;
extern dk2ml::Fn<void(void*)> GameClient_StealthROEAllowShoot;
extern dk2ml::Fn<bool()> Tutorial_IsUnpauseBlocked;
extern dk2ml::Fn<bool(const void*)> HumanClient_IsPlayableHuman;

// Path & ActionWP write functions (verified Win64 x64 ABI via dumpbin)
extern dk2ml::Fn<void(void*, int32_t, float, float)> HumanClient_StartPathEdit;
extern dk2ml::Fn<void(void*, bool)> HumanClient_FinishPathEdit;
extern dk2ml::Fn<void(void*, int32_t, float, float, bool)> HumanClient_DeletePathFromIndexOnward;
extern dk2ml::Fn<void(void*, const void*, int32_t, int32_t, int32_t, const DkActionWP*, bool)>
    HumanClient_NotifyServerOfPathModification;
extern dk2ml::Fn<void(void*, const void*, float, float, int32_t&, int32_t&, DkActionWP*, int32_t, int32_t&)>
    Path_AddToPath;
extern dk2ml::Fn<void(void*)> Path_AddToPathEnd;
extern dk2ml::Fn<void(void*, int32_t, float, float, bool&)> Path_DeletePathFromIndexOnward;

extern dk2ml::Fn<void*(const void*, int32_t, int32_t)> EntityCommon_Net_AddReliableEvent;
extern dk2ml::Fn<void(void*, int32_t, int32_t)> BitPacker_WriteBits;
extern dk2ml::Fn<void(void*, uint32_t)> BitPacker_WriteVarUInt;
extern dk2ml::Fn<void(const DkActionWP*, void*)> ActionWP_Net_SerializeStateWrite;

extern dk2ml::Global<DkLinkedListNode> HumanClient_typeList;
extern dk2ml::Global<DkLinkedListNode> DoorClient_typeList;
extern dk2ml::Global<DkLinkedListNode> WallClient_typeList;
extern dk2ml::Global<DkLinkedListNode> WindowClient_typeList;
extern dk2ml::Global<DkLinkedListNode> ActionWPClient_typeList;
extern dk2ml::Global<void*> ActionWPClient_s_potential;
extern dk2ml::Global<DkLinkedListNode> ProjectileClient_typeList;

// GameCommon fields
extern dk2ml::Field<int32_t> GameCommon_m_gameTime;
extern dk2ml::Field<void*> GameCommon_m_pPathfinder;
extern dk2ml::Field<void*> GameCommon_m_pMap;
extern dk2ml::Field<int32_t> GameCommon_m_gameState;
extern dk2ml::Field<uint32_t> GameCommon_m_gameFlags;
extern dk2ml::Field<bool> GameCommon_m_isNightTime;
extern dk2ml::Field<void*> GameCommon_m_entityPool;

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
extern dk2ml::Field<void*> EntityClient_m_pRenderObject2D;
extern dk2ml::Field<DkList<uint32_t>> EntityClient_m_renderObjects;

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
extern dk2ml::Field<DkROE> HumanClient_m_roe;
extern dk2ml::Field<bool> HumanClient_m_partiallyVisible;
extern dk2ml::Field<bool> HumanClient_m_isInDarkness;
extern dk2ml::Field<DkList<Vec2>> HumanClient_m_fov;
extern dk2ml::Field<bool> HumanClient_m_isAimingDownSights;
extern dk2ml::Field<uint8_t> HumanClient_m_inventory;
extern dk2ml::Field<void*> HumanClient_m_pEquippedItem;
extern dk2ml::Field<int32_t> HumanClient_m_equippedInventorySlot;
extern dk2ml::Field<int32_t> HumanClient_m_pathEditMode;
extern dk2ml::Field<int32_t> HumanClient_m_pathEditBranchIndices;
extern dk2ml::Field<uint8_t> HumanClient_m_path;
extern dk2ml::Field<int32_t> HumanClient_m_ghostFadeTime;

// Equipment_Client / Equipment_Template / Path / Waypoints / ActionWP_Client
extern dk2ml::TypeSize EquipmentClient_size;
extern dk2ml::Field<void*> EquipmentClient_pItem;
extern dk2ml::Field<int32_t> EquipmentClient_state;
extern dk2ml::Field<int32_t> EquipmentClient_quantity;
extern dk2ml::Field<int32_t> EquipmentTemplate_type;
extern dk2ml::Field<DkHashedString> EquipmentTemplate_name;

extern dk2ml::Field<uint8_t> Path_m_waypoints;
extern dk2ml::Field<Vec2> Path_m_pathEndPoint;
extern dk2ml::Field<uint32_t> Path_m_pathBlockerEntity;
extern dk2ml::Field<int32_t> Waypoints_m_iCurrentIndex;
extern dk2ml::Field<DkList<Vec3>> Waypoints_m_vPoints;

extern dk2ml::Field<DkLinkedListNode> ActionWPClient_linkType;
extern dk2ml::Field<DkActionWP> ActionWPClient_m_action;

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

extern dk2ml::Field<DkLinkedListNode> ProjectileClient_linkType;
extern dk2ml::Field<uint32_t> ProjectileClient_m_ownerId;
extern dk2ml::Field<void*> ProjectileClient_m_pProjectileParams;
extern dk2ml::Field<uint8_t> ProjectileParams_effectRanges;
extern dk2ml::Field<int32_t> ProjectileParams_numEffectRanges;
extern dk2ml::TypeSize EffectRange_size;
extern dk2ml::Field<float> EffectRange_radiusMeters;
extern dk2ml::Field<uint8_t> EffectRange_smoke;
extern dk2ml::Field<int32_t> SmokeEffect_duration;

extern dk2ml::Field<int32_t> Pathfinder_m_width;
extern dk2ml::Field<int32_t> Pathfinder_m_height;
extern dk2ml::Field<uint32_t*> Pathfinder_m_cellFlags;

// TypeSize verification guards
extern dk2ml::TypeSize ListVec2_size;
extern dk2ml::TypeSize LinkedListHuman_size;
extern dk2ml::TypeSize ActionWP_size;
extern dk2ml::TypeSize ROE_size;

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
extern dk2ml::Enum HumanCmd_Wait;
extern dk2ml::Enum HumanCmd_NumValues;

extern dk2ml::Enum Col_World;
extern dk2ml::Enum Col_Solid;
extern dk2ml::Enum Col_MovementBlock;
extern dk2ml::Enum Col_VisionBlock;
extern dk2ml::Enum Col_Cover;
extern dk2ml::Enum Col_Inaccessible;

// Phase 1B event / network / GoCode / ActionWP enums
extern dk2ml::Enum EntityEvent_HumanPathModify;
extern dk2ml::Enum EntityEvent_HumanRequestWaypointCreate;
extern dk2ml::Enum EntityEvent_HumanWaypointDelete;
extern dk2ml::Enum EntityEvent_HumanRoeAllowShoot;
extern dk2ml::Enum EntityEvent_HumanSetRoe;
extern dk2ml::Enum NetworkMask_All;

extern dk2ml::Enum GoCode_None;
extern dk2ml::Enum GoCode_A;
extern dk2ml::Enum GoCode_B;
extern dk2ml::Enum GoCode_C;
extern dk2ml::Enum GoCode_D;
extern dk2ml::Enum GoCode_WaitForClear;
extern dk2ml::Enum GoCode_WaitInPlace;

extern dk2ml::Enum ActionFlag_Disabled;
extern dk2ml::Enum ActionFlag_Triggered;
extern dk2ml::Enum ActionFlag_Locked;
extern dk2ml::Enum ActionFlag_Orphan;
extern dk2ml::Enum ActionFlag_Invalid;

extern dk2ml::Enum Action_Ignore;
extern dk2ml::Enum Action_ReloadWeapon;
extern dk2ml::Enum Action_SwitchWeapon;
extern dk2ml::Enum Action_LookAtDir;
extern dk2ml::Enum Action_LookAtDirLocked;
extern dk2ml::Enum Action_LookAtPoint;
extern dk2ml::Enum Action_WaitForGoCode;
extern dk2ml::Enum Action_SprintToggle;
extern dk2ml::Enum Action_CrouchToggle;
extern dk2ml::Enum Action_GoSilentToggle;
extern dk2ml::Enum Action_AlwaysWaitToggle;
extern dk2ml::Enum Action_SpeedSyncToggle;
extern dk2ml::Enum Action_DoorKick;
extern dk2ml::Enum Action_DoorOpen;
extern dk2ml::Enum Action_DoorClose;
extern dk2ml::Enum Action_ThrowGrenade;
extern dk2ml::Enum Action_PlantExplosives;
extern dk2ml::Enum Action_WaitingForDetonation;
extern dk2ml::Enum Action_SpyCamera;
extern dk2ml::Enum Action_Crowbar;
extern dk2ml::Enum Action_DynamicHammer;
extern dk2ml::Enum Action_PickLock;
extern dk2ml::Enum Action_BreacherShotgun;
extern dk2ml::Enum Action_BoltCutter;
extern dk2ml::Enum Action_TecTorch;
extern dk2ml::Enum Action_TimebombDefuse;
extern dk2ml::Enum Action_Sabotage;
extern dk2ml::Enum Action_Interact;
extern dk2ml::Enum Action_Arrest;
extern dk2ml::Enum Action_EvacuateHostage;

} // namespace sym
} // namespace bridge
