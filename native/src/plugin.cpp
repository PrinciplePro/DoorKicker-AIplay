#include <windows.h>

#include <atomic>
#include <cstdlib>
#include <string>

#include "dk2ml.hpp"
#include "game_bindings.hpp"
#include "game_state.hpp"
#include "http_server.hpp"
#include "json_util.hpp"

// Official dk2ml v2.1.0 (API v3) manifest; gameVersion=116 verified via symtest.exe.
DK2ML_PLUGIN_MANIFEST(DK2ML_API_VERSION, "DK2 AI Bridge", "0.1.2", "DoorKicker-AIplay", "", 116);

namespace {

constexpr uint16_t kDefaultPort = 18765;

const DK2ML_API* g_api = nullptr;
bridge::LocalHttpServer g_httpServer;
std::atomic<bool> g_shutdownDone{false};

bool HasQueryFlagTrue(const std::string& query, const char* key)
{
    const std::string needle = std::string(key) + "=";
    size_t pos = 0;
    while (pos < query.size()) {
        size_t amp = query.find('&', pos);
        const std::string part = (amp == std::string::npos) ? query.substr(pos) : query.substr(pos, amp - pos);
        if (part.rfind(needle, 0) == 0) {
            const std::string val = part.substr(needle.size());
            return val == "1" || val == "true" || val == "True";
        }
        if (amp == std::string::npos) break;
        pos = amp + 1;
    }
    return false;
}

bridge::HttpResponse RouteHttpRequest(const bridge::HttpRequest& req)
{
    auto& core = bridge::BridgeCore::Instance();

    if (req.path == "/health") {
        if (req.method != "GET") {
            return {405, "{\"ok\":false,\"error\":\"method_not_allowed\"}"};
        }
        return core.DispatchHealth(1000);
    }

    if (req.path == "/state") {
        if (req.method != "GET") {
            return {405, "{\"ok\":false,\"error\":\"method_not_allowed\"}"};
        }
        const bool includeFov = HasQueryFlagTrue(req.query, "include_fov");
        return core.DispatchState(includeFov, 1000);
    }

    if (req.path == "/geometry") {
        if (req.method != "GET") {
            return {405, "{\"ok\":false,\"error\":\"method_not_allowed\"}"};
        }
        return core.DispatchGeometry(1000);
    }

    if (req.path == "/control/pause") {
        if (req.method != "POST") {
            return {405, "{\"ok\":false,\"error\":\"method_not_allowed\"}"};
        }
        bridge::PauseControlPayload payload{};
        std::string parseErr;
        if (!bridge::ParsePauseControlJson(req.body, payload, parseErr)) {
            bridge::JsonWriter w;
            w.BeginObject();
            w.Key("ok");
            w.Bool(false);
            w.Comma();
            w.Key("error");
            w.String("invalid_json");
            w.Comma();
            w.Key("detail");
            w.String(parseErr);
            w.EndObject();
            return {400, w.Take()};
        }
        return core.DispatchControlPause(payload, 1000);
    }

    return {404, "{\"ok\":false,\"error\":\"not_found\",\"endpoints\":[\"/health\",\"/state\",\"/geometry\",\"/control/pause\"]}"};
}

void ShutdownBridge(bool joinThread, bool allowLog)
{
    if (g_shutdownDone.exchange(true)) {
        return;
    }
    bridge::BridgeCore::Instance().Shutdown();
    g_httpServer.Stop(joinThread);
    if (allowLog && g_api && joinThread) {
        g_api->Log("HTTP bridge stopped cleanly");
    }
}

void OnProcessAtExit()
{
    // Never touch g_api during CRT atexit teardown (loader/symtest may already be unloading).
    ShutdownBridge(true, false);
}

int OnGameClientUpdateGamePre(DK2ML_Regs* regs, void*)
{
    // Save `this` (GameClient*) into per-call scratch for Post callback (Rule R6)
    regs->scratch[0] = dk2ml::Arg<uint64_t>(regs, 0);
    return DK2ML_CALL_ORIGINAL;
}

void OnGameClientUpdateGamePost(DK2ML_Regs* regs, void*)
{
    // Runs inside GameClient::Update AFTER UpdateGame (m_clientTime already incremented and
    // server snapshots applied) and BEFORE Net_SendServerUpdate transmits outgoingCommands.
    // Hooking GameClient::Update Post instead causes Net_AddNetworkCommand to stamp the
    // already-transmitted m_clientTime, making GameServer::Net_ReceiveMessage drop every command.
    void* client = reinterpret_cast<void*>(regs->scratch[0]);
    bridge::BridgeCore::Instance().OnGameClientUpdateGamePost(client);
}

int OnGameClientDtorPre(DK2ML_Regs* regs, void*)
{
    void* client = dk2ml::Arg<void*>(regs, 0);
    void* globalClient = bridge::sym::g_pGameClient ? *bridge::sym::g_pGameClient : nullptr;
    if (client && client == globalClient) {
        ShutdownBridge(true, true);
    }
    return DK2ML_CALL_ORIGINAL;
}

void OnPluginsLoaded(const DK2ML_Event*, void*)
{
    // Started in PLUGINS_LOADED so symtest.exe dry run never binds a socket or spawns a thread.
    std::string err;
    if (!g_httpServer.Start(kDefaultPort, RouteHttpRequest, err)) {
        if (g_api) {
            g_api->Log("ERROR: failed to start HTTP bridge on 127.0.0.1:%u (%s)", kDefaultPort, err.c_str());
        }
    } else {
        std::atexit(OnProcessAtExit);
        if (g_api) {
            g_api->Log("HTTP bridge listening on http://127.0.0.1:%u (Phase 1A read-only + pause)", kDefaultPort);
        }
    }
}

void OnStateChanged(const DK2ML_Event* e, void*)
{
    if (!e) return;
    const int64_t running = bridge::sym::CGameState_Running.Get();
    if (e->newState == running || e->oldState == running) {
        bridge::BridgeCore::Instance().OnMapReset("state_changed");
    }
}

void OnMapLoaded(const DK2ML_Event*, void*)
{
    bridge::BridgeCore::Instance().OnMapReset("map_loaded");
}

} // namespace

BOOL WINAPI DllMain(HINSTANCE, DWORD reason, LPVOID lpReserved)
{
    if (reason == DLL_PROCESS_DETACH) {
        // Never join threads inside DllMain (Windows Loader Lock); only cancel jobs & close listen socket.
        if (lpReserved == nullptr) {
            ShutdownBridge(false, false);
        }
    }
    return TRUE;
}

DK2ML_EXPORT int DK2ML_PluginInit(const DK2ML_API* api, const DK2ML_PluginInfo* info)
{
    (void)info;
    g_api = api;

    uint32_t actualTimestamp = 0;
    bool isDryRun = false;
    if (!bridge::CheckGameExeTimestamp(api, actualTimestamp, isDryRun)) {
        return 1;
    }

    if (!dk2ml::ResolveAll(api)) {
        api->Log("ERROR: ResolveAll failed; refusing to install hooks");
        return 2;
    }

    // Runtime container layout sanity guard (Rule R7)
    if (bridge::sym::ListVec2_size.Get() != sizeof(bridge::DkList<bridge::Vec2>) ||
        bridge::sym::LinkedListHuman_size.Get() != sizeof(bridge::DkLinkedListNode) ||
        bridge::sym::EquipmentClient_size.Get() < 20) {
        api->Log("ERROR: container layout size mismatch (List=%u LinkedList=%u Eqp=%u)",
                 bridge::sym::ListVec2_size.Get(), bridge::sym::LinkedListHuman_size.Get(),
                 bridge::sym::EquipmentClient_size.Get());
        return 3;
    }

    bridge::BridgeCore::Instance().Init(api, actualTimestamp);

    const bool ok =
        dk2ml::Hook(api, bridge::sym::GameClient_UpdateGame, OnGameClientUpdateGamePre, OnGameClientUpdateGamePost) &&
        dk2ml::Hook(api, bridge::sym::GameClient_Dtor, OnGameClientDtorPre, nullptr) &&
        dk2ml::On(api, DK2ML_EVENT_PLUGINS_LOADED, OnPluginsLoaded) &&
        dk2ml::On(api, DK2ML_EVENT_STATE_CHANGED, OnStateChanged) &&
        dk2ml::On(api, DK2ML_EVENT_MAP_LOADED, OnMapLoaded);

    if (!ok) {
        api->Log("ERROR: failed to install hooks or event subscriptions");
        return 4;
    }

    api->Log("dk2_ai_bridge Phase 1A initialized (PE=0x%08X, gameVer=%u, dryRun=%d, port=%u)",
             actualTimestamp, api->GetGameVersion(), isDryRun ? 1 : 0, kDefaultPort);
    return 0;
}
