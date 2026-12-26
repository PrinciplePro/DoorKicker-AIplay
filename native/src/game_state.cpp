#include "game_state.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstring>

#include "dk2ml.hpp"
#include "game_bindings.hpp"

namespace bridge {

namespace {

constexpr int kMaxLinkedListNodes = 4096;
constexpr int kMaxGridCells = 262144;
constexpr uint32_t kMaxEntityPool = 12000;
constexpr float kDeadSentinelHealth = -10000.0f;
constexpr float kServerTargetMaxDist = 2.48f; // Server OnPlayerRequestedWaypointCreation disables at > 2.49f
constexpr float kPathSubstepMeters = 0.50f;

template <typename T> int32_t SafeListCount(const DkList<T>& list, int32_t maxCap = 65536)
{
    if (!list.m_list || list.m_elements <= 0 || list.m_size <= 0) {
        return 0;
    }
    if (list.m_elements > list.m_size) {
        return 0;
    }
    return (std::min)(list.m_elements, maxCap);
}

template <typename Callback>
void ForEachTypeListEntity(const dk2ml::Global<DkLinkedListNode>& typeListGlobal,
                           const dk2ml::Field<DkLinkedListNode>& linkTypeField, Callback&& fn)
{
    if (!typeListGlobal) {
        return;
    }
    const DkLinkedListNode* listHead = typeListGlobal.Address();
    const DkLinkedListNode* sentinel = listHead->head ? listHead->head : listHead;
    const DkLinkedListNode* node = listHead->next;

    int steps = 0;
    while (node && node != sentinel && node != listHead && steps < kMaxLinkedListNodes) {
        void* owner = node->owner;
        if (!owner) {
            break;
        }
        fn(owner);
        const DkLinkedListNode& link = linkTypeField(owner);
        if (!link.next || link.next == link.head || link.next == sentinel || link.next == listHead) {
            break;
        }
        node = link.next;
        ++steps;
    }
}

std::string ToUpperAscii(std::string_view sv)
{
    std::string out(sv.size(), '\0');
    for (size_t i = 0; i < sv.size(); ++i) {
        out[i] = static_cast<char>(std::toupper(static_cast<unsigned char>(sv[i])));
    }
    return out;
}

const char* ClientStateName(int32_t st)
{
    switch (st) {
    case 0: return "CGAMESTATE_INITIAL_LOGO";
    case 1: return "CGAMESTATE_UGC_INIT";
    case 2: return "CGAMESTATE_INITIAL";
    case 3: return "CGAMESTATE_MAIN_MENU";
    case 4: return "CGAMESTATE_WAITING";
    case 5: return "CGAMESTATE_LOADING";
    case 6: return "CGAMESTATE_GENERATING";
    case 7: return "CGAMESTATE_DOWNLOADING_RANDOM_UGC_MAP";
    case 8: return "CGAMESTATE_RUNNING";
    default: return "UNKNOWN";
    }
}

const char* CommonGameStateName(int32_t st)
{
    if (st == sym::GameState_NotRunning.Get()) return "GAMESTATE_NOT_RUNNING";
    if (st == sym::GameState_Running.Get()) return "GAMESTATE_RUNNING";
    if (st == sym::GameState_Ended.Get()) return "GAMESTATE_ENDED";
    return "UNKNOWN";
}

const char* HumanTypeName(int32_t ht)
{
    if (ht == sym::HumanType_GoodGuy.Get()) return "GOODGUY";
    if (ht == sym::HumanType_BadGuy.Get()) return "BADGUY";
    if (ht == sym::HumanType_Hostage.Get()) return "HOSTAGE";
    if (ht == sym::HumanType_Civilian.Get()) return "CIVILIAN";
    if (ht == sym::HumanType_Rescued.Get()) return "RESCUED";
    return "UNKNOWN";
}

const char* ScenarioTypeName(int32_t st)
{
    switch (st) {
    case 0: return "NONE";
    case 1: return "CLEAR_HOSTILES";
    case 2: return "HOSTAGE_RESCUE";
    case 3: return "BOMB_DEFUSAL";
    case 4: return "ABDUCTION";
    case 5: return "STOP_EXECUTION";
    case 6: return "ESCORT_VIP";
    case 7: return "EXTRACT_VIP";
    case 8: return "RAID_ON_STRONGHOLD";
    case 9: return "QRF_SURVIVORS";
    case 10: return "QRF_SABOTAGE";
    case 11: return "QRF_SURVIVORS_SABOTAGE";
    default: return "UNKNOWN";
    }
}

const char* InventorySlotName(int32_t slot)
{
    switch (slot) {
    case 0: return "NONE";
    case 1: return "PRIMARY_WEAPON";
    case 2: return "PRIMARY_WEAPON_SCOPE";
    case 3: return "PRIMARY_WEAPON_AMMO";
    case 4: return "PRIMARY_WEAPON_MUZZLE";
    case 5: return "SECONDARY_WEAPON";
    case 6: return "SECONDARY_WEAPON_SCOPE";
    case 7: return "SECONDARY_WEAPON_AMMO";
    case 8: return "SECONDARY_WEAPON_MUZZLE";
    case 9: return "HELMET";
    case 10: return "HELMET_NVG";
    case 11: return "ARMOR";
    case 12: return "UTILITY_POUCH1";
    case 13: return "UTILITY_POUCH2";
    case 14: return "SUPPORT_GEAR1";
    case 15: return "SUPPORT_GEAR2";
    case 16: return "SUPPORT_GEAR3";
    case 17: return "MOUNTED_GUN";
    default: return "CUSTOM";
    }
}

bool TryParseInventorySlotName(std::string_view name, int32_t& outSlot)
{
    const std::string up = ToUpperAscii(name);
    for (int32_t s = 0; s <= 17; ++s) {
        if (up == InventorySlotName(s)) {
            outSlot = s;
            return true;
        }
    }
    return false;
}

const char* EquipmentTypeName(int32_t et)
{
    switch (et) {
    case 0: return "FIREARM";
    case 1: return "ARMOR";
    case 2: return "SHIELD";
    case 3: return "GRENADE";
    case 4: return "SPY_CAMERA";
    case 5: return "EXPLOSIVE_CHARGE";
    case 6: return "LOCKPICK";
    case 7: return "LOCKPICK_MACHINE";
    case 8: return "CROWBAR";
    case 9: return "DYNAMIC_HAMMER";
    case 10: return "BOLT_CUTTER";
    case 11: return "BREACHING_KIT";
    case 12: return "SUICIDE_BOMB";
    case 13: return "AMMO";
    case 14: return "SCOPE";
    case 15: return "TEC_TORCH";
    case 16: return "DISGUISE";
    case 17: return "HELMET";
    case 18: return "HELMET_NVG";
    case 19: return "EMPTY";
    case 20: return "FEET_OF_STEEL";
    default: return "UNKNOWN";
    }
}

const char* HumanCommandName(int32_t cmd)
{
    switch (cmd) {
    case 0: return "EQUIP_ITEM";
    case 1: return "HOLSTER_ITEM";
    case 2: return "THROW_GRENADE";
    case 3: return "SHOOT_FIREARM_PROJECTILE";
    case 4: return "SUPPRESSION";
    case 5: return "OPEN_DOOR";
    case 6: return "CLOSE_DOOR";
    case 7: return "CROUCH";
    case 8: return "STANDUP";
    case 9: return "PICKUP_EQUIPMENT";
    case 10: return "FIREARM_RELOAD";
    case 11: return "PLANT_EXPLOSIVES";
    case 12: return "BREACH_DOOR";
    case 13: return "HAMMER_HIT";
    case 14: return "MELEE";
    case 15: return "USE_SPY_CAMERA";
    case 16: return "DISCARD_WEAPON";
    case 17: return "MOVEMENT_TOGGLE";
    case 18: return "VIEW_LOCK_TOGGLE";
    case 19: return "LOOK_AIM_WAIT";
    case 20: return "LOOK_AIM";
    case 21: return "SURRENDER";
    case 22: return "ARREST";
    case 23: return "SPRINT_TOGGLE";
    case 24: return "POINT_AT";
    case 25: return "CLEAR_OBSTACLE";
    case 26: return "OPEN_CURTAIN";
    case 27: return "JUMP_OBSTACLE";
    case 28: return "JUMP_THROUGH_WINDOW";
    case 29: return "INTERACTING";
    case 30: return "TIMEBOMB_DEFUSE";
    case 31: return "SHOTGUN_DOOR";
    case 32: return "TEC_TORCH";
    case 33: return "BOLT_CUTTER";
    case 34: return "REMOVE_DISGUISE";
    case 35: return "DISGUISE";
    case 36: return "WAIT";
    case 37: return "SABOTAGE";
    case 38: return "FEET_OF_STEEL";
    case 39: return "STATUS_EFFECT";
    case 40: return "KNOCKED_BACK";
    case 41: return "PERSUADE_TO_REVEAL";
    default: return "NONE_OR_IDLE";
    }
}

const char* GoCodeName(int32_t code)
{
    if (code == sym::GoCode_None.Get()) return "NONE";
    if (code == sym::GoCode_A.Get()) return "A";
    if (code == sym::GoCode_B.Get()) return "B";
    if (code == sym::GoCode_C.Get()) return "C";
    if (code == sym::GoCode_D.Get()) return "D";
    if (code == sym::GoCode_WaitForClear.Get()) return "WAIT_FOR_CLEAR";
    if (code == sym::GoCode_WaitInPlace.Get()) return "WAIT_IN_PLACE";
    return "UNKNOWN";
}

bool TryParseGoCodeName(std::string_view raw, int32_t& outCode)
{
    std::string s = ToUpperAscii(raw);
    if (s.rfind("GOCODE_", 0) == 0) {
        s = s.substr(7);
    }
    if (s == "NONE" || s == "0") {
        outCode = static_cast<int32_t>(sym::GoCode_None.Get());
        return true;
    }
    if (s == "A" || s == "ALPHA" || s == "1") {
        outCode = static_cast<int32_t>(sym::GoCode_A.Get());
        return true;
    }
    if (s == "B" || s == "BRAVO" || s == "2") {
        outCode = static_cast<int32_t>(sym::GoCode_B.Get());
        return true;
    }
    if (s == "C" || s == "CHARLIE" || s == "3") {
        outCode = static_cast<int32_t>(sym::GoCode_C.Get());
        return true;
    }
    if (s == "D" || s == "DELTA" || s == "4") {
        outCode = static_cast<int32_t>(sym::GoCode_D.Get());
        return true;
    }
    if (s == "WAIT_FOR_CLEAR" || s == "5") {
        outCode = static_cast<int32_t>(sym::GoCode_WaitForClear.Get());
        return true;
    }
    if (s == "WAIT_IN_PLACE" || s == "6") {
        outCode = static_cast<int32_t>(sym::GoCode_WaitInPlace.Get());
        return true;
    }
    return false;
}

const char* ActionTypeName(int32_t at)
{
    if (at == sym::Action_Ignore.Get()) return "IGNORE";
    if (at == sym::Action_ReloadWeapon.Get()) return "RELOAD_WEAPON";
    if (at == sym::Action_SwitchWeapon.Get()) return "SWITCH_WEAPON";
    if (at == sym::Action_LookAtDir.Get()) return "LOOK_AT_DIR";
    if (at == sym::Action_LookAtDirLocked.Get()) return "LOOK_AT_DIR_LOCKED";
    if (at == sym::Action_LookAtPoint.Get()) return "LOOK_AT_POINT";
    if (at == sym::Action_WaitForGoCode.Get()) return "WAIT_FOR_GOCODE";
    if (at == sym::Action_SprintToggle.Get()) return "SPRINT_TOGGLE";
    if (at == sym::Action_CrouchToggle.Get()) return "CROUCH_TOGGLE";
    if (at == sym::Action_GoSilentToggle.Get()) return "GO_SILENT_TOGGLE";
    if (at == sym::Action_AlwaysWaitToggle.Get()) return "ALWAYS_WAIT_TOGGLE";
    if (at == sym::Action_SpeedSyncToggle.Get()) return "SPEED_SYNC_TOGGLE";
    if (at == sym::Action_DoorKick.Get()) return "DOOR_KICK";
    if (at == sym::Action_DoorOpen.Get()) return "DOOR_OPEN";
    if (at == sym::Action_DoorClose.Get()) return "DOOR_CLOSE";
    if (at == sym::Action_ThrowGrenade.Get()) return "THROW_GRENADE";
    if (at == sym::Action_PlantExplosives.Get()) return "PLANT_EXPLOSIVES";
    if (at == sym::Action_WaitingForDetonation.Get()) return "WAITING_FOR_DETONATION";
    if (at == sym::Action_SpyCamera.Get()) return "SPY_CAMERA";
    if (at == sym::Action_Crowbar.Get()) return "CROWBAR";
    if (at == sym::Action_DynamicHammer.Get()) return "DYNAMIC_HAMMER";
    if (at == sym::Action_PickLock.Get()) return "PICK_LOCK";
    if (at == sym::Action_BreacherShotgun.Get()) return "BREACHER_SHOTGUN";
    if (at == sym::Action_BoltCutter.Get()) return "BOLT_CUTTER";
    if (at == sym::Action_TecTorch.Get()) return "TEC_TORCH";
    if (at == sym::Action_TimebombDefuse.Get()) return "TIMEBOMB_DEFUSE";
    if (at == sym::Action_Sabotage.Get()) return "SABOTAGE";
    if (at == sym::Action_Interact.Get()) return "INTERACT";
    if (at == sym::Action_Arrest.Get()) return "ARREST";
    if (at == sym::Action_EvacuateHostage.Get()) return "EVACUATE_HOSTAGE";
    switch (at) {
    case 3: return "HIDE";
    case 13: return "JUMP_OVER_OBSTACLE";
    case 14: return "JUMP_THROUGH_WINDOW";
    case 15: return "GRENADE_LAUNCHER";
    case 16: return "ROCKET_LAUNCHER";
    case 17: return "SUPPRESS";
    case 18: return "WAIT_FOR_SYNC";
    case 19: return "CANCEL_CURRENT_ACTION";
    case 28: return "FEET_OF_STEEL";
    case 31: return "PICK_LOCK_MACHINE";
    case 32: return "WINDOW_CLEAR";
    case 36: return "RETRIEVE_EVIDENCE";
    case 40: return "MOUNT_WEAPON";
    case 42: return "FOLLOW";
    case 43: return "STOP_FOLLOW";
    case 44: return "SECURE_HOSTAGE";
    case 46: return "PERSUADE_TO_REVEAL";
    case 47: return "SCATTER_CIVILIANS";
    default: return "UNKNOWN";
    }
}

bool TryParseActionTypeName(std::string_view raw, int32_t& outType)
{
    std::string s = ToUpperAscii(raw);
    if (s.rfind("ACTION_", 0) == 0) {
        s = s.substr(7);
    }
    struct Entry {
        const char* name;
        const dk2ml::Enum* symVal;
    };
    const Entry table[] = {
        {"RELOAD_WEAPON", &sym::Action_ReloadWeapon},
        {"SWITCH_WEAPON", &sym::Action_SwitchWeapon},
        {"LOOK_AT_DIR", &sym::Action_LookAtDir},
        {"LOOK_AT_DIR_LOCKED", &sym::Action_LookAtDirLocked},
        {"LOOK_AT_POINT", &sym::Action_LookAtPoint},
        {"WAIT_FOR_GOCODE", &sym::Action_WaitForGoCode},
        {"SPRINT_TOGGLE", &sym::Action_SprintToggle},
        {"CROUCH_TOGGLE", &sym::Action_CrouchToggle},
        {"GO_SILENT_TOGGLE", &sym::Action_GoSilentToggle},
        {"ALWAYS_WAIT_TOGGLE", &sym::Action_AlwaysWaitToggle},
        {"SPEED_SYNC_TOGGLE", &sym::Action_SpeedSyncToggle},
        {"DOOR_KICK", &sym::Action_DoorKick},
        {"DOOR_OPEN", &sym::Action_DoorOpen},
        {"DOOR_CLOSE", &sym::Action_DoorClose},
        {"THROW_GRENADE", &sym::Action_ThrowGrenade},
        {"PLANT_EXPLOSIVES", &sym::Action_PlantExplosives},
        {"SPY_CAMERA", &sym::Action_SpyCamera},
        {"CROWBAR", &sym::Action_Crowbar},
        {"DYNAMIC_HAMMER", &sym::Action_DynamicHammer},
        {"PICK_LOCK", &sym::Action_PickLock},
        {"BREACHER_SHOTGUN", &sym::Action_BreacherShotgun},
        {"BOLT_CUTTER", &sym::Action_BoltCutter},
        {"TEC_TORCH", &sym::Action_TecTorch},
        {"TIMEBOMB_DEFUSE", &sym::Action_TimebombDefuse},
        {"SABOTAGE", &sym::Action_Sabotage},
        {"INTERACT", &sym::Action_Interact},
        {"ARREST", &sym::Action_Arrest},
        {"EVACUATE_HOSTAGE", &sym::Action_EvacuateHostage},
    };
    for (const auto& e : table) {
        if (s == e.name) {
            outType = static_cast<int32_t>(e.symVal->Get());
            return true;
        }
    }
    return false;
}

bool IsEntityAliveAndValid(void* ent)
{
    if (!ent) return false;
    const uint32_t flags = sym::EntityCommon_m_flags(ent);
    if ((flags & static_cast<uint32_t>(sym::EntityFlag_DeleteMe.Get())) != 0) {
        return false;
    }
    const float hp = sym::EntityCommon_m_health(ent);
    return hp > 0.0f && hp != kDeadSentinelHealth;
}

std::string ReadTemplateName(void* ent)
{
    void* tpl = sym::EntityCommon_m_pTemplate(ent);
    if (!tpl) return {};
    return SafeHashedString(sym::EntityTemplate_nameHash(tpl));
}

void* FindHumanClientById(uint32_t entityId)
{
    void* found = nullptr;
    const uint32_t deleteFlag = static_cast<uint32_t>(sym::EntityFlag_DeleteMe.Get());
    ForEachTypeListEntity(sym::HumanClient_typeList, sym::HumanClient_linkType, [&](void* human) {
        if (found) return;
        if ((sym::EntityCommon_m_flags(human) & deleteFlag) != 0) return;
        if (sym::EntityCommon_m_id(human) == entityId) {
            found = human;
        }
    });
    return found;
}

bool IsEntityInWallList(void* ent)
{
    bool found = false;
    ForEachTypeListEntity(sym::WallClient_typeList, sym::WallClient_linkType, [&](void* wall) {
        if (wall == ent) {
            found = true;
        }
    });
    return found;
}

// Fair entity pool lookup: rejects deleted entities and fog-hidden non-friendly humans.
void* FindTargetEntityFair(void* client, uint32_t entityId, bool& outBlockedByFow)
{
    outBlockedByFow = false;
    if (!client || entityId == 0 || entityId >= kMaxEntityPool) {
        return nullptr;
    }
    void** pool = &sym::GameCommon_m_entityPool(client);
    void* ent = pool[entityId];
    if (!ent) {
        return nullptr;
    }
    const uint32_t deleteFlag = static_cast<uint32_t>(sym::EntityFlag_DeleteMe.Get());
    if ((sym::EntityCommon_m_flags(ent) & deleteFlag) != 0) {
        return nullptr;
    }
    // Check if this entity is a non-friendly human hidden in FOW (FAIRNESS REDLINE)
    const int64_t goodGuyType = sym::HumanType_GoodGuy.Get();
    ForEachTypeListEntity(sym::HumanClient_typeList, sym::HumanClient_linkType, [&](void* human) {
        if (human != ent) return;
        void* tpl = sym::EntityCommon_m_pTemplate(human);
        if (tpl && sym::HumanTemplate_type(tpl) != goodGuyType && sym::EntityClient_m_bHiddenInFOW(human)) {
            outBlockedByFow = true;
        }
    });
    if (outBlockedByFow) {
        return nullptr;
    }
    return ent;
}

template <typename Callback> void ForEachSyncedActionWP(Callback&& fn)
{
    void* potential = sym::ActionWPClient_s_potential ? *sym::ActionWPClient_s_potential : nullptr;
    const uint32_t deleteFlag = static_cast<uint32_t>(sym::EntityFlag_DeleteMe.Get());
    ForEachTypeListEntity(sym::ActionWPClient_typeList, sym::ActionWPClient_linkType, [&](void* awp) {
        if (!awp || awp == potential) {
            return;
        }
        if ((sym::EntityCommon_m_flags(awp) & deleteFlag) != 0) {
            return;
        }
        fn(awp);
    });
}

bool ActionTypeStripsTarget(int32_t actionType)
{
    // Matches client mask 0x383F7 at 0x1400A2596 (ActionWP_Client::RequestActionWaypointCreation)
    if (actionType >= 0 && actionType <= 17) {
        return ((0x383F7u >> static_cast<uint32_t>(actionType)) & 1u) != 0;
    }
    return false;
}

bool ActionTypeRequiresTarget(int32_t at)
{
    return at == sym::Action_DoorOpen.Get() || at == sym::Action_DoorKick.Get() || at == sym::Action_DoorClose.Get() ||
           at == sym::Action_PlantExplosives.Get() || at == sym::Action_Crowbar.Get() ||
           at == sym::Action_DynamicHammer.Get() || at == sym::Action_PickLock.Get() ||
           at == sym::Action_BreacherShotgun.Get() || at == sym::Action_BoltCutter.Get() ||
           at == sym::Action_TecTorch.Get() || at == sym::Action_SpyCamera.Get() ||
           at == sym::Action_TimebombDefuse.Get() || at == sym::Action_Sabotage.Get() ||
           at == sym::Action_Interact.Get() || at == sym::Action_Arrest.Get() ||
           at == sym::Action_EvacuateHostage.Get();
}

// Returns expected EquipmentType::eType for equipment-gated actions, or -1 if no specific type required.
int32_t RequiredEquipmentTypeForAction(int32_t at, bool& outRequiresConsumableQty, bool& outSlotMandatory)
{
    outRequiresConsumableQty = false;
    outSlotMandatory = false;
    if (at == sym::Action_ThrowGrenade.Get()) {
        outRequiresConsumableQty = true;
        outSlotMandatory = true;
        return 3; // GRENADE
    }
    if (at == sym::Action_PlantExplosives.Get()) {
        outRequiresConsumableQty = true;
        outSlotMandatory = true;
        return 5; // EXPLOSIVE_CHARGE
    }
    if (at == sym::Action_SpyCamera.Get()) {
        outSlotMandatory = true;
        return 4; // SPY_CAMERA
    }
    if (at == sym::Action_Crowbar.Get()) {
        outSlotMandatory = true;
        return 8; // CROWBAR
    }
    if (at == sym::Action_DynamicHammer.Get()) {
        outSlotMandatory = true;
        return 9; // DYNAMIC_HAMMER
    }
    if (at == sym::Action_BoltCutter.Get()) {
        outSlotMandatory = true;
        return 10; // BOLT_CUTTER
    }
    if (at == sym::Action_TecTorch.Get()) {
        outSlotMandatory = true;
        return 15; // TEC_TORCH
    }
    if (at == sym::Action_BreacherShotgun.Get()) {
        outSlotMandatory = true;
        return 0; // FIREARM (support breacher shotgun)
    }
    if (at == sym::Action_PickLock.Get()) {
        outSlotMandatory = false; // Can pick manually or with lockpick tool
        return 6;                 // LOCKPICK
    }
    return -1;
}

void WriteAutoPauseEventsConfig(JsonWriter& w, const AutoPauseEventsConfig& cfg)
{
    w.BeginObject();
    w.Key("new_enemy");
    w.Bool(cfg.newEnemy);
    w.Comma();
    w.Key("trooper_injured");
    w.Bool(cfg.trooperInjured);
    w.Comma();
    w.Key("trooper_path_done");
    w.Bool(cfg.trooperPathDone);
    w.Comma();
    w.Key("mission_ended");
    w.Bool(cfg.missionEnded);
    w.EndObject();
}

void WriteAutoPauseRecord(JsonWriter& w, const AutoPauseRecord& rec)
{
    w.BeginObject();
    w.Key("triggered");
    w.Bool(rec.triggered);
    w.Comma();
    w.Key("reason");
    w.String(rec.reason);
    w.Comma();
    w.Key("trigger_entity_ids");
    w.BeginArray();
    for (size_t i = 0; i < rec.triggerEntityIds.size(); ++i) {
        if (i > 0) w.Comma();
        w.UInt(rec.triggerEntityIds[i]);
    }
    w.EndArray();
    w.Comma();
    w.Key("game_time_ms");
    w.Int(rec.gameTimeMs);
    w.Comma();
    w.Key("tick");
    w.UInt(rec.tick);
    w.EndObject();
}

std::string MakeErrorJson(const char* errorCode, const std::string& detail = {})
{
    JsonWriter w;
    w.BeginObject();
    w.Key("ok");
    w.Bool(false);
    w.Comma();
    w.Key("error");
    w.String(errorCode);
    if (!detail.empty()) {
        w.Comma();
        w.Key("detail");
        w.String(detail);
    }
    w.EndObject();
    return w.Take();
}

std::string BuildNotInMissionJson(int32_t clientState, int32_t gameState)
{
    JsonWriter w;
    w.BeginObject();
    w.Key("ok");
    w.Bool(false);
    w.Comma();
    w.Key("error");
    w.String("not_in_active_mission");
    w.Comma();
    w.Key("m_state");
    w.Int(clientState);
    w.Comma();
    w.Key("m_state_name");
    w.String(ClientStateName(clientState));
    w.Comma();
    w.Key("m_game_state");
    w.Int(gameState);
    w.Comma();
    w.Key("m_game_state_name");
    w.String(CommonGameStateName(gameState));
    w.EndObject();
    return w.Take();
}

} // namespace

BridgeCore& BridgeCore::Instance()
{
    static BridgeCore inst;
    return inst;
}

void BridgeCore::Init(const DK2ML_API* api, uint32_t actualTimestamp)
{
    api_ = api;
    actualTimestamp_ = actualTimestamp;
    stopping_.store(false);
}

void BridgeCore::ResetMissionTrackers()
{
    seenEnemyIds_.clear();
    trooperTrackers_.clear();
    smokeTrackers_.clear();
    lastAutoPause_ = AutoPauseRecord{};
    runSegmentStartGameTimeMs_ = -1;
    prevGameTimeMs_ = -1;
    wasPaused_ = true;
}

void BridgeCore::UpdateSmokeTrackersOnMainThread(int32_t gameTimeMs, std::vector<ActiveSmokeSnap>* outSmokes)
{
    std::unordered_set<uint32_t> seenThisFrame;
    const uint32_t deleteFlag = static_cast<uint32_t>(sym::EntityFlag_DeleteMe.Get());
    const uint32_t rangeStride = sym::EffectRange_size.Get();

    ForEachTypeListEntity(sym::ProjectileClient_typeList, sym::ProjectileClient_linkType, [&](void* proj) {
        if ((sym::EntityCommon_m_flags(proj) & deleteFlag) != 0) {
            return;
        }
        // HARD FAIRNESS REDLINE: never leak fog-hidden projectiles/smokes.
        if (sym::EntityClient_m_bHiddenInFOW(proj)) {
            return;
        }
        void* params = sym::ProjectileClient_m_pProjectileParams(proj);
        if (!params || rangeStride == 0) {
            return;
        }

        const int32_t rawNum = sym::ProjectileParams_numEffectRanges(params);
        const int32_t numRanges = (std::clamp)(rawNum, 0, 4);
        const char* rangesBase = static_cast<const char*>(params) + sym::ProjectileParams_effectRanges.Offset();

        float smokeRadius = 0.0f;
        int32_t smokeDurationMs = 0;
        for (int32_t i = 0; i < numRanges; ++i) {
            const char* rangePtr = rangesBase + static_cast<size_t>(i) * rangeStride;
            const char* smokePtr = rangePtr + sym::EffectRange_smoke.Offset();
            const int32_t dur = sym::SmokeEffect_duration(smokePtr);
            const float rad = sym::EffectRange_radiusMeters(rangePtr);
            if (dur > 0 && rad > 0.0f && dur >= smokeDurationMs) {
                smokeDurationMs = dur;
                smokeRadius = rad;
            }
        }
        if (smokeDurationMs <= 0 || smokeRadius <= 0.0f) {
            return;
        }

        const uint32_t eid = sym::EntityCommon_m_id(proj);
        seenThisFrame.insert(eid);

        // Verified via Projectile_Client::Net_ReceiveEvent: upon detonation, m_pRenderObject2D is nulled
        // and m_renderObjects count is cleared to 0 while the smoke Projectile_Client stays alive.
        const bool hasRenderObj2D = (sym::EntityClient_m_pRenderObject2D(proj) != nullptr);
        const auto& renderObjs = sym::EntityClient_m_renderObjects(proj);
        const int32_t renderObjCount = SafeListCount(renderObjs, 64);
        const bool isActive = (!hasRenderObj2D) && (renderObjCount == 0);

        SmokeTracker& st = smokeTrackers_[eid];
        if (isActive && !st.active) {
            st.active = true;
            st.firstActiveGameTimeMs = gameTimeMs;
        } else if (isActive && st.firstActiveGameTimeMs < 0) {
            st.firstActiveGameTimeMs = gameTimeMs;
        }

        if (outSmokes) {
            const Vec3 origin = sym::EntityCommon_m_origin(proj);
            const int32_t estElapsed =
                (st.active && st.firstActiveGameTimeMs >= 0) ? (std::max)(0, gameTimeMs - st.firstActiveGameTimeMs) : 0;
            const int32_t estRemaining =
                st.active ? (std::max)(0, smokeDurationMs - estElapsed) : smokeDurationMs;
            outSmokes->push_back(ActiveSmokeSnap{
                eid,
                sym::ProjectileClient_m_ownerId(proj),
                origin.x,
                origin.y,
                origin.z,
                smokeRadius,
                smokeDurationMs,
                estElapsed,
                estRemaining,
                st.active,
            });
        }
    });

    for (auto it = smokeTrackers_.begin(); it != smokeTrackers_.end();) {
        if (seenThisFrame.find(it->first) == seenThisFrame.end()) {
            it = smokeTrackers_.erase(it);
        } else {
            ++it;
        }
    }
}

void BridgeCore::OnMapReset(const char* reason)
{
    ResetMissionTrackers();
    prevGameState_ = 0;
    wasInLiveMap_ = false;
    if (api_) {
        api_->Log("mission tracker reset (%s)", reason ? reason : "unknown");
    }
}

void BridgeCore::Shutdown()
{
    stopping_.store(true);
    std::deque<std::shared_ptr<PendingJob>> pending;
    {
        std::lock_guard<std::mutex> lk(queueMutex_);
        pending.swap(queue_);
    }
    for (auto& job : pending) {
        std::lock_guard<std::mutex> jlk(job->mtx);
        job->cancelled = true;
        job->response = {503, "{\"ok\":false,\"error\":\"bridge_shutting_down\"}"};
        job->cv.notify_all();
    }
}

HttpResponse BridgeCore::EnqueueAndWait(const std::shared_ptr<PendingJob>& job, int timeoutMs)
{
    if (stopping_.load()) {
        return {503, "{\"ok\":false,\"error\":\"bridge_shutting_down\"}"};
    }
    {
        std::lock_guard<std::mutex> lk(queueMutex_);
        if (stopping_.load()) {
            return {503, "{\"ok\":false,\"error\":\"bridge_shutting_down\"}"};
        }
        queue_.push_back(job);
    }

    std::unique_lock<std::mutex> jlk(job->mtx);
    const bool done = job->cv.wait_for(jlk, std::chrono::milliseconds(timeoutMs),
                                       [&]() { return job->completed || job->cancelled || stopping_.load(); });
    if (!done || !job->completed) {
        job->cancelled = true;
        if (stopping_.load()) {
            return {503, "{\"ok\":false,\"error\":\"bridge_shutting_down\"}"};
        }
        JsonWriter w;
        w.BeginObject();
        w.Key("ok");
        w.Bool(false);
        w.Comma();
        w.Key("error");
        w.String("main_thread_timeout");
        w.Comma();
        w.Key("timeout_ms");
        w.Int(timeoutMs);
        w.EndObject();
        return {503, w.Take()};
    }
    return std::move(job->response);
}

HttpResponse BridgeCore::DispatchHealth(int timeoutMs)
{
    auto job = std::make_shared<PendingJob>();
    job->op = JobOp::Health;
    return EnqueueAndWait(job, timeoutMs);
}

HttpResponse BridgeCore::DispatchState(bool includeFov, int timeoutMs)
{
    auto job = std::make_shared<PendingJob>();
    job->op = JobOp::State;
    job->includeFov = includeFov;
    return EnqueueAndWait(job, timeoutMs);
}

HttpResponse BridgeCore::DispatchGeometry(int timeoutMs)
{
    auto job = std::make_shared<PendingJob>();
    job->op = JobOp::Geometry;
    return EnqueueAndWait(job, timeoutMs);
}

HttpResponse BridgeCore::DispatchControlPause(const PauseControlPayload& payload, int timeoutMs)
{
    auto job = std::make_shared<PendingJob>();
    job->op = JobOp::ControlPause;
    job->pausePayload = payload;
    return EnqueueAndWait(job, timeoutMs);
}

HttpResponse BridgeCore::DispatchControlRoe(const RoeControlPayload& payload, int timeoutMs)
{
    auto job = std::make_shared<PendingJob>();
    job->op = JobOp::ControlRoe;
    job->roePayload = payload;
    return EnqueueAndWait(job, timeoutMs);
}

HttpResponse BridgeCore::DispatchTrooperPath(uint32_t trooperId, const PathWritePayload& payload, int timeoutMs)
{
    auto job = std::make_shared<PendingJob>();
    job->op = JobOp::TrooperPath;
    job->trooperId = trooperId;
    job->pathPayload = payload;
    return EnqueueAndWait(job, timeoutMs);
}

HttpResponse BridgeCore::DispatchTrooperAction(uint32_t trooperId, const ActionWritePayload& payload, int timeoutMs)
{
    auto job = std::make_shared<PendingJob>();
    job->op = JobOp::TrooperAction;
    job->trooperId = trooperId;
    job->actionPayload = payload;
    return EnqueueAndWait(job, timeoutMs);
}

HttpResponse BridgeCore::DispatchExecuteGoCode(int32_t gocodeValue, int timeoutMs)
{
    auto job = std::make_shared<PendingJob>();
    job->op = JobOp::ExecuteGoCode;
    job->gocodeValue = gocodeValue;
    return EnqueueAndWait(job, timeoutMs);
}

void BridgeCore::EvaluateAutoPauseOnMainThread(void* client, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                               bool isReplaying, uint64_t tick)
{
    // Guard against firing during deployment phase or replay playback.
    if (isDeploying || isReplaying) {
        wasPaused_ = isPaused;
        runSegmentStartGameTimeMs_ = -1;
        return;
    }

    // Detect paused -> running edge to anchor max_run_ms baseline strictly on simulation m_gameTime.
    if (isPaused) {
        runSegmentStartGameTimeMs_ = -1;
    } else if (wasPaused_ || runSegmentStartGameTimeMs_ < 0) {
        runSegmentStartGameTimeMs_ = gameTimeMs;
    }
    wasPaused_ = isPaused;

    // 1. Collect newly visible enemies (HARD FAIRNESS REDLINE: !m_bHiddenInFOW only).
    std::vector<uint32_t> newlyVisibleEnemies;
    const int64_t badGuyType = sym::HumanType_BadGuy.Get();

    // Pre-collect troopers that still have an untriggered, non-disabled blocking/interactive ActionWP
    // (Go-Code wait, door open/kick/breach, grenade throw, reload, etc.) so trooper_path_done never
    // fires prematurely while holding at a Go-Code or during the transition into a terminal action.
    std::unordered_set<uint32_t> troopersWithPendingAction;
    const uint32_t doneActionMask = static_cast<uint32_t>(sym::ActionFlag_Disabled.Get() |
                                                          sym::ActionFlag_Triggered.Get());
    const int64_t actIgnore = sym::Action_Ignore.Get();
    const int64_t actLookDir = sym::Action_LookAtDir.Get();
    const int64_t actLookDirLock = sym::Action_LookAtDirLocked.Get();
    const int64_t actLookPt = sym::Action_LookAtPoint.Get();
    const int64_t gocodeNone = sym::GoCode_None.Get();
    ForEachSyncedActionWP([&](void* awp) {
        const DkActionWP& act = sym::ActionWPClient_m_action(awp);
        if ((act.flags & doneActionMask) != 0) {
            return;
        }
        const bool isPassiveLook = (act.type == actIgnore || act.type == actLookDir ||
                                    act.type == actLookDirLock || act.type == actLookPt);
        if (!isPassiveLook || act.gocode != gocodeNone) {
            troopersWithPendingAction.insert(act.ownerId);
        }
    });

    const int32_t humanCmdNumValues = static_cast<int32_t>(sym::HumanCmd_NumValues.Get());
    std::unordered_set<uint32_t> alivePlayableThisFrame;
    std::vector<uint32_t> injuredTroopers;
    std::vector<uint32_t> killedTroopers;
    std::vector<uint32_t> pathDoneTroopers;

    ForEachTypeListEntity(sym::HumanClient_typeList, sym::HumanClient_linkType, [&](void* human) {
        if (!IsEntityAliveAndValid(human)) {
            return;
        }
        void* tpl = sym::EntityCommon_m_pTemplate(human);
        if (!tpl) {
            return;
        }
        const int32_t hType = sym::HumanTemplate_type(tpl);
        const uint32_t eid = sym::EntityCommon_m_id(human);

        if (hType == badGuyType) {
            // HARD FAIRNESS REDLINE: never inspect or react to fog-hidden enemies.
            if (sym::EntityClient_m_bHiddenInFOW(human)) {
                return;
            }
            if (seenEnemyIds_.insert(eid).second) {
                newlyVisibleEnemies.push_back(eid);
            }
            return;
        }

        if (sym::HumanClient_IsPlayableHuman(human)) {
            alivePlayableThisFrame.insert(eid);
            TrooperTracker& tr = trooperTrackers_[eid];
            const float hp = sym::EntityCommon_m_health(human);
            if (tr.lastHealth > 0.0f && hp < tr.lastHealth - 0.01f) {
                injuredTroopers.push_back(eid);
            }
            tr.lastHealth = hp;

            // Edge-triggered path completion only while simulation is running (!isPaused).
            // Wait until BOTH remaining waypoints are empty AND the trooper is truly idle
            // (not executing OPEN_DOOR/WAIT/THROW_GRENADE/RELOAD/BREACH/etc. and no pending interactive ActionWP).
            if (!isPaused) {
                const char* wpPtr =
                    static_cast<const char*>(human) + sym::HumanClient_m_path.Offset() + sym::Path_m_waypoints.Offset();
                const int32_t wpIdx = sym::Waypoints_m_iCurrentIndex(wpPtr);
                const auto& wpPts = sym::Waypoints_m_vPoints(wpPtr);
                const int32_t wpCount = SafeListCount(wpPts, 16383);
                const bool hasRemainingPath = (wpCount > 0) && (wpIdx >= 0) && (wpIdx < wpCount);
                const int32_t curCmd = sym::HumanClient_m_currentCommand(human);
                const bool isIdleCommand = (curCmd < 0) || (curCmd >= humanCmdNumValues);
                const bool hasPendingAction =
                    (troopersWithPendingAction.find(eid) != troopersWithPendingAction.end());

                if (hasRemainingPath) {
                    tr.wasMovingOnPath = true;
                } else if (isIdleCommand && !hasPendingAction && tr.wasMovingOnPath) {
                    tr.wasMovingOnPath = false;
                    pathDoneTroopers.push_back(eid);
                }
            }
        }
    });

    // Detect lethal drops (47 -> 0) where the trooper vanishes from alive/playable traversal in the same frame.
    for (auto& [eid, tr] : trooperTrackers_) {
        if (tr.lastHealth > 0.0f && alivePlayableThisFrame.find(eid) == alivePlayableThisFrame.end()) {
            tr.lastHealth = 0.0f;
            tr.wasMovingOnPath = false;
            killedTroopers.push_back(eid);
        }
    }

    if (isPaused) {
        return;
    }

    auto triggerPause = [&](const char* reason, const std::vector<uint32_t>& ids) {
        sym::GameClient_Pause(client, true);
        lastAutoPause_.triggered = true;
        lastAutoPause_.reason = reason;
        lastAutoPause_.triggerEntityIds = ids;
        lastAutoPause_.gameTimeMs = gameTimeMs;
        lastAutoPause_.tick = tick;
        runSegmentStartGameTimeMs_ = -1;
        if (api_) {
            const uint32_t clientTime = sym::GameClient_m_clientTime(client);
            api_->Log("auto-pause triggered: reason=%s entities=%zu gameTime=%dms clientTime=%u", reason, ids.size(),
                      gameTimeMs, clientTime);
        }
    };

    if (!killedTroopers.empty() && autoPauseEvents_.trooperInjured) {
        triggerPause("trooper_killed", killedTroopers);
    } else if (!newlyVisibleEnemies.empty() && autoPauseEvents_.newEnemy) {
        triggerPause("new_visible_enemy", newlyVisibleEnemies);
    } else if (!injuredTroopers.empty() && autoPauseEvents_.trooperInjured) {
        triggerPause("trooper_injured", injuredTroopers);
    } else if (!pathDoneTroopers.empty() && autoPauseEvents_.trooperPathDone) {
        triggerPause("trooper_path_done", pathDoneTroopers);
    } else if (maxRunMs_ > 0 && runSegmentStartGameTimeMs_ >= 0 && (gameTimeMs - runSegmentStartGameTimeMs_) >= maxRunMs_) {
        triggerPause("max_run_ms", {});
    }
}

void BridgeCore::OnGameClientUpdateGamePost(void* client)
{
    if (stopping_.load()) {
        return;
    }
    void* globalClient = sym::g_pGameClient ? *sym::g_pGameClient : nullptr;
    if (!client || client != globalClient) {
        return;
    }

    const uint64_t tick = updateTicks_.fetch_add(1) + 1;
    const int32_t clientState = sym::GameClient_m_state(client);
    const int32_t gameState = sym::GameCommon_m_gameState(client);
    const uint32_t gameFlags = sym::GameCommon_m_gameFlags(client);
    const int32_t gameTimeMs = sym::GameCommon_m_gameTime(client);

    const int64_t gsRunning = sym::GameState_Running.Get();
    const int64_t gsEnded = sym::GameState_Ended.Get();
    const bool clientRunning = (clientState == sym::CGameState_Running.Get());
    const bool inMission = clientRunning && (gameState == gsRunning);
    const bool hasLiveMap = clientRunning && (gameState == gsRunning || gameState == gsEnded);
    const bool isPaused = (gameFlags & static_cast<uint32_t>(sym::GameFlag_Paused.Get())) != 0;
    const bool isDeploying = (gameFlags & static_cast<uint32_t>(sym::GameFlag_Deploy.Get())) != 0;
    const bool isReplaying = api_ ? dk2ml::IsReplaying(api_) : false;
    const bool isTutorialUnpauseBlocked =
        (inMission && sym::Tutorial_IsUnpauseBlocked) ? sym::Tutorial_IsUnpauseBlocked() : false;

    if (!hasLiveMap) {
        if (wasInLiveMap_) {
            ResetMissionTrackers();
            wasInLiveMap_ = false;
        }
        prevGameTimeMs_ = -1;
    } else {
        // Restarting a mission (from GAMESTATE_ENDED or time rewind) resets per-run trackers.
        if (wasInLiveMap_ &&
            ((prevGameState_ == gsEnded && gameState == gsRunning) ||
             (prevGameTimeMs_ >= 0 && gameTimeMs < prevGameTimeMs_))) {
            ResetMissionTrackers();
        }
        wasInLiveMap_ = true;

        if (prevGameState_ == gsRunning && gameState == gsEnded && !isReplaying) {
            if (autoPauseEvents_.missionEnded) {
                if (!isPaused) {
                    sym::GameClient_Pause(client, true);
                }
                lastAutoPause_.triggered = true;
                lastAutoPause_.reason = "mission_ended";
                lastAutoPause_.triggerEntityIds.clear();
                lastAutoPause_.gameTimeMs = gameTimeMs;
                lastAutoPause_.tick = tick;
                runSegmentStartGameTimeMs_ = -1;
                if (api_) {
                    api_->Log("auto-pause triggered: reason=mission_ended gameTime=%dms", gameTimeMs);
                }
            }
        } else if (inMission) {
            UpdateSmokeTrackersOnMainThread(gameTimeMs, nullptr);
            EvaluateAutoPauseOnMainThread(client, gameTimeMs, isPaused, isDeploying, isReplaying, tick);
        }
        prevGameTimeMs_ = gameTimeMs;
    }
    prevGameState_ = gameState;

    // Pop all pending HTTP requests and execute synchronously on the main thread.
    std::deque<std::shared_ptr<PendingJob>> batch;
    {
        std::lock_guard<std::mutex> lk(queueMutex_);
        if (!queue_.empty()) {
            batch.swap(queue_);
        }
    }

    for (auto& job : batch) {
        {
            std::lock_guard<std::mutex> jlk(job->mtx);
            if (job->cancelled) {
                continue;
            }
        }
        ProcessJobOnMainThread(*job, client, inMission, hasLiveMap, clientState, gameState, gameFlags, gameTimeMs,
                               isPaused, isDeploying, isReplaying, isTutorialUnpauseBlocked, tick);
    }
}

void BridgeCore::ProcessJobOnMainThread(PendingJob& job, void* client, bool inMission, bool hasLiveMap,
                                        int32_t clientState, int32_t gameState, uint32_t gameFlags, int32_t gameTimeMs,
                                        bool isPaused, bool isDeploying, bool isReplaying,
                                        bool isTutorialUnpauseBlocked, uint64_t tick)
{
    HttpResponse resp{};
    switch (job.op) {
    case JobOp::Health:
        resp.status = 200;
        resp.body = BuildHealthJson(client, inMission, clientState, gameState, gameFlags, gameTimeMs, isPaused,
                                    isDeploying, isReplaying, isTutorialUnpauseBlocked, tick);
        break;
    case JobOp::State:
        if (!hasLiveMap) {
            resp.status = 409;
            resp.body = BuildNotInMissionJson(clientState, gameState);
        } else {
            resp.status = 200;
            resp.body = BuildStateJson(client, gameState, gameFlags, gameTimeMs, isPaused, isDeploying, isReplaying,
                                       isTutorialUnpauseBlocked, job.includeFov);
        }
        break;
    case JobOp::Geometry:
        if (!hasLiveMap) {
            resp.status = 409;
            resp.body = BuildNotInMissionJson(clientState, gameState);
        } else {
            resp.status = 200;
            resp.body = BuildGeometryJson(client);
        }
        break;
    case JobOp::ControlPause:
        resp = HandlePauseControl(client, inMission, clientState, gameState, gameFlags, gameTimeMs, isPaused,
                                  isDeploying, isReplaying, isTutorialUnpauseBlocked, job.pausePayload);
        break;
    case JobOp::ControlRoe:
        resp = HandleRoeControl(client, inMission, clientState, gameState, gameTimeMs, isReplaying, job.roePayload);
        break;
    case JobOp::TrooperPath:
        resp = HandleTrooperPath(client, inMission, clientState, gameState, isReplaying, job.trooperId, job.pathPayload);
        break;
    case JobOp::TrooperAction:
        resp = HandleTrooperAction(client, inMission, clientState, gameState, isReplaying, job.trooperId,
                                   job.actionPayload);
        break;
    case JobOp::ExecuteGoCode:
        resp = HandleExecuteGoCode(client, inMission, clientState, gameState, gameTimeMs, isDeploying, isReplaying,
                                   isTutorialUnpauseBlocked, job.gocodeValue);
        break;
    }

    std::lock_guard<std::mutex> jlk(job.mtx);
    if (!job.cancelled) {
        job.response = std::move(resp);
        job.completed = true;
    }
    job.cv.notify_all();
}

std::string BridgeCore::BuildHealthJson(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                        uint32_t gameFlags, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                        bool isReplaying, bool isTutorialUnpauseBlocked, uint64_t tick)
{
    const bool resumeLocked = (gameFlags & static_cast<uint32_t>(sym::GameFlag_ResumeLock.Get())) != 0;
    const bool firstUnpauseDone = (gameFlags & static_cast<uint32_t>(sym::GameFlag_FirstUnpause.Get())) != 0;

    JsonWriter w;
    w.BeginObject();
    w.Key("ok");
    w.Bool(true);
    w.Comma();
    w.Key("plugin_name");
    w.String("dk2_ai_bridge");
    w.Comma();
    w.Key("plugin_version");
    w.String("0.2.1-phase35a");
    w.Comma();
    w.Key("dk2ml_api_version");
    w.UInt(api_ ? api_->apiVersion : 0);
    w.Comma();
    w.Key("game_version");
    w.UInt(api_ ? api_->GetGameVersion() : 0);
    w.Comma();
    w.Key("expected_timestamp");
    w.HexU32(kExpectedExeTimestamp);
    w.Comma();
    w.Key("actual_timestamp");
    w.HexU32(actualTimestamp_);
    w.Comma();
    w.Key("timestamp_ok");
    w.Bool(actualTimestamp_ == kExpectedExeTimestamp);
    w.Comma();
    w.Key("in_mission");
    w.Bool(inMission);
    w.Comma();
    w.Key("m_state");
    w.Int(clientState);
    w.Comma();
    w.Key("m_state_name");
    w.String(ClientStateName(clientState));
    w.Comma();
    w.Key("m_game_state");
    w.Int(gameState);
    w.Comma();
    w.Key("m_game_state_name");
    w.String(CommonGameStateName(gameState));
    w.Comma();
    w.Key("m_game_flags");
    w.HexU32(gameFlags);
    w.Comma();
    w.Key("is_paused");
    w.Bool(isPaused);
    w.Comma();
    w.Key("resume_locked");
    w.Bool(resumeLocked);
    w.Comma();
    w.Key("first_unpause_done");
    w.Bool(firstUnpauseDone);
    w.Comma();
    w.Key("is_deploying");
    w.Bool(isDeploying);
    w.Comma();
    w.Key("is_replaying");
    w.Bool(isReplaying);
    w.Comma();
    w.Key("unpause_blocked_by_tutorial");
    w.Bool(isTutorialUnpauseBlocked);
    w.Comma();
    w.Key("game_time_ms");
    w.Int(gameTimeMs);
    w.Comma();
    w.Key("update_ticks");
    w.UInt(tick);
    w.Comma();
    w.Key("auto_pause_on_new_enemy");
    w.Bool(autoPauseEvents_.newEnemy);
    w.Comma();
    w.Key("auto_pause_events");
    WriteAutoPauseEventsConfig(w, autoPauseEvents_);
    w.Comma();
    w.Key("max_run_ms");
    w.Int(maxRunMs_);
    w.Comma();
    w.Key("last_auto_pause");
    WriteAutoPauseRecord(w, lastAutoPause_);
    w.Comma();

    // Runtime container & struct layout diagnostics
    w.Key("list_diag");
    w.BeginObject();
    w.Key("sizeof_list_vec2_pdb");
    w.UInt(sym::ListVec2_size.Get());
    w.Comma();
    w.Key("sizeof_list_vec2_cpp");
    w.UInt(sizeof(DkList<Vec2>));
    w.Comma();
    w.Key("sizeof_linked_list_pdb");
    w.UInt(sym::LinkedListHuman_size.Get());
    w.Comma();
    w.Key("sizeof_equipment_client_pdb");
    w.UInt(sym::EquipmentClient_size.Get());
    w.Comma();
    w.Key("sizeof_actionwp_pdb");
    w.UInt(sym::ActionWP_size.Get());
    w.Comma();
    w.Key("sizeof_roe_pdb");
    w.UInt(sym::ROE_size.Get());

    if (inMission && client) {
        bool sampledHuman = false;
        ForEachTypeListEntity(sym::HumanClient_typeList, sym::HumanClient_linkType, [&](void* human) {
            if (sampledHuman || !IsEntityAliveAndValid(human)) return;
            void* tpl = sym::EntityCommon_m_pTemplate(human);
            if (!tpl || sym::HumanTemplate_type(tpl) != sym::HumanType_GoodGuy.Get()) return;
            const auto& fov = sym::HumanClient_m_fov(human);
            const char* wpBase = static_cast<const char*>(human) + sym::HumanClient_m_path.Offset() +
                                 sym::Path_m_waypoints.Offset();
            const auto& pts = sym::Waypoints_m_vPoints(wpBase);

            w.Comma();
            w.Key("sample_trooper_fov");
            w.BeginObject();
            w.Key("m_size_capacity");
            w.Int(fov.m_size);
            w.Comma();
            w.Key("m_elements_count");
            w.Int(fov.m_elements);
            w.Comma();
            w.Key("data_non_null");
            w.Bool(fov.m_list != nullptr);
            w.Comma();
            w.Key("m_bUserMemory");
            w.Bool(fov.m_bUserMemory != 0);
            w.Comma();
            w.Key("invariant_ok");
            w.Bool(fov.m_elements >= 0 && fov.m_elements <= fov.m_size);
            w.EndObject();

            w.Comma();
            w.Key("sample_trooper_path_pts");
            w.BeginObject();
            w.Key("m_size_capacity");
            w.Int(pts.m_size);
            w.Comma();
            w.Key("m_elements_count");
            w.Int(pts.m_elements);
            w.Comma();
            w.Key("data_non_null");
            w.Bool(pts.m_list != nullptr);
            w.Comma();
            w.Key("invariant_ok");
            w.Bool(pts.m_elements >= 0 && pts.m_elements <= pts.m_size);
            w.EndObject();

            sampledHuman = true;
        });

        bool sampledWall = false;
        ForEachTypeListEntity(sym::WallClient_typeList, sym::WallClient_linkType, [&](void* wall) {
            if (sampledWall) return;
            const auto& outlines = sym::WallClient_m_outlines(wall);
            w.Comma();
            w.Key("sample_wall_outlines");
            w.BeginObject();
            w.Key("m_size_capacity");
            w.Int(outlines.m_size);
            w.Comma();
            w.Key("m_elements_count");
            w.Int(outlines.m_elements);
            w.Comma();
            w.Key("data_non_null");
            w.Bool(outlines.m_list != nullptr);
            w.Comma();
            w.Key("invariant_ok");
            w.Bool(outlines.m_elements >= 0 && outlines.m_elements <= outlines.m_size);
            w.EndObject();
            sampledWall = true;
        });
    }
    w.EndObject();
    w.EndObject();
    return w.Take();
}

std::string BridgeCore::BuildStateJson(void* client, int32_t gameState, uint32_t gameFlags, int32_t gameTimeMs,
                                       bool isPaused, bool isDeploying, bool isReplaying,
                                       bool isTutorialUnpauseBlocked, bool includeFov)
{
    const bool resumeLocked = (gameFlags & static_cast<uint32_t>(sym::GameFlag_ResumeLock.Get())) != 0;
    const bool firstUnpauseDone = (gameFlags & static_cast<uint32_t>(sym::GameFlag_FirstUnpause.Get())) != 0;
    const bool missionEnded = (gameState == sym::GameState_Ended.Get());
    const char* endReasonPtr =
        reinterpret_cast<const char*>(static_cast<const char*>(client) + sym::GameClient_m_mapEndReason.Offset());

    JsonWriter w;
    w.Reserve(24576);
    w.BeginObject();
    w.Key("ok");
    w.Bool(true);
    w.Comma();

    // 1. Mission metadata
    void* map = sym::GameCommon_m_pMap(client);
    w.Key("mission");
    w.BeginObject();
    w.Key("map_xml");
    w.String(map ? SafeCString(sym::Map_m_szXMLFileName(map)) : "");
    w.Comma();
    w.Key("map_name");
    w.String(map ? SafeCString(sym::Map_m_szName(map)) : "");
    w.Comma();
    w.Key("width_meters");
    w.Int(map ? sym::Map_m_widthMeters(map) : 0);
    w.Comma();
    w.Key("height_meters");
    w.Int(map ? sym::Map_m_heightMeters(map) : 0);
    w.Comma();
    int32_t scenType = 0;
    int32_t numDeployable = 0;
    if (map) {
        const char* scenPtr = static_cast<const char*>(map) + sym::Map_m_scenario.Offset();
        scenType = sym::Scenario_type(scenPtr);
        numDeployable = sym::Scenario_numDeployableTroops(scenPtr);
    }
    w.Key("scenario_type");
    w.Int(scenType);
    w.Comma();
    w.Key("scenario_type_name");
    w.String(ScenarioTypeName(scenType));
    w.Comma();
    w.Key("num_deployable_troops");
    w.Int(numDeployable);
    w.Comma();
    w.Key("is_night");
    w.Bool(sym::GameCommon_m_isNightTime(client));
    w.Comma();
    w.Key("game_state");
    w.Int(gameState);
    w.Comma();
    w.Key("game_state_name");
    w.String(CommonGameStateName(gameState));
    w.Comma();
    w.Key("mission_ended");
    w.Bool(missionEnded);
    w.Comma();
    w.Key("map_end_reason");
    w.String(SafeCString(endReasonPtr, 64));
    w.Comma();
    w.Key("game_time_ms");
    w.Int(gameTimeMs);
    w.Comma();
    w.Key("m_game_flags");
    w.HexU32(gameFlags);
    w.Comma();
    w.Key("is_paused");
    w.Bool(isPaused);
    w.Comma();
    w.Key("resume_locked");
    w.Bool(resumeLocked);
    w.Comma();
    w.Key("first_unpause_done");
    w.Bool(firstUnpauseDone);
    w.Comma();
    w.Key("is_deploying");
    w.Bool(isDeploying);
    w.Comma();
    w.Key("is_replaying");
    w.Bool(isReplaying);
    w.Comma();
    w.Key("unpause_blocked_by_tutorial");
    w.Bool(isTutorialUnpauseBlocked);
    w.Comma();
    w.Key("slowmo");
    w.Bool((gameFlags & static_cast<uint32_t>(sym::GameFlag_Slowmo.Get())) != 0);
    w.Comma();
    w.Key("alarm_sounded");
    w.Bool((gameFlags & static_cast<uint32_t>(sym::GameFlag_AlarmSounded.Get())) != 0);
    w.Comma();
    w.Key("combat_started");
    w.Bool((gameFlags & static_cast<uint32_t>(sym::GameFlag_CombatStarted.Get())) != 0);
    w.EndObject();
    w.Comma();

    // 2. Auto-pause telemetry
    w.Key("auto_pause_on_new_enemy");
    w.Bool(autoPauseEvents_.newEnemy);
    w.Comma();
    w.Key("auto_pause_events");
    WriteAutoPauseEventsConfig(w, autoPauseEvents_);
    w.Comma();
    w.Key("max_run_ms");
    w.Int(maxRunMs_);
    w.Comma();
    w.Key("last_auto_pause");
    WriteAutoPauseRecord(w, lastAutoPause_);
    w.Comma();

    // Pre-collect synced ActionWP_Client entries grouped by ownerId
    struct ActionWpSnap {
        uint32_t id = 0;
        DkActionWP act{};
    };
    std::unordered_map<uint32_t, std::vector<ActionWpSnap>> actionsByOwner;
    ForEachSyncedActionWP([&](void* awp) {
        ActionWpSnap snap{};
        snap.id = sym::EntityCommon_m_id(awp);
        snap.act = sym::ActionWPClient_m_action(awp);
        actionsByOwner[snap.act.ownerId].push_back(snap);
    });
    for (auto& [owner, list] : actionsByOwner) {
        (void)owner;
        std::sort(list.begin(), list.end(), [](const ActionWpSnap& a, const ActionWpSnap& b) {
            if (a.act.wpIndex != b.act.wpIndex) return a.act.wpIndex < b.act.wpIndex;
            return a.id < b.id;
        });
    }

    // 3. Collect Client-only humans (STRICT FAIRNESS GATE)
    std::vector<void*> troopers;
    std::vector<void*> visibleEnemies;
    std::vector<void*> visibleOthers;
    std::vector<void*> ghosts;

    const int64_t goodGuyType = sym::HumanType_GoodGuy.Get();
    const int64_t badGuyType = sym::HumanType_BadGuy.Get();
    const uint32_t deleteFlag = static_cast<uint32_t>(sym::EntityFlag_DeleteMe.Get());

    ForEachTypeListEntity(sym::HumanClient_typeList, sym::HumanClient_linkType, [&](void* human) {
        if ((sym::EntityCommon_m_flags(human) & deleteFlag) != 0) {
            return;
        }
        void* tpl = sym::EntityCommon_m_pTemplate(human);
        if (!tpl) {
            return;
        }
        const int32_t hType = sym::HumanTemplate_type(tpl);
        if (hType == goodGuyType) {
            if (IsEntityAliveAndValid(human)) {
                troopers.push_back(human);
            }
            return;
        }

        // NON-FRIENDLY UNIT: MANDATORY FOW WHITELIST CHECK
        const bool hiddenInFow = sym::EntityClient_m_bHiddenInFOW(human);
        if (!hiddenInFow) {
            if (hType == badGuyType) {
                visibleEnemies.push_back(human);
            } else {
                visibleOthers.push_back(human);
            }
        } else {
            // Only expose client-rendered last-known-position ghost if fading ghost is active.
            if (sym::HumanClient_m_ghostFadeTime(human) > 0) {
                ghosts.push_back(human);
            }
        }
    });

    const int32_t invSlots = static_cast<int32_t>(sym::Inventory_NumValues.Get());
    const uint32_t eqpStride = sym::EquipmentClient_size.Get();
    const uint32_t flagDisabled = static_cast<uint32_t>(sym::ActionFlag_Disabled.Get());
    const uint32_t flagTriggered = static_cast<uint32_t>(sym::ActionFlag_Triggered.Get());
    const uint32_t flagLocked = static_cast<uint32_t>(sym::ActionFlag_Locked.Get());
    const uint32_t flagOrphan = static_cast<uint32_t>(sym::ActionFlag_Orphan.Get());
    const uint32_t flagInvalid = static_cast<uint32_t>(sym::ActionFlag_Invalid.Get());

    // 3a. Friendly alive troopers
    w.Key("troopers");
    w.BeginArray();
    for (size_t i = 0; i < troopers.size(); ++i) {
        if (i > 0) w.Comma();
        void* h = troopers[i];
        void* tpl = sym::EntityCommon_m_pTemplate(h);
        const uint32_t tid = sym::EntityCommon_m_id(h);
        const Vec3 origin = sym::EntityCommon_m_origin(h);
        const Vec3 fwd = sym::EntityCommon_m_forward(h);
        const Vec3 aim = sym::HumanClient_m_aimDirection(h);
        const Vec3 head = sym::HumanClient_m_headDirection(h);
        const DkROE roe = sym::HumanClient_m_roe(h);

        const char* humanIdPtr = static_cast<const char*>(h) + sym::HumanClient_m_humanId.Offset();
        std::string displayName = SafeStaticString48(sym::HumanId_name(humanIdPtr));
        if (displayName.empty()) {
            displayName = SafeCString(sym::EntityCommon_m_szName(h));
        }

        const char* wpPtr =
            static_cast<const char*>(h) + sym::HumanClient_m_path.Offset() + sym::Path_m_waypoints.Offset();
        const int32_t wpIdx = sym::Waypoints_m_iCurrentIndex(wpPtr);
        const auto& wpPts = sym::Waypoints_m_vPoints(wpPtr);
        const int32_t wpCount = SafeListCount(wpPts, 4096);
        const bool pathIdle = (wpCount == 0) || (wpIdx < 0) || (wpIdx >= wpCount);

        const int32_t curCmd = sym::HumanClient_m_currentCommand(h);
        const int32_t eqSlot = sym::HumanClient_m_equippedInventorySlot(h);

        w.BeginObject();
        w.Key("id");
        w.UInt(tid);
        w.Comma();
        w.Key("name");
        w.String(displayName);
        w.Comma();
        w.Key("unit");
        w.String(SafeStaticString48(sym::HumanTemplate_unitName(tpl)));
        w.Comma();
        w.Key("class_name");
        w.String(SafeStaticString48(sym::HumanTemplate_className(tpl)));
        w.Comma();
        w.Key("playable");
        w.Bool(sym::HumanClient_IsPlayableHuman(h));
        w.Comma();
        w.Key("pos");
        w.Vec3(origin.x, origin.y, origin.z);
        w.Comma();
        w.Key("forward");
        w.Vec3(fwd.x, fwd.y, fwd.z);
        w.Comma();
        w.Key("aim_dir");
        w.Vec3(aim.x, aim.y, aim.z);
        w.Comma();
        w.Key("head_dir");
        w.Vec3(head.x, head.y, head.z);
        w.Comma();
        w.Key("health");
        w.Float(sym::EntityCommon_m_health(h));
        w.Comma();
        w.Key("crouched");
        w.Bool(sym::HumanClient_m_isCrouched(h));
        w.Comma();
        w.Key("sprinting");
        w.Bool(sym::HumanClient_m_sprinting(h));
        w.Comma();
        w.Key("suppressed");
        w.Bool(sym::HumanClient_m_isSuppressed(h));
        w.Comma();
        w.Key("pinned");
        w.Bool(sym::HumanClient_m_isPinned(h));
        w.Comma();
        w.Key("burning");
        w.Bool(sym::HumanClient_m_isBurning(h));
        w.Comma();
        w.Key("aiming_down_sights");
        w.Bool(sym::HumanClient_m_isAimingDownSights(h));
        w.Comma();
        w.Key("roe");
        w.BeginObject();
        w.Key("silent");
        w.Bool(roe.silent != 0);
        w.Comma();
        w.Key("always_wait");
        w.Bool(roe.alwaysWait != 0);
        w.EndObject();
        w.Comma();
        w.Key("move_speed");
        w.Float(sym::HumanClient_m_moveSpeed(h));
        w.Comma();
        w.Key("current_command");
        w.Int(curCmd);
        w.Comma();
        w.Key("current_command_name");
        w.String(HumanCommandName(curCmd));
        w.Comma();
        w.Key("path_idle");
        w.Bool(pathIdle);
        w.Comma();
        w.Key("waypoint_index");
        w.Int(wpIdx);
        w.Comma();
        w.Key("waypoint_count");
        w.Int(wpCount);
        w.Comma();
        w.Key("path_points");
        w.BeginArray();
        for (int32_t k = 0; k < wpCount; ++k) {
            if (k > 0) w.Comma();
            w.Vec2(wpPts.m_list[k].x, wpPts.m_list[k].z);
        }
        w.EndArray();
        w.Comma();
        w.Key("action_waypoints");
        w.BeginArray();
        if (auto itAct = actionsByOwner.find(tid); itAct != actionsByOwner.end()) {
            const auto& alist = itAct->second;
            for (size_t k = 0; k < alist.size(); ++k) {
                if (k > 0) w.Comma();
                const ActionWpSnap& s = alist[k];
                w.BeginObject();
                w.Key("id");
                w.UInt(s.id);
                w.Comma();
                w.Key("type");
                w.Int(s.act.type);
                w.Comma();
                w.Key("type_name");
                w.String(ActionTypeName(s.act.type));
                w.Comma();
                w.Key("wp_index");
                w.Int(s.act.wpIndex);
                w.Comma();
                w.Key("origin");
                w.Vec3(s.act.origin.x, s.act.origin.y, s.act.origin.z);
                w.Comma();
                w.Key("direction");
                w.Vec3(s.act.direction.x, s.act.direction.y, s.act.direction.z);
                w.Comma();
                w.Key("v1");
                w.Vec3(s.act.v1.x, s.act.v1.y, s.act.v1.z);
                w.Comma();
                w.Key("v2_x");
                w.Float(s.act.v2.x);
                w.Comma();
                w.Key("target_id");
                w.UInt(s.act.targetId);
                w.Comma();
                w.Key("inventory_slot");
                w.Int(s.act.inventoryItem);
                w.Comma();
                w.Key("inventory_slot_name");
                w.String(InventorySlotName(s.act.inventoryItem));
                w.Comma();
                w.Key("gocode");
                w.Int(s.act.gocode);
                w.Comma();
                w.Key("gocode_name");
                w.String(GoCodeName(s.act.gocode));
                w.Comma();
                w.Key("flags");
                w.UInt(s.act.flags);
                w.Comma();
                w.Key("disabled");
                w.Bool((s.act.flags & flagDisabled) != 0);
                w.Comma();
                w.Key("triggered");
                w.Bool((s.act.flags & flagTriggered) != 0);
                w.Comma();
                w.Key("locked");
                w.Bool((s.act.flags & flagLocked) != 0);
                w.Comma();
                w.Key("orphan");
                w.Bool((s.act.flags & flagOrphan) != 0);
                w.Comma();
                w.Key("invalid");
                w.Bool((s.act.flags & flagInvalid) != 0);
                w.Comma();
                w.Key("state");
                w.Int(s.act.state);
                w.EndObject();
            }
        }
        w.EndArray();
        w.Comma();
        w.Key("equipped_slot");
        w.Int(eqSlot);
        w.Comma();
        w.Key("equipped_slot_name");
        w.String(InventorySlotName(eqSlot));
        w.Comma();

        // Inventory quantities
        w.Key("inventory");
        w.BeginArray();
        const char* invBase = static_cast<const char*>(h) + sym::HumanClient_m_inventory.Offset();
        bool firstItem = true;
        const int32_t maxSlots = (std::min)(invSlots, 27);
        for (int32_t s = 0; s < maxSlots; ++s) {
            const char* slotPtr = invBase + static_cast<size_t>(s) * eqpStride;
            void* eqTpl = sym::EquipmentClient_pItem(slotPtr);
            if (!eqTpl) continue;
            if (!firstItem) w.Comma();
            firstItem = false;

            const int32_t eqType = sym::EquipmentTemplate_type(eqTpl);
            w.BeginObject();
            w.Key("slot");
            w.Int(s);
            w.Comma();
            w.Key("slot_name");
            w.String(InventorySlotName(s));
            w.Comma();
            w.Key("item_name");
            w.String(SafeHashedString(sym::EquipmentTemplate_name(eqTpl)));
            w.Comma();
            w.Key("item_type");
            w.Int(eqType);
            w.Comma();
            w.Key("item_type_name");
            w.String(EquipmentTypeName(eqType));
            w.Comma();
            w.Key("state");
            w.Int(sym::EquipmentClient_state(slotPtr));
            w.Comma();
            w.Key("quantity");
            w.Int(sym::EquipmentClient_quantity(slotPtr));
            w.EndObject();
        }
        w.EndArray();

        if (includeFov) {
            const auto& fov = sym::HumanClient_m_fov(h);
            const int32_t fovCount = SafeListCount(fov, 4096);
            w.Comma();
            w.Key("fov_polygon");
            w.BeginArray();
            for (int32_t k = 0; k < fovCount; ++k) {
                if (k > 0) w.Comma();
                w.Vec2(fov.m_list[k].x, fov.m_list[k].y);
            }
            w.EndArray();
        }
        w.EndObject();
    }
    w.EndArray();
    w.Comma();

    // 3b. Visible enemies (strictly !m_bHiddenInFOW)
    auto writeVisibleNonFriendly = [&](void* h) {
        void* tpl = sym::EntityCommon_m_pTemplate(h);
        const Vec3 origin = sym::EntityCommon_m_origin(h);
        const Vec3 fwd = sym::EntityCommon_m_forward(h);
        const Vec3 aim = sym::HumanClient_m_aimDirection(h);
        const int32_t hType = sym::HumanTemplate_type(tpl);
        const int32_t cmd = sym::HumanClient_m_currentCommand(h);

        w.BeginObject();
        w.Key("id");
        w.UInt(sym::EntityCommon_m_id(h));
        w.Comma();
        w.Key("template_name");
        w.String(ReadTemplateName(h));
        w.Comma();
        w.Key("human_type");
        w.Int(hType);
        w.Comma();
        w.Key("human_type_name");
        w.String(HumanTypeName(hType));
        w.Comma();
        w.Key("alive");
        w.Bool(IsEntityAliveAndValid(h));
        w.Comma();
        w.Key("pos");
        w.Vec3(origin.x, origin.y, origin.z);
        w.Comma();
        w.Key("forward");
        w.Vec3(fwd.x, fwd.y, fwd.z);
        w.Comma();
        w.Key("aim_dir");
        w.Vec3(aim.x, aim.y, aim.z);
        w.Comma();
        w.Key("health");
        w.Float(sym::EntityCommon_m_health(h));
        w.Comma();
        w.Key("crouched");
        w.Bool(sym::HumanClient_m_isCrouched(h));
        w.Comma();
        w.Key("surrendered");
        w.Bool(sym::HumanClient_m_isSurrendered(h));
        w.Comma();
        w.Key("needs_rescue");
        w.Bool(sym::HumanClient_m_needsRescue(h));
        w.Comma();
        w.Key("spotted");
        w.Bool(sym::HumanClient_m_isSpotted(h));
        w.Comma();
        w.Key("partially_visible");
        w.Bool(sym::HumanClient_m_partiallyVisible(h));
        w.Comma();
        w.Key("in_darkness");
        w.Bool(sym::HumanClient_m_isInDarkness(h));
        w.Comma();
        w.Key("hidden_in_fow");
        w.Bool(false); // Guaranteed by whitelist gate
        w.Comma();
        w.Key("current_command");
        w.Int(cmd);
        w.Comma();
        w.Key("current_command_name");
        w.String(HumanCommandName(cmd));
        w.EndObject();
    };

    w.Key("visible_enemies");
    w.BeginArray();
    for (size_t i = 0; i < visibleEnemies.size(); ++i) {
        if (i > 0) w.Comma();
        writeVisibleNonFriendly(visibleEnemies[i]);
    }
    w.EndArray();
    w.Comma();

    w.Key("visible_others");
    w.BeginArray();
    for (size_t i = 0; i < visibleOthers.size(); ++i) {
        if (i > 0) w.Comma();
        writeVisibleNonFriendly(visibleOthers[i]);
    }
    w.EndArray();
    w.Comma();

    // 3c. Last-known ghosts (only when game itself renders fading ghost: m_ghostFadeTime > 0)
    w.Key("last_known_ghosts");
    w.BeginArray();
    for (size_t i = 0; i < ghosts.size(); ++i) {
        if (i > 0) w.Comma();
        void* h = ghosts[i];
        void* tpl = sym::EntityCommon_m_pTemplate(h);
        const Vec3 origin = sym::EntityCommon_m_origin(h);
        w.BeginObject();
        w.Key("id");
        w.UInt(sym::EntityCommon_m_id(h));
        w.Comma();
        w.Key("human_type_name");
        w.String(HumanTypeName(sym::HumanTemplate_type(tpl)));
        w.Comma();
        w.Key("pos");
        w.Vec3(origin.x, origin.y, origin.z);
        w.Comma();
        w.Key("ghost_fade_time_ms");
        w.Int(sym::HumanClient_m_ghostFadeTime(h));
        w.EndObject();
    }
    w.EndArray();
    w.Comma();

    // 4. Door_Client runtime state (Client-side automatically respects FOG_HIDDEN_STATE)
    w.Key("doors");
    w.BeginArray();
    bool firstDoor = true;
    ForEachTypeListEntity(sym::DoorClient_typeList, sym::DoorClient_linkType, [&](void* door) {
        if ((sym::EntityCommon_m_flags(door) & deleteFlag) != 0) return;
        if (!firstDoor) w.Comma();
        firstDoor = false;

        const Vec3 origin = sym::EntityCommon_m_origin(door);
        const Vec3 mn = sym::EntityCommon_m_minWorld(door);
        const Vec3 mx = sym::EntityCommon_m_maxWorld(door);

        w.BeginObject();
        w.Key("id");
        w.UInt(sym::EntityCommon_m_id(door));
        w.Comma();
        w.Key("template_name");
        w.String(ReadTemplateName(door));
        w.Comma();
        w.Key("pos");
        w.Vec3(origin.x, origin.y, origin.z);
        w.Comma();
        w.Key("aabb_min");
        w.Vec3(mn.x, mn.y, mn.z);
        w.Comma();
        w.Key("aabb_max");
        w.Vec3(mx.x, mx.y, mx.z);
        w.Comma();
        w.Key("health");
        w.Float(sym::EntityCommon_m_health(door));
        w.Comma();
        w.Key("opened");
        w.Bool(sym::DoorClient_m_bOpened(door));
        w.Comma();
        w.Key("locked");
        w.Bool(sym::DoorClient_m_bLocked(door));
        w.Comma();
        w.Key("can_be_closed");
        w.Bool(sym::DoorClient_m_canBeClosed(door));
        w.Comma();
        w.Key("total_breach_time");
        w.Int(sym::DoorClient_m_totalBreachTime(door));
        w.Comma();
        w.Key("remaining_breach_time");
        w.Int(sym::DoorClient_m_remainingBreachTime(door));
        w.Comma();
        w.Key("hidden_in_fow");
        w.Bool(sym::EntityClient_m_bHiddenInFOW(door));
        w.EndObject();
    });
    w.EndArray();
    w.Comma();

    // 5. Active/in-flight smoke projectiles (strictly !m_bHiddenInFOW)
    std::vector<ActiveSmokeSnap> smokes;
    UpdateSmokeTrackersOnMainThread(gameTimeMs, &smokes);
    w.Key("active_smokes");
    w.BeginArray();
    for (size_t i = 0; i < smokes.size(); ++i) {
        if (i > 0) w.Comma();
        const ActiveSmokeSnap& sm = smokes[i];
        w.BeginObject();
        w.Key("id");
        w.UInt(sm.id);
        w.Comma();
        w.Key("owner_id");
        w.UInt(sm.ownerId);
        w.Comma();
        w.Key("pos");
        w.Vec3(sm.x, sm.y, sm.z);
        w.Comma();
        w.Key("radius_m");
        w.Float(sm.radiusMeters);
        w.Comma();
        w.Key("duration_ms");
        w.Int(sm.durationMs);
        w.Comma();
        w.Key("est_elapsed_ms");
        w.Int(sm.estElapsedMs);
        w.Comma();
        w.Key("est_remaining_ms");
        w.Int(sm.estRemainingMs);
        w.Comma();
        w.Key("status");
        w.String(sm.active ? "active" : "in_flight");
        w.Comma();
        w.Key("hidden_in_fow");
        w.Bool(false);
        w.EndObject();
    }
    w.EndArray();

    w.EndObject();
    return w.Take();
}

std::string BridgeCore::BuildGeometryJson(void* client)
{
    JsonWriter w;
    w.Reserve(65536);
    w.BeginObject();
    w.Key("ok");
    w.Bool(true);
    w.Comma();

    void* map = sym::GameCommon_m_pMap(client);
    w.Key("map");
    w.BeginObject();
    w.Key("map_xml");
    w.String(map ? SafeCString(sym::Map_m_szXMLFileName(map)) : "");
    w.Comma();
    w.Key("map_name");
    w.String(map ? SafeCString(sym::Map_m_szName(map)) : "");
    w.Comma();
    w.Key("width_meters");
    w.Int(map ? sym::Map_m_widthMeters(map) : 0);
    w.Comma();
    w.Key("height_meters");
    w.Int(map ? sym::Map_m_heightMeters(map) : 0);
    w.EndObject();
    w.Comma();

    // 1. Pathfinder 0.25m static tactical grid (upper 14-bit entity IDs & dynamic AI bits STRIPPED for fairness)
    const uint32_t staticMask =
        static_cast<uint32_t>(sym::Col_World.Get() | sym::Col_Solid.Get() | sym::Col_MovementBlock.Get() |
                              sym::Col_VisionBlock.Get() | sym::Col_Cover.Get() | sym::Col_Inaccessible.Get());

    void* pf = sym::GameCommon_m_pPathfinder(client);
    w.Key("pathfinder");
    w.BeginObject();
    int32_t pfW = pf ? sym::Pathfinder_m_width(pf) : 0;
    int32_t pfH = pf ? sym::Pathfinder_m_height(pf) : 0;
    uint32_t* cellFlags = pf ? sym::Pathfinder_m_cellFlags(pf) : nullptr;
    const bool pfValid = pf && cellFlags && pfW > 0 && pfH > 0 &&
                         (static_cast<int64_t>(pfW) * static_cast<int64_t>(pfH) <= kMaxGridCells);

    w.Key("valid");
    w.Bool(pfValid);
    w.Comma();
    w.Key("width");
    w.Int(pfValid ? pfW : 0);
    w.Comma();
    w.Key("height");
    w.Int(pfValid ? pfH : 0);
    w.Comma();
    w.Key("cell_size_meters");
    w.Float(0.25f);
    w.Comma();
    w.Key("origin_offset_cells");
    w.BeginArray();
    w.Int(pfValid ? (pfW / 2) : 0);
    w.Comma();
    w.Int(pfValid ? (pfH / 2) : 0);
    w.EndArray();
    w.Comma();
    w.Key("static_flags_mask");
    w.HexU32(staticMask);
    w.Comma();
    w.Key("flag_bits");
    w.BeginObject();
    w.Key("world");
    w.Int(sym::Col_World.Get());
    w.Comma();
    w.Key("solid");
    w.Int(sym::Col_Solid.Get());
    w.Comma();
    w.Key("movement_block");
    w.Int(sym::Col_MovementBlock.Get());
    w.Comma();
    w.Key("vision_block");
    w.Int(sym::Col_VisionBlock.Get());
    w.Comma();
    w.Key("cover");
    w.Int(sym::Col_Cover.Get());
    w.Comma();
    w.Key("inaccessible");
    w.Int(sym::Col_Inaccessible.Get());
    w.EndObject();
    w.Comma();
    w.Key("cells");
    w.BeginArray();
    if (pfValid) {
        const int32_t total = pfW * pfH;
        for (int32_t i = 0; i < total; ++i) {
            if (i > 0) w.Comma();
            w.UInt(cellFlags[i] & staticMask);
        }
    }
    w.EndArray();
    w.EndObject();
    w.Comma();

    const uint32_t deleteFlag = static_cast<uint32_t>(sym::EntityFlag_DeleteMe.Get());

    // 2. Wall_Client::m_outlines
    w.Key("walls");
    w.BeginArray();
    bool firstWall = true;
    ForEachTypeListEntity(sym::WallClient_typeList, sym::WallClient_linkType, [&](void* wall) {
        if ((sym::EntityCommon_m_flags(wall) & deleteFlag) != 0) return;
        if (!firstWall) w.Comma();
        firstWall = false;

        const Vec3 origin = sym::EntityCommon_m_origin(wall);
        const auto& outlines = sym::WallClient_m_outlines(wall);
        const int32_t numPolys = SafeListCount(outlines, 2048);

        w.BeginObject();
        w.Key("id");
        w.UInt(sym::EntityCommon_m_id(wall));
        w.Comma();
        w.Key("template_name");
        w.String(ReadTemplateName(wall));
        w.Comma();
        w.Key("pos");
        w.Vec3(origin.x, origin.y, origin.z);
        w.Comma();
        w.Key("outlines");
        w.BeginArray();
        bool firstPoly = true;
        for (int32_t p = 0; p < numPolys; ++p) {
            DkList<Vec2>* poly = outlines.m_list[p];
            if (!poly) continue;
            const int32_t numPts = SafeListCount(*poly, 4096);
            if (numPts <= 0) continue;
            if (!firstPoly) w.Comma();
            firstPoly = false;
            w.BeginArray();
            for (int32_t k = 0; k < numPts; ++k) {
                if (k > 0) w.Comma();
                w.Vec2(poly->m_list[k].x, poly->m_list[k].y);
            }
            w.EndArray();
        }
        w.EndArray();
        w.EndObject();
    });
    w.EndArray();
    w.Comma();

    // 3. Door_Client world coords & AABB
    w.Key("doors");
    w.BeginArray();
    bool firstDoor = true;
    ForEachTypeListEntity(sym::DoorClient_typeList, sym::DoorClient_linkType, [&](void* door) {
        if ((sym::EntityCommon_m_flags(door) & deleteFlag) != 0) return;
        if (!firstDoor) w.Comma();
        firstDoor = false;

        const Vec3 origin = sym::EntityCommon_m_origin(door);
        const Vec3 fwd = sym::EntityCommon_m_forward(door);
        const Vec3 mn = sym::EntityCommon_m_minWorld(door);
        const Vec3 mx = sym::EntityCommon_m_maxWorld(door);

        w.BeginObject();
        w.Key("id");
        w.UInt(sym::EntityCommon_m_id(door));
        w.Comma();
        w.Key("template_name");
        w.String(ReadTemplateName(door));
        w.Comma();
        w.Key("pos");
        w.Vec3(origin.x, origin.y, origin.z);
        w.Comma();
        w.Key("forward");
        w.Vec3(fwd.x, fwd.y, fwd.z);
        w.Comma();
        w.Key("aabb_min");
        w.Vec3(mn.x, mn.y, mn.z);
        w.Comma();
        w.Key("aabb_max");
        w.Vec3(mx.x, mx.y, mx.z);
        w.Comma();
        w.Key("opened");
        w.Bool(sym::DoorClient_m_bOpened(door));
        w.Comma();
        w.Key("locked");
        w.Bool(sym::DoorClient_m_bLocked(door));
        w.EndObject();
    });
    w.EndArray();
    w.Comma();

    // 4. Window_Client world coords & AABB
    w.Key("windows");
    w.BeginArray();
    bool firstWin = true;
    ForEachTypeListEntity(sym::WindowClient_typeList, sym::WindowClient_linkType, [&](void* win) {
        if ((sym::EntityCommon_m_flags(win) & deleteFlag) != 0) return;
        if (!firstWin) w.Comma();
        firstWin = false;

        const Vec3 origin = sym::EntityCommon_m_origin(win);
        const Vec3 fwd = sym::EntityCommon_m_forward(win);
        const Vec3 mn = sym::EntityCommon_m_minWorld(win);
        const Vec3 mx = sym::EntityCommon_m_maxWorld(win);

        w.BeginObject();
        w.Key("id");
        w.UInt(sym::EntityCommon_m_id(win));
        w.Comma();
        w.Key("template_name");
        w.String(ReadTemplateName(win));
        w.Comma();
        w.Key("pos");
        w.Vec3(origin.x, origin.y, origin.z);
        w.Comma();
        w.Key("forward");
        w.Vec3(fwd.x, fwd.y, fwd.z);
        w.Comma();
        w.Key("aabb_min");
        w.Vec3(mn.x, mn.y, mn.z);
        w.Comma();
        w.Key("aabb_max");
        w.Vec3(mx.x, mx.y, mx.z);
        w.EndObject();
    });
    w.EndArray();

    w.EndObject();
    return w.Take();
}

HttpResponse BridgeCore::HandlePauseControl(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                            uint32_t gameFlags, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                            bool isReplaying, bool isTutorialUnpauseBlocked,
                                            const PauseControlPayload& payload)
{
    const bool resumeLocked = (gameFlags & static_cast<uint32_t>(sym::GameFlag_ResumeLock.Get())) != 0;

    if (payload.autoPauseOnNewEnemy.has_value()) {
        autoPauseEvents_.newEnemy = *payload.autoPauseOnNewEnemy;
    }
    if (payload.autoPauseTrooperInjured.has_value()) {
        autoPauseEvents_.trooperInjured = *payload.autoPauseTrooperInjured;
    }
    if (payload.autoPauseTrooperPathDone.has_value()) {
        autoPauseEvents_.trooperPathDone = *payload.autoPauseTrooperPathDone;
    }
    if (payload.autoPauseMissionEnded.has_value()) {
        autoPauseEvents_.missionEnded = *payload.autoPauseMissionEnded;
    }
    if (payload.maxRunMs.has_value()) {
        maxRunMs_ = *payload.maxRunMs;
        runSegmentStartGameTimeMs_ = (!isPaused && inMission && maxRunMs_ > 0) ? gameTimeMs : -1;
    }
    if (payload.resetSeenEnemies.value_or(false)) {
        seenEnemyIds_.clear();
        lastAutoPause_ = AutoPauseRecord{};
    }

    std::string pauseAction = "none";
    if (payload.paused.has_value()) {
        if (!inMission) {
            return {409, BuildNotInMissionJson(clientState, gameState)};
        }
        if (isReplaying) {
            pauseAction = "skipped_replaying";
        } else if (isDeploying) {
            pauseAction = "skipped_deploying";
        } else if (*payload.paused) {
            if (!isPaused) {
                sym::GameClient_Pause(client, true);
                runSegmentStartGameTimeMs_ = -1;
                pauseAction = "called_pause";
            } else {
                pauseAction = "noop_already_paused";
            }
        } else {
            if (!isPaused) {
                pauseAction = "noop_already_running";
            } else if (isTutorialUnpauseBlocked) {
                pauseAction = "blocked_by_tutorial";
            } else {
                sym::GameClient_Resume(client, true);
                runSegmentStartGameTimeMs_ = gameTimeMs;
                pauseAction = "called_resume";
            }
        }
    }

    JsonWriter w;
    w.BeginObject();
    w.Key("ok");
    w.Bool(true);
    w.Comma();
    w.Key("in_mission");
    w.Bool(inMission);
    w.Comma();
    w.Key("pause_action");
    w.String(pauseAction);
    w.Comma();
    w.Key("is_paused_before");
    w.Bool(isPaused);
    w.Comma();
    w.Key("resume_locked");
    w.Bool(resumeLocked);
    w.Comma();
    w.Key("is_deploying");
    w.Bool(isDeploying);
    w.Comma();
    w.Key("unpause_blocked_by_tutorial");
    w.Bool(isTutorialUnpauseBlocked);
    w.Comma();
    w.Key("auto_pause_on_new_enemy");
    w.Bool(autoPauseEvents_.newEnemy);
    w.Comma();
    w.Key("auto_pause_events");
    WriteAutoPauseEventsConfig(w, autoPauseEvents_);
    w.Comma();
    w.Key("max_run_ms");
    w.Int(maxRunMs_);
    w.Comma();
    w.Key("seen_enemy_count");
    w.UInt(seenEnemyIds_.size());
    w.Comma();
    w.Key("last_auto_pause");
    WriteAutoPauseRecord(w, lastAutoPause_);
    w.EndObject();
    return {200, w.Take()};
}

HttpResponse BridgeCore::HandleRoeControl(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                          int32_t gameTimeMs, bool isReplaying, const RoeControlPayload& payload)
{
    if (!inMission) {
        return {409, BuildNotInMissionJson(clientState, gameState)};
    }
    if (isReplaying) {
        return {409, MakeErrorJson("replay_mode_active", "cannot modify ROE during replay")};
    }

    int32_t affectedCount = 0;
    bool calledToggleSilent = false;
    bool calledAllowShoot = false;

    if (payload.toggleSilent.value_or(false)) {
        sym::GameClient_StealthROEGlobalToggle(client);
        calledToggleSilent = true;
    }

    if (payload.silent.has_value() || payload.alwaysWait.has_value()) {
        int32_t mask = 0;
        int32_t val = 0;
        if (payload.silent.has_value()) {
            mask |= 1;
            if (*payload.silent) val |= 1;
        }
        if (payload.alwaysWait.has_value()) {
            mask |= 2;
            if (*payload.alwaysWait) val |= 2;
        }

        const int32_t evSetRoe = static_cast<int32_t>(sym::EntityEvent_HumanSetRoe.Get());
        const int32_t netAll = static_cast<int32_t>(sym::NetworkMask_All.Get());

        if (payload.trooperId.has_value()) {
            void* human = FindHumanClientById(*payload.trooperId);
            if (!human || !IsEntityAliveAndValid(human)) {
                return {404, MakeErrorJson("trooper_not_found", "alive trooper id not found")};
            }
            if (!sym::HumanClient_IsPlayableHuman(human)) {
                return {403, MakeErrorJson("trooper_not_playable", "target entity is not a playable friendly trooper")};
            }
            void* bp = sym::EntityCommon_Net_AddReliableEvent(human, evSetRoe, netAll);
            if (bp) {
                sym::BitPacker_WriteBits(bp, mask, 8);
                sym::BitPacker_WriteBits(bp, val, 8);
                ++affectedCount;
            }
        } else {
            ForEachTypeListEntity(sym::HumanClient_typeList, sym::HumanClient_linkType, [&](void* human) {
                if (!IsEntityAliveAndValid(human) || !sym::HumanClient_IsPlayableHuman(human)) {
                    return;
                }
                void* bp = sym::EntityCommon_Net_AddReliableEvent(human, evSetRoe, netAll);
                if (bp) {
                    sym::BitPacker_WriteBits(bp, mask, 8);
                    sym::BitPacker_WriteBits(bp, val, 8);
                    ++affectedCount;
                }
            });
        }
    }

    if (payload.allowShoot.value_or(false)) {
        sym::GameClient_StealthROEAllowShoot(client);
        runSegmentStartGameTimeMs_ = gameTimeMs;
        calledAllowShoot = true;
    }

    JsonWriter w;
    w.BeginObject();
    w.Key("ok");
    w.Bool(true);
    w.Comma();
    w.Key("affected_troopers");
    w.Int(affectedCount);
    w.Comma();
    w.Key("called_toggle_silent");
    w.Bool(calledToggleSilent);
    w.Comma();
    w.Key("called_allow_shoot");
    w.Bool(calledAllowShoot);
    w.EndObject();
    return {200, w.Take()};
}

HttpResponse BridgeCore::HandleTrooperPath(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                           bool isReplaying, uint32_t trooperId, const PathWritePayload& payload)
{
    (void)client;
    if (!inMission) {
        return {409, BuildNotInMissionJson(clientState, gameState)};
    }
    if (isReplaying) {
        return {409, MakeErrorJson("replay_mode_active", "cannot write trooper path during replay")};
    }

    void* human = FindHumanClientById(trooperId);
    if (!human || !IsEntityAliveAndValid(human)) {
        return {404, MakeErrorJson("trooper_not_found", "alive trooper id not found")};
    }
    if (!sym::HumanClient_IsPlayableHuman(human)) {
        return {403, MakeErrorJson("trooper_not_playable", "target entity is not a playable friendly trooper")};
    }

    void* pathPtr = static_cast<char*>(human) + sym::HumanClient_m_path.Offset();
    const Vec3 origin = sym::EntityCommon_m_origin(human);

    // 1. Unconditionally clear existing client path and send ONE EV_HUMAN_PATH_MODIFY(op=2, start=0, count=0)
    //    so server deletes old waypoints & old ActionWPs even when old count <= 1.
    sym::HumanClient_m_pathEditMode(human) = 0;
    {
        int32_t* branchIdx = &sym::HumanClient_m_pathEditBranchIndices(human);
        branchIdx[0] = 0;
        branchIdx[1] = 0;
    }
    bool dummyAdded = false;
    sym::Path_DeletePathFromIndexOnward(pathPtr, 0, origin.x, origin.z, dummyAdded);
    {
        void* bp = sym::EntityCommon_Net_AddReliableEvent(
            human, static_cast<int32_t>(sym::EntityEvent_HumanPathModify.Get()),
            static_cast<int32_t>(sym::NetworkMask_All.Get()));
        if (!bp) {
            return {500, MakeErrorJson("net_event_failed", "Net_AddReliableEvent returned null")};
        }
        sym::BitPacker_WriteBits(bp, 2 /*op=delete*/, 3);
        sym::BitPacker_WriteVarUInt(bp, 0u /*startIndex*/);
        sym::BitPacker_WriteVarUInt(bp, 0u /*numPoints*/);
    }

    // Clear path-done edge tracker so manual path clear/overwrite never fires spurious trooper_path_done.
    trooperTrackers_[trooperId].wasMovingOnPath = false;

    if (payload.points.empty()) {
        JsonWriter w;
        w.BeginObject();
        w.Key("ok");
        w.Bool(true);
        w.Comma();
        w.Key("trooper_id");
        w.UInt(trooperId);
        w.Comma();
        w.Key("cleared");
        w.Bool(true);
        w.Comma();
        w.Key("requested_points");
        w.Int(0);
        w.Comma();
        w.Key("waypoint_count");
        w.Int(0);
        w.EndObject();
        return {200, w.Take()};
    }

    // 2. StartPathEdit from trooper's current world origin (m_path is now empty, so StartPathEdit
    //    sets m_pathEditMode=1, seeds coarse path with origin, and does NOT re-send a delete packet).
    sym::HumanClient_StartPathEdit(human, 0, origin.x, origin.z);

    // 3. Feed each requested polyline segment with <=0.5m sub-steps into Path::AddToPath (MoveAndSlide + 1/15m spline).
    Vec2 cur{origin.x, origin.z};
    std::vector<DkActionWP> collectedAutoActions;

    for (const Vec2& target : payload.points) {
        const float dx = target.x - cur.x;
        const float dz = target.y - cur.y;
        const float segDist = std::hypot(dx, dz);
        if (segDist < 0.01f) {
            continue;
        }
        const int steps = (std::min)((std::max)(1, static_cast<int>(std::ceil(segDist / kPathSubstepMeters))), 256);
        for (int s = 1; s <= steps; ++s) {
            const float t = static_cast<float>(s) / static_cast<float>(steps);
            const float sx = cur.x + dx * t;
            const float sz = cur.y + dz * t;

            // Path::AddToPath writes into actionBuf[idx % 32]; always pass a 32-element buffer.
            DkActionWP actionBuf[32]{};
            int32_t outStart = 0;
            int32_t outAdded = 0;
            int32_t outNumActions = 0;
            sym::Path_AddToPath(pathPtr, human, sx, sz, outStart, outAdded, actionBuf, 32, outNumActions);

            if (payload.autoActions && outNumActions > 0) {
                const int32_t capped = (std::min)(outNumActions, 32);
                for (int32_t k = 0; k < capped && collectedAutoActions.size() < 32; ++k) {
                    const DkActionWP& cand = actionBuf[k];
                    bool dup = false;
                    for (const auto& existing : collectedAutoActions) {
                        if (existing.type == cand.type && existing.targetId == cand.targetId &&
                            existing.wpIndex == cand.wpIndex) {
                            dup = true;
                            break;
                        }
                    }
                    if (!dup) {
                        collectedAutoActions.push_back(cand);
                    }
                }
            }
        }
        cur = sym::Path_m_pathEndPoint(pathPtr);
    }

    // 4. Finalize local path via Path::AddToPath_End and reset edit mode directly (instead of calling
    //    FinishPathEdit(true), which would emit a partial trailing EV_HUMAN_PATH_MODIFY), then emit ONE
    //    clean NotifyServerOfPathModification for [0 .. finalCount - 1] with zero duplicate sends.
    sym::Path_AddToPathEnd(pathPtr);
    sym::HumanClient_m_pathEditMode(human) = 0;
    {
        int32_t* branchIdx = &sym::HumanClient_m_pathEditBranchIndices(human);
        branchIdx[0] = 0;
        branchIdx[1] = 0;
    }

    const void* wpPtr = static_cast<const char*>(pathPtr) + sym::Path_m_waypoints.Offset();
    const auto& wpPts = sym::Waypoints_m_vPoints(wpPtr);
    const int32_t finalCount = SafeListCount(wpPts, 16383);
    const Vec2 endPt = sym::Path_m_pathEndPoint(pathPtr);
    const uint32_t blockerId = sym::Path_m_pathBlockerEntity(pathPtr);

    int32_t sentAutoActions = 0;
    if (finalCount > 0) {
        if (payload.autoActions && !collectedAutoActions.empty()) {
            sentAutoActions = static_cast<int32_t>((std::min)(collectedAutoActions.size(), static_cast<size_t>(32)));
        }
        sym::HumanClient_NotifyServerOfPathModification(
            human, wpPtr, 0, finalCount, sentAutoActions,
            sentAutoActions > 0 ? collectedAutoActions.data() : nullptr, false);
    }

    if (api_) {
        api_->Log("path written for trooper %u: input_pts=%zu -> waypoints=%d end=(%.2f,%.2f) auto_actions=%d",
                  trooperId, payload.points.size(), finalCount, endPt.x, endPt.y, sentAutoActions);
    }

    JsonWriter w;
    w.BeginObject();
    w.Key("ok");
    w.Bool(true);
    w.Comma();
    w.Key("trooper_id");
    w.UInt(trooperId);
    w.Comma();
    w.Key("cleared");
    w.Bool(false);
    w.Comma();
    w.Key("requested_points");
    w.UInt(payload.points.size());
    w.Comma();
    w.Key("waypoint_count");
    w.Int(finalCount);
    w.Comma();
    w.Key("path_start");
    w.Vec2(origin.x, origin.z);
    w.Comma();
    w.Key("path_end");
    w.Vec2(endPt.x, endPt.y);
    w.Comma();
    w.Key("blocked_by_entity");
    w.UInt(blockerId);
    w.Comma();
    w.Key("auto_actions_sent");
    w.Int(sentAutoActions);
    w.EndObject();
    return {200, w.Take()};
}

HttpResponse BridgeCore::HandleTrooperAction(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                             bool isReplaying, uint32_t trooperId, const ActionWritePayload& payload)
{
    if (!inMission) {
        return {409, BuildNotInMissionJson(clientState, gameState)};
    }
    if (isReplaying) {
        return {409, MakeErrorJson("replay_mode_active", "cannot write action waypoint during replay")};
    }

    void* human = FindHumanClientById(trooperId);
    if (!human || !IsEntityAliveAndValid(human)) {
        return {404, MakeErrorJson("trooper_not_found", "alive trooper id not found")};
    }
    if (!sym::HumanClient_IsPlayableHuman(human)) {
        return {403, MakeErrorJson("trooper_not_playable", "target entity is not a playable friendly trooper")};
    }

    // 1. Resolve eActionType
    int32_t actionType = 0;
    if (payload.typeName.has_value()) {
        if (!TryParseActionTypeName(*payload.typeName, actionType)) {
            return {400, MakeErrorJson("invalid_action_type", "unsupported action type '" + *payload.typeName + "'")};
        }
    } else if (payload.typeValue.has_value()) {
        actionType = *payload.typeValue;
        if (actionType <= 0 || actionType >= 50) {
            return {400, MakeErrorJson("invalid_action_type", "numeric action type out of valid range")};
        }
    } else {
        return {400, MakeErrorJson("missing_action_type", "required field 'type' is missing")};
    }

    // 2. Resolve wpIndex and wpOrigin from trooper's current client path (or current origin if path empty)
    const Vec3 humanOrigin = sym::EntityCommon_m_origin(human);
    const char* wpPtr =
        static_cast<const char*>(human) + sym::HumanClient_m_path.Offset() + sym::Path_m_waypoints.Offset();
    const int32_t curWpIdx = sym::Waypoints_m_iCurrentIndex(wpPtr);
    const auto& wpPts = sym::Waypoints_m_vPoints(wpPtr);
    const int32_t wpCount = SafeListCount(wpPts, 16383);

    int32_t resolvedWpIndex = 0;
    Vec3 resolvedOrigin = humanOrigin;

    if (payload.wpIndex.has_value()) {
        const int32_t reqIdx = *payload.wpIndex;
        if (reqIdx == -1) {
            resolvedWpIndex = (wpCount > 0) ? (wpCount - 1) : 0;
        } else if (wpCount == 0 && reqIdx == 0) {
            resolvedWpIndex = 0;
        } else if (reqIdx >= 0 && reqIdx < wpCount) {
            resolvedWpIndex = reqIdx;
        } else {
            return {400, MakeErrorJson("invalid_wp_index",
                                       "wp_index=" + std::to_string(reqIdx) +
                                           " out of range for waypoint_count=" + std::to_string(wpCount))};
        }
        if (wpCount > 0 && resolvedWpIndex < wpCount) {
            resolvedOrigin = wpPts.m_list[resolvedWpIndex];
        }
    } else if (payload.pos.has_value()) {
        if (wpCount > 0) {
            const int32_t startSearch = (curWpIdx >= 0 && curWpIdx < wpCount) ? curWpIdx : 0;
            int32_t bestIdx = startSearch;
            float bestDist2 = 1e30f;
            for (int32_t i = startSearch; i < wpCount; ++i) {
                const float dx = wpPts.m_list[i].x - payload.pos->x;
                const float dz = wpPts.m_list[i].z - payload.pos->y;
                const float d2 = dx * dx + dz * dz;
                if (d2 < bestDist2) {
                    bestDist2 = d2;
                    bestIdx = i;
                }
            }
            resolvedWpIndex = bestIdx;
            resolvedOrigin = wpPts.m_list[bestIdx];
        } else {
            resolvedWpIndex = 0;
            resolvedOrigin = humanOrigin;
        }
    } else {
        if (wpCount > 0) {
            resolvedWpIndex = wpCount - 1;
            resolvedOrigin = wpPts.m_list[resolvedWpIndex];
        } else {
            resolvedWpIndex = 0;
            resolvedOrigin = humanOrigin;
        }
    }

    // 3. Validate & resolve gocode
    int32_t resolvedGoCode = static_cast<int32_t>(sym::GoCode_None.Get());
    if (payload.gocodeName.has_value()) {
        if (!TryParseGoCodeName(*payload.gocodeName, resolvedGoCode)) {
            return {400, MakeErrorJson("invalid_gocode", "unsupported gocode '" + *payload.gocodeName + "'")};
        }
    } else if (payload.gocodeValue.has_value()) {
        const int32_t gc = *payload.gocodeValue;
        if (gc < 0 || gc > static_cast<int32_t>(sym::GoCode_WaitInPlace.Get())) {
            return {400, MakeErrorJson("invalid_gocode", "numeric gocode out of valid range")};
        }
        resolvedGoCode = gc;
    }
    if (actionType == sym::Action_WaitForGoCode.Get() && resolvedGoCode == sym::GoCode_None.Get()) {
        return {400, MakeErrorJson("missing_gocode", "WAIT_FOR_GOCODE requires gocode A..D (or 1..6)")};
    }

    // 4. Validate target_id (fair entity lookup + server 2.49m proximity guard)
    uint32_t resolvedTargetId = payload.targetId.value_or(0u);
    if (ActionTypeStripsTarget(actionType)) {
        resolvedTargetId = 0;
    } else if (ActionTypeRequiresTarget(actionType) && resolvedTargetId == 0) {
        return {400, MakeErrorJson("missing_target_id",
                                   std::string(ActionTypeName(actionType)) + " requires a valid target_id")};
    }

    if (resolvedTargetId != 0) {
        bool blockedByFow = false;
        void* targetEnt = FindTargetEntityFair(client, resolvedTargetId, blockedByFow);
        if (!targetEnt) {
            return {400, MakeErrorJson(blockedByFow ? "target_not_visible" : "invalid_target_id",
                                       "target_id=" + std::to_string(resolvedTargetId) + " is not valid/visible")};
        }
        const bool isLookAt = (actionType == sym::Action_LookAtDir.Get() ||
                               actionType == sym::Action_LookAtDirLocked.Get() ||
                               actionType == sym::Action_LookAtPoint.Get());
        const bool isGrenade = (actionType == sym::Action_ThrowGrenade.Get());
        if (!isLookAt && !isGrenade && !IsEntityInWallList(targetEnt)) {
            const Vec3 tOrigin = sym::EntityCommon_m_origin(targetEnt);
            const float dist = std::hypot(resolvedOrigin.x - tOrigin.x, resolvedOrigin.z - tOrigin.z);
            if (dist > kServerTargetMaxDist) {
                JsonWriter ew;
                ew.BeginObject();
                ew.Key("ok");
                ew.Bool(false);
                ew.Comma();
                ew.Key("error");
                ew.String("target_too_far");
                ew.Comma();
                ew.Key("distance_meters");
                ew.Float(dist);
                ew.Comma();
                ew.Key("max_distance_meters");
                ew.Float(kServerTargetMaxDist);
                ew.Comma();
                ew.Key("wp_index");
                ew.Int(resolvedWpIndex);
                ew.EndObject();
                return {400, ew.Take()};
            }
        }
    }

    // 5. Validate / auto-select inventory_slot against trooper's actual inventory
    const int32_t invSlots = (std::min)(static_cast<int32_t>(sym::Inventory_NumValues.Get()), 27);
    const uint32_t eqpStride = sym::EquipmentClient_size.Get();
    const char* invBase = static_cast<const char*>(human) + sym::HumanClient_m_inventory.Offset();

    bool reqConsumableQty = false;
    bool slotMandatory = false;
    const int32_t reqEqpType = RequiredEquipmentTypeForAction(actionType, reqConsumableQty, slotMandatory);

    int32_t resolvedSlot = 0;
    const bool explicitSlot = payload.inventorySlotName.has_value() || payload.inventorySlotValue.has_value();
    if (payload.inventorySlotName.has_value()) {
        if (!TryParseInventorySlotName(*payload.inventorySlotName, resolvedSlot)) {
            return {400, MakeErrorJson("invalid_inventory_slot",
                                       "unknown inventory_slot '" + *payload.inventorySlotName + "'")};
        }
    } else if (payload.inventorySlotValue.has_value()) {
        resolvedSlot = *payload.inventorySlotValue;
    }

    if (explicitSlot) {
        if (resolvedSlot < 0 || resolvedSlot >= invSlots) {
            return {400, MakeErrorJson("invalid_inventory_slot", "inventory_slot out of range")};
        }
        if (resolvedSlot > 0) {
            const char* slotPtr = invBase + static_cast<size_t>(resolvedSlot) * eqpStride;
            void* eqTpl = sym::EquipmentClient_pItem(slotPtr);
            if (!eqTpl) {
                return {400, MakeErrorJson("invalid_inventory_slot", "selected inventory slot is empty")};
            }
            const int32_t eqType = sym::EquipmentTemplate_type(eqTpl);
            const int32_t qty = sym::EquipmentClient_quantity(slotPtr);
            if (reqEqpType >= 0 && eqType != reqEqpType) {
                return {400, MakeErrorJson("incompatible_equipment",
                                           "slot has " + std::string(EquipmentTypeName(eqType)) + ", expected " +
                                               EquipmentTypeName(reqEqpType))};
            }
            if (reqConsumableQty && qty <= 0) {
                return {400, MakeErrorJson("equipment_depleted", "selected equipment slot has quantity=0")};
            }
        } else if (slotMandatory) {
            return {400, MakeErrorJson("missing_inventory_slot", "action requires a non-empty equipment slot")};
        }
    } else if (reqEqpType >= 0) {
        // Auto-select first matching slot in trooper's inventory (prefer support/utility slots >= 12 for breacher)
        const int32_t startSlot = (actionType == sym::Action_BreacherShotgun.Get()) ? 12 : 1;
        for (int32_t s = startSlot; s < invSlots; ++s) {
            const char* slotPtr = invBase + static_cast<size_t>(s) * eqpStride;
            void* eqTpl = sym::EquipmentClient_pItem(slotPtr);
            if (!eqTpl) continue;
            if (sym::EquipmentTemplate_type(eqTpl) != reqEqpType) continue;
            const int32_t qty = sym::EquipmentClient_quantity(slotPtr);
            if (reqConsumableQty && qty <= 0) continue;
            resolvedSlot = s;
            break;
        }
        if (slotMandatory && resolvedSlot == 0) {
            return {400, MakeErrorJson("missing_required_equipment",
                                       "trooper has no available " + std::string(EquipmentTypeName(reqEqpType)))};
        }
    }

    // 6. Assemble sActionWP (84 bytes, exact engine defaults verified via dumpbin)
    DkActionWP wp{};
    wp.type = actionType;
    wp.targetId = resolvedTargetId;
    wp.direction = Vec3{1.0f, 0.0f, 0.0f};
    wp.v1 = Vec3{0.0f, 0.0f, 0.0f};
    wp.v2 = Vec3{0.0f, 0.0f, 0.0f};
    wp.inventoryItem = resolvedSlot;
    wp.ownerId = trooperId;
    wp.flags = payload.flags.value_or(0u);
    wp.gocode = resolvedGoCode;
    wp.origin = resolvedOrigin;
    wp.wpIndex = resolvedWpIndex;
    wp.state = 0;
    wp.waitForClearTime = 500;

    if (actionType == sym::Action_LookAtDir.Get() || actionType == sym::Action_LookAtDirLocked.Get()) {
        if (!payload.direction.has_value()) {
            return {400, MakeErrorJson("missing_direction", "LOOK_AT_DIR requires 'direction': [dx, dz]")};
        }
        const float len = std::hypot(payload.direction->x, payload.direction->z);
        if (len < 1e-5f) {
            return {400, MakeErrorJson("invalid_direction", "direction vector must be non-zero")};
        }
        wp.direction = Vec3{payload.direction->x / len, 0.0f, payload.direction->z / len};
    } else if (actionType == sym::Action_LookAtPoint.Get()) {
        // Verified at ActionWP_Client::OnSetLookAt (0x1400A27EC): LOOK_AT_POINT stores world point directly in direction.
        const std::optional<Vec3>& pt = payload.direction.has_value() ? payload.direction : payload.v1;
        if (!pt.has_value()) {
            return {400, MakeErrorJson("missing_direction", "LOOK_AT_POINT requires 'direction' (or 'look_at_pos') [x, z]")};
        }
        wp.direction = Vec3{pt->x, 0.0f, pt->z};
    } else if (actionType == sym::Action_ThrowGrenade.Get()) {
        // Verified at ProcessCmdGrenadeThrow (0x1402EF933): v1=world target pos, direction=world aim pos, v2.x=range/power.
        if (!payload.v1.has_value() && !payload.direction.has_value()) {
            return {400, MakeErrorJson("missing_target_pos",
                                       "THROW_GRENADE requires 'v1'/'target_pos' (or 'direction') world coordinates")};
        }
        wp.v1 = payload.v1.value_or(*payload.direction);
        wp.direction = payload.direction.value_or(wp.v1);
        wp.v2.x = payload.v2x.value_or(std::hypot(wp.v1.x - resolvedOrigin.x, wp.v1.z - resolvedOrigin.z));
    } else {
        if (payload.direction.has_value()) {
            wp.direction = *payload.direction;
        }
        if (payload.v1.has_value()) {
            wp.v1 = *payload.v1;
        }
        if (payload.v2x.has_value()) {
            wp.v2.x = *payload.v2x;
        }
    }

    // 7. Transmit EV_HUMAN_REQUEST_WAYPOINT_CREATE (0x22) + mandatory 1-bit isTempBranch=0 + sActionWP::Net_SerializeStateWrite
    void* bp = sym::EntityCommon_Net_AddReliableEvent(
        human, static_cast<int32_t>(sym::EntityEvent_HumanRequestWaypointCreate.Get()),
        static_cast<int32_t>(sym::NetworkMask_All.Get()));
    if (!bp) {
        return {500, MakeErrorJson("net_event_failed", "Net_AddReliableEvent returned null")};
    }
    sym::BitPacker_WriteBits(bp, 0 /*isTempBranch=false*/, 1);
    sym::ActionWP_Net_SerializeStateWrite(&wp, bp);

    if (api_) {
        api_->Log("action requested for trooper %u: type=%s(%d) wp=%d target=%u slot=%d gocode=%s", trooperId,
                  ActionTypeName(wp.type), wp.type, wp.wpIndex, wp.targetId, wp.inventoryItem, GoCodeName(wp.gocode));
    }

    JsonWriter w;
    w.BeginObject();
    w.Key("ok");
    w.Bool(true);
    w.Comma();
    w.Key("trooper_id");
    w.UInt(trooperId);
    w.Comma();
    w.Key("sent_action");
    w.BeginObject();
    w.Key("type");
    w.Int(wp.type);
    w.Comma();
    w.Key("type_name");
    w.String(ActionTypeName(wp.type));
    w.Comma();
    w.Key("wp_index");
    w.Int(wp.wpIndex);
    w.Comma();
    w.Key("origin");
    w.Vec3(wp.origin.x, wp.origin.y, wp.origin.z);
    w.Comma();
    w.Key("direction");
    w.Vec3(wp.direction.x, wp.direction.y, wp.direction.z);
    w.Comma();
    w.Key("v1");
    w.Vec3(wp.v1.x, wp.v1.y, wp.v1.z);
    w.Comma();
    w.Key("v2_x");
    w.Float(wp.v2.x);
    w.Comma();
    w.Key("target_id");
    w.UInt(wp.targetId);
    w.Comma();
    w.Key("inventory_slot");
    w.Int(wp.inventoryItem);
    w.Comma();
    w.Key("inventory_slot_name");
    w.String(InventorySlotName(wp.inventoryItem));
    w.Comma();
    w.Key("gocode");
    w.Int(wp.gocode);
    w.Comma();
    w.Key("gocode_name");
    w.String(GoCodeName(wp.gocode));
    w.Comma();
    w.Key("flags");
    w.UInt(wp.flags);
    w.EndObject();
    w.EndObject();
    return {200, w.Take()};
}

HttpResponse BridgeCore::HandleExecuteGoCode(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                             int32_t gameTimeMs, bool isDeploying, bool isReplaying,
                                             bool isTutorialUnpauseBlocked, int32_t gocodeValue)
{
    if (!inMission) {
        return {409, BuildNotInMissionJson(clientState, gameState)};
    }
    if (isReplaying) {
        return {409, MakeErrorJson("replay_mode_active", "cannot execute Go-Code during replay")};
    }
    if (isDeploying) {
        return {409, MakeErrorJson("deploy_mode_active", "cannot execute Go-Code during deployment")};
    }

    // Count matching synced ActionWP_Client entries (ExecuteGoCode no-ops if none exist yet).
    std::vector<uint32_t> matchingIds;
    ForEachSyncedActionWP([&](void* awp) {
        const DkActionWP& act = sym::ActionWPClient_m_action(awp);
        if (act.gocode == gocodeValue) {
            matchingIds.push_back(sym::EntityCommon_m_id(awp));
        }
    });

    sym::GameClient_ExecuteGoCode(client, gocodeValue);
    const bool willTrigger = !matchingIds.empty();
    if (willTrigger && !isTutorialUnpauseBlocked) {
        runSegmentStartGameTimeMs_ = gameTimeMs;
    }

    if (api_) {
        api_->Log("execute Go-Code %s(%d): matching_waypoints=%zu tutorial_blocked=%d", GoCodeName(gocodeValue),
                  gocodeValue, matchingIds.size(), isTutorialUnpauseBlocked ? 1 : 0);
    }

    JsonWriter w;
    w.BeginObject();
    w.Key("ok");
    w.Bool(true);
    w.Comma();
    w.Key("gocode");
    w.String(GoCodeName(gocodeValue));
    w.Comma();
    w.Key("gocode_value");
    w.Int(gocodeValue);
    w.Comma();
    w.Key("matching_waypoints");
    w.UInt(matchingIds.size());
    w.Comma();
    w.Key("matching_waypoint_ids");
    w.BeginArray();
    for (size_t i = 0; i < matchingIds.size(); ++i) {
        if (i > 0) w.Comma();
        w.UInt(matchingIds[i]);
    }
    w.EndArray();
    w.Comma();
    w.Key("triggered");
    w.Bool(willTrigger);
    w.Comma();
    w.Key("unpause_blocked_by_tutorial");
    w.Bool(isTutorialUnpauseBlocked);
    w.EndObject();
    return {200, w.Take()};
}

} // namespace bridge
