#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <string>
#include <thread>

#include "game_state.hpp"

namespace bridge {

struct HttpRequest {
    std::string method;
    std::string path;
    std::string query;
    std::string body;
};

using HttpHandler = std::function<HttpResponse(const HttpRequest&)>;

class LocalHttpServer {
  public:
    LocalHttpServer() = default;
    ~LocalHttpServer();

    LocalHttpServer(const LocalHttpServer&) = delete;
    LocalHttpServer& operator=(const LocalHttpServer&) = delete;

    bool Start(uint16_t port, HttpHandler handler, std::string& outError);

    // Cleanly stop server. Pass joinThread=false ONLY from DllMain(DLL_PROCESS_DETACH) to avoid Loader Lock deadlock.
    void Stop(bool joinThread);

    bool IsRunning() const { return running_.load(); }
    uint16_t Port() const { return port_; }

  private:
    void AcceptLoop();
    void HandleClient(uintptr_t clientSocket);

    std::atomic<bool> running_{false};
    std::atomic<uintptr_t> listenSocket_{static_cast<uintptr_t>(~0ULL)};
    bool wsaInitialized_ = false;
    uint16_t port_ = 0;
    HttpHandler handler_;
    std::thread thread_;
};

} // namespace bridge
