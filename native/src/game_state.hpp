#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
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
};

struct AutoPauseRecord {
    bool triggered = false;
    std::string reason;
    std::vector<uint32_t> triggerEntityIds;
    int32_t gameTimeMs = 0;
    uint64_t tick = 0;
};

class BridgeCore {
  public:
    static BridgeCore& Instance();

    void Init(const DK2ML_API* api, uint32_t actualTimestamp);
    // Must run in GameClient::UpdateGame Post (AFTER m_clientTime advances & snapshots apply,
    // BEFORE GameClient::Net_SendServerUpdate transmits outgoing commands in the same frame).
    void OnGameClientUpdateGamePost(void* client);
    void OnMapReset(const char* reason);
    void Shutdown();

    // Thread-safe synchronous dispatch from HTTP worker thread to GameClient::Update main thread.
    // Times out after timeoutMs (default 1000ms) and returns HTTP 503.
    HttpResponse DispatchHealth(int timeoutMs = 1000);
    HttpResponse DispatchState(bool includeFov, int timeoutMs = 1000);
    HttpResponse DispatchGeometry(int timeoutMs = 1000);
    HttpResponse DispatchControlPause(const PauseControlPayload& payload, int timeoutMs = 1000);

  private:
    struct PendingJob {
        JobOp op = JobOp::Health;
        bool includeFov = false;
        PauseControlPayload pausePayload{};

        std::mutex mtx;
        std::condition_variable cv;
        bool completed = false;
        bool cancelled = false;
        HttpResponse response{};
    };

    BridgeCore() = default;

    HttpResponse EnqueueAndWait(const std::shared_ptr<PendingJob>& job, int timeoutMs);
    void EvaluateAutoPauseOnMainThread(void* client, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                       bool isReplaying, uint64_t tick);
    void ProcessJobOnMainThread(PendingJob& job, void* client, bool inMission, int32_t clientState, int32_t gameState,
                                uint32_t gameFlags, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                bool isReplaying, bool isTutorialUnpauseBlocked, uint64_t tick);

    std::string BuildHealthJson(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                uint32_t gameFlags, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                                bool isReplaying, bool isTutorialUnpauseBlocked, uint64_t tick);
    std::string BuildStateJson(void* client, uint32_t gameFlags, int32_t gameTimeMs, bool isPaused, bool isDeploying,
                               bool isReplaying, bool isTutorialUnpauseBlocked, bool includeFov);
    std::string BuildGeometryJson(void* client);
    HttpResponse HandlePauseControl(void* client, bool inMission, int32_t clientState, int32_t gameState,
                                    uint32_t gameFlags, bool isPaused, bool isDeploying, bool isReplaying,
                                    bool isTutorialUnpauseBlocked, const PauseControlPayload& payload);

    const DK2ML_API* api_ = nullptr;
    uint32_t actualTimestamp_ = 0;

    std::atomic<bool> stopping_{false};
    std::atomic<uint64_t> updateTicks_{0};

    // Main-thread-only mission tracking state (accessed inside GameClient::Update / events)
    bool autoPauseOnNewEnemy_ = true;
    std::unordered_set<uint32_t> seenEnemyIds_;
    AutoPauseRecord lastAutoPause_{};
    bool wasInMission_ = false;

    std::mutex queueMutex_;
    std::deque<std::shared_ptr<PendingJob>> queue_;
};

} // namespace bridge
