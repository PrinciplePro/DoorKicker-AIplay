#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "dk2ml.h"
#include "json_util.hpp"

namespace bridge {

struct HttpResponse {
    int status = 500;
    std::string body;
};

enum class JobOp {
    Health,
    State,
    Geometry,
    ControlPause,
    ControlRoe,
    TrooperPath,
    TrooperAction,
    ExecuteGoCode,
};

struct AutoPauseEventsConfig {
    bool newEnemy = true;
    bool trooperInjured = false;
    bool trooperPathDone = false;
    bool missionEnded = false;
};

struct AutoPauseRecord {
    bool triggered = false;
    std::string reason;
    std::vector<uint32_t> triggerEntityIds;
    int32_t gameTimeMs = 0;
    uint64_t tick = 0;
};

struct TrooperTracker {
    float lastHealth = -1.0f;
    bool wasMovingOnPath = false;
};

struct SmokeTracker {
    bool active = false;
    int32_t firstActiveGameTimeMs = -1;
};

struct ActiveSmokeSnap {
    uint32_t id = 0;
    uint32_t ownerId = 0;
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
    float radiusMeters = 0.0f;
    int32_t durationMs = 0;
    int32_t estElapsedMs = 0;
    int32_t estRemainingMs = 0;
    bool active = false;
};

class BridgeCore {
  public:
    static BridgeCore& Instance();

    void Init(const DK2ML_API* api, uint32_t actualTimestamp);
    // Runs unconditionally every frame (Main Menu, Loading, Mission) inside GameClient::Update
    // AFTER UpdateGame (m_clientTime already incremented & server snapshots applied) and BEFORE
    // Net_SendServerUpdate transmits outgoing commands in the same frame.
    void OnGameClientUpdateGamePost(void* client);
    void OnMapReset(const char* reason);
    void Shutdown();

    // Thread-safe synchronous dispatch from HTTP worker thread to main thread.
    // Times out after timeoutMs (default 1000ms) and returns HTTP 503.
    HttpResponse DispatchHealth(int timeoutMs = 1000);
    HttpResponse DispatchState(bool includeFov, int timeoutMs = 1000);
    HttpResponse DispatchGeometry(int timeoutMs = 1000);
    HttpResponse DispatchControlPause(const PauseControlPayload& payload, int timeoutMs = 1000);
    HttpResponse DispatchControlRoe(const RoeControlPayload& payload, int timeoutMs = 1000);
    HttpResponse DispatchTrooperPath(uint32_t trooperId, const PathWritePayload& payload, int timeoutMs = 1000);
    HttpResponse DispatchTrooperAction(uint32_t trooperId, const ActionWritePayload& payload, int timeoutMs = 1000);
    HttpResponse DispatchExecuteGoCode(int32_t gocodeValue, int timeoutMs = 1000);

  private:
    struct PendingJob {
        JobOp op = JobOp::Health;
        bool includeFov = false;
        uint32_t trooperId = 0;
        int32_t gocodeValue = 0;
        PauseControlPayload pausePayload{};
        RoeControlPayload roePayload{};
        PathWritePayload pathPayload{};
        ActionWritePayload actionPayload{};

        std::mutex mtx;
        std::condition_variable cv;
        bool completed = false;
        bool cancelled = false;
        HttpResponse response{};
    };

    BridgeCore() = default;

    HttpResponse EnqueueAndWait(const std::shared_ptr<PendingJob>& job, int timeoutMs);
    void ResetMissionTrackers();
    void UpdateSmokeTrackersOnMainThread(int32_t gameTimeMs, std::vector<ActiveSmokeSnap>* outSmokes = nullptr);
    void EvaluateAutoPauseOnMainThread(void* client, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                       bool isReplaying, uint64_t tick);
    void ProcessJobOnMainThread(PendingJob& job, void* client, bool inMission, bool hasLiveMap, int32_t clientState,
                                int32_t gameState, uint32_t gameFlags, int32_t gameTimeMs, bool isPaused,
                                bool isDeploying, bool isReplaying, bool isTutorialUnpauseBlocked, uint64_t tick);

    std::string BuildHealthJson(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                uint32_t gameFlags, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                bool isReplaying, bool isTutorialUnpauseBlocked, uint64_t tick);
    std::string BuildStateJson(void* client, int32_t gameState, uint32_t gameFlags, int32_t gameTimeMs, bool isPaused,
                               bool isDeploying, bool isReplaying, bool isTutorialUnpauseBlocked, bool includeFov);
    std::string BuildGeometryJson(void* client);
    HttpResponse HandlePauseControl(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                    uint32_t gameFlags, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                    bool isReplaying, bool isTutorialUnpauseBlocked,
                                    const PauseControlPayload& payload);
    HttpResponse HandleRoeControl(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                  int32_t gameTimeMs, bool isReplaying, const RoeControlPayload& payload);
    HttpResponse HandleTrooperPath(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                   bool isReplaying, uint32_t trooperId, const PathWritePayload& payload);
    HttpResponse HandleTrooperAction(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                     bool isReplaying, uint32_t trooperId, const ActionWritePayload& payload);
    HttpResponse HandleExecuteGoCode(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                     int32_t gameTimeMs, bool isDeploying, bool isReplaying,
                                     bool isTutorialUnpauseBlocked, int32_t gocodeValue);

    const DK2ML_API* api_ = nullptr;
    uint32_t actualTimestamp_ = 0;

    std::atomic<bool> stopping_{false};
    std::atomic<uint64_t> updateTicks_{0};

    // Main-thread-only mission tracking state (accessed inside GameClient::UpdateGame Post / events)
    AutoPauseEventsConfig autoPauseEvents_{};
    int32_t maxRunMs_ = 0;
    int32_t runSegmentStartGameTimeMs_ = -1;
    bool wasPaused_ = true;
    int32_t prevGameState_ = 0;
    int32_t prevGameTimeMs_ = -1;
    bool wasInLiveMap_ = false;
    std::unordered_set<uint32_t> seenEnemyIds_;
    std::unordered_map<uint32_t, TrooperTracker> trooperTrackers_;
    std::unordered_map<uint32_t, SmokeTracker> smokeTrackers_;
    AutoPauseRecord lastAutoPause_{};

    std::mutex queueMutex_;
    std::deque<std::shared_ptr<PendingJob>> queue_;
};

} // namespace bridge
