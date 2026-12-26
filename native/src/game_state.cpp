#include "game_state.hpp"

#include <algorithm>
#include <chrono>

#include "dk2ml.hpp"
#include "game_bindings.hpp"

namespace bridge {

namespace {

constexpr int kMaxLinkedListNodes = 4096;
constexpr int kMaxGridCells = 262144;
constexpr float kDeadSentinelHealth = -10000.0f;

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

void BridgeCore::OnMapReset(const char* reason)
{
    seenEnemyIds_.clear();
    lastAutoPause_ = AutoPauseRecord{};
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

void BridgeCore::EvaluateAutoPauseOnMainThread(void* client, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                               bool isReplaying, uint64_t tick)
{
    // Guard against firing during deployment phase or replay playback.
    if (isDeploying || isReplaying) {
        return;
    }

    std::vector<uint32_t> newlyVisibleEnemies;
    const int64_t badGuyType = sym::HumanType_BadGuy.Get();

    ForEachTypeListEntity(sym::HumanClient_typeList, sym::HumanClient_linkType, [&](void* human) {
        if (!IsEntityAliveAndValid(human)) {
            return;
        }
        void* tpl = sym::EntityCommon_m_pTemplate(human);
        if (!tpl) {
            return;
        }
        if (sym::HumanTemplate_type(tpl) != badGuyType) {
            return;
        }
        // HARD FAIRNESS REDLINE: never inspect or react to fog-hidden enemies.
        if (sym::EntityClient_m_bHiddenInFOW(human)) {
            return;
        }
        const uint32_t eid = sym::EntityCommon_m_id(human);
        if (seenEnemyIds_.insert(eid).second) {
            newlyVisibleEnemies.push_back(eid);
        }
    });

    // Do not repeatedly call Pause(true) when already paused.
    if (!newlyVisibleEnemies.empty() && autoPauseOnNewEnemy_ && !isPaused) {
        sym::GameClient_Pause(client, true);
        lastAutoPause_.triggered = true;
        lastAutoPause_.reason = "new_visible_enemy";
        lastAutoPause_.triggerEntityIds = newlyVisibleEnemies;
        lastAutoPause_.gameTimeMs = gameTimeMs;
        lastAutoPause_.tick = tick;

        if (api_) {
            const uint32_t clientTime = sym::GameClient_m_clientTime(client);
            api_->Log("auto-pause triggered: %zu new visible enemy(s) (first id=%u) at gameTime=%dms clientTime=%u",
                      newlyVisibleEnemies.size(), newlyVisibleEnemies[0], gameTimeMs, clientTime);
        }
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

    const bool inMission =
        (clientState == sym::CGameState_Running.Get()) && (gameState == sym::GameState_Running.Get());
    const bool isPaused = (gameFlags & static_cast<uint32_t>(sym::GameFlag_Paused.Get())) != 0;
    const bool isDeploying = (gameFlags & static_cast<uint32_t>(sym::GameFlag_Deploy.Get())) != 0;
    const bool isReplaying = api_ ? dk2ml::IsReplaying(api_) : false;
    const bool isTutorialUnpauseBlocked =
        (inMission && sym::Tutorial_IsUnpauseBlocked) ? sym::Tutorial_IsUnpauseBlocked() : false;

    if (!inMission) {
        if (wasInMission_) {
            seenEnemyIds_.clear();
            lastAutoPause_ = AutoPauseRecord{};
            wasInMission_ = false;
        }
    } else {
        wasInMission_ = true;
        EvaluateAutoPauseOnMainThread(client, gameTimeMs, isPaused, isDeploying, isReplaying, tick);
    }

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
        ProcessJobOnMainThread(*job, client, inMission, clientState, gameState, gameFlags, gameTimeMs, isPaused,
                               isDeploying, isReplaying, isTutorialUnpauseBlocked, tick);
    }
}

void BridgeCore::ProcessJobOnMainThread(PendingJob& job, void* client, bool inMission, int32_t clientState,
                                        int32_t gameState, uint32_t gameFlags, int32_t gameTimeMs, bool isPaused,
                                        bool isDeploying, bool isReplaying, bool isTutorialUnpauseBlocked,
                                        uint64_t tick)
{
    HttpResponse resp{};
    switch (job.op) {
    case JobOp::Health:
        resp.status = 200;
        resp.body = BuildHealthJson(client, inMission, clientState, gameState, gameFlags, gameTimeMs, isPaused,
                                    isDeploying, isReplaying, isTutorialUnpauseBlocked, tick);
        break;
    case JobOp::State:
        if (!inMission) {
            resp.status = 409;
            resp.body = BuildNotInMissionJson(clientState, gameState);
        } else {
            resp.status = 200;
            resp.body = BuildStateJson(client, gameFlags, gameTimeMs, isPaused, isDeploying, isReplaying,
                                       isTutorialUnpauseBlocked, job.includeFov);
        }
        break;
    case JobOp::Geometry:
        if (!inMission) {
            resp.status = 409;
            resp.body = BuildNotInMissionJson(clientState, gameState);
        } else {
            resp.status = 200;
            resp.body = BuildGeometryJson(client);
        }
        break;
    case JobOp::ControlPause:
        resp = HandlePauseControl(client, inMission, clientState, gameState, gameFlags, isPaused, isDeploying,
                                  isReplaying, isTutorialUnpauseBlocked, job.pausePayload);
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
    w.String("0.1.2-phase1a");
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
    w.Bool(autoPauseOnNewEnemy_);
    w.Comma();

    // Runtime List<T> layout diagnostic (cross-checks m_size=capacity vs m_elements=count)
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

std::string BridgeCore::BuildStateJson(void* client, uint32_t gameFlags, int32_t gameTimeMs, bool isPaused,
                                       bool isDeploying, bool isReplaying, bool isTutorialUnpauseBlocked,
                                       bool includeFov)
{
    const bool resumeLocked = (gameFlags & static_cast<uint32_t>(sym::GameFlag_ResumeLock.Get())) != 0;
    const bool firstUnpauseDone = (gameFlags & static_cast<uint32_t>(sym::GameFlag_FirstUnpause.Get())) != 0;

    JsonWriter w;
    w.Reserve(16384);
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
    w.Bool(autoPauseOnNewEnemy_);
    w.Comma();
    w.Key("last_auto_pause");
    WriteAutoPauseRecord(w, lastAutoPause_);
    w.Comma();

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

    // 3a. Friendly alive troopers
    w.Key("troopers");
    w.BeginArray();
    for (size_t i = 0; i < troopers.size(); ++i) {
        if (i > 0) w.Comma();
        void* h = troopers[i];
        void* tpl = sym::EntityCommon_m_pTemplate(h);
        const Vec3 origin = sym::EntityCommon_m_origin(h);
        const Vec3 fwd = sym::EntityCommon_m_forward(h);
        const Vec3 aim = sym::HumanClient_m_aimDirection(h);
        const Vec3 head = sym::HumanClient_m_headDirection(h);

        const char* humanIdPtr = static_cast<const char*>(h) + sym::HumanClient_m_humanId.Offset();
        std::string displayName = SafeStaticString48(sym::HumanId_name(humanIdPtr));
        if (displayName.empty()) {
            displayName = SafeCString(sym::EntityCommon_m_szName(h));
        }

        const char* wpPtr =
            static_cast<const char*>(h) + sym::HumanClient_m_path.Offset() + sym::Path_m_waypoints.Offset();
        const int32_t wpIdx = sym::Waypoints_m_iCurrentIndex(wpPtr);
        const auto& wpPts = sym::Waypoints_m_vPoints(wpPtr);
        const int32_t wpCount = SafeListCount(wpPts, 8192);
        const bool pathIdle = (wpCount == 0) || (wpIdx < 0) || (wpIdx >= wpCount);

        const int32_t curCmd = sym::HumanClient_m_currentCommand(h);
        const int32_t eqSlot = sym::HumanClient_m_equippedInventorySlot(h);

        w.BeginObject();
        w.Key("id");
        w.UInt(sym::EntityCommon_m_id(h));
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
                                            uint32_t gameFlags, bool isPaused, bool isDeploying, bool isReplaying,
                                            bool isTutorialUnpauseBlocked, const PauseControlPayload& payload)
{
    const bool resumeLocked = (gameFlags & static_cast<uint32_t>(sym::GameFlag_ResumeLock.Get())) != 0;

    if (payload.autoPauseOnNewEnemy.has_value()) {
        autoPauseOnNewEnemy_ = *payload.autoPauseOnNewEnemy;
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
                pauseAction = "called_pause";
            } else {
                pauseAction = "noop_already_paused";
            }
        } else {
            if (!isPaused) {
                pauseAction = "noop_already_running";
            } else if (isTutorialUnpauseBlocked) {
                // GameClient::Resume(true) checks Tutorial_IsUnpauseBlocked() and intentionally ignores unpause
                // during interactive tutorial step locks (e.g., tut_basics t=0ms before drawing the first path).
                pauseAction = "blocked_by_tutorial";
            } else {
                sym::GameClient_Resume(client, true);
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
    w.Bool(autoPauseOnNewEnemy_);
    w.Comma();
    w.Key("seen_enemy_count");
    w.UInt(seenEnemyIds_.size());
    w.Comma();
    w.Key("last_auto_pause");
    WriteAutoPauseRecord(w, lastAutoPause_);
    w.EndObject();
    return {200, w.Take()};
}

} // namespace bridge
