#include "http_server.hpp"

#include <winsock2.h>
#include <ws2tcpip.h>

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <cstring>

namespace bridge {

namespace {

constexpr size_t kMaxHeaderBytes = 64 * 1024;
constexpr size_t kMaxBodyBytes = 1024 * 1024;

const char* StatusReason(int code)
{
    switch (code) {
    case 200: return "OK";
    case 400: return "Bad Request";
    case 404: return "Not Found";
    case 405: return "Method Not Allowed";
    case 409: return "Conflict";
    case 413: return "Payload Too Large";
    case 500: return "Internal Server Error";
    case 503: return "Service Unavailable";
    default: return "Error";
    }
}

bool SendAll(SOCKET s, const char* data, size_t len)
{
    size_t sent = 0;
    while (sent < len) {
        const int chunk = static_cast<int>((std::min)(len - sent, static_cast<size_t>(65536)));
        const int n = ::send(s, data + sent, chunk, 0);
        if (n <= 0) {
            return false;
        }
        sent += static_cast<size_t>(n);
    }
    return true;
}

void SendJsonResponse(SOCKET s, int status, const std::string& body)
{
    std::string header = "HTTP/1.1 " + std::to_string(status) + " " + StatusReason(status) + "\r\n" +
                         "Content-Type: application/json; charset=utf-8\r\n" +
                         "Content-Length: " + std::to_string(body.size()) + "\r\n" +
                         "Cache-Control: no-store\r\n" +
                         "Connection: close\r\n\r\n";
    if (SendAll(s, header.data(), header.size()) && !body.empty()) {
        SendAll(s, body.data(), body.size());
    }
}

std::string ToLowerAscii(std::string_view sv)
{
    std::string out(sv.size(), '\0');
    for (size_t i = 0; i < sv.size(); ++i) {
        out[i] = static_cast<char>(std::tolower(static_cast<unsigned char>(sv[i])));
    }
    return out;
}

std::string_view TrimAscii(std::string_view sv)
{
    while (!sv.empty() && std::isspace(static_cast<unsigned char>(sv.front()))) sv.remove_prefix(1);
    while (!sv.empty() && std::isspace(static_cast<unsigned char>(sv.back()))) sv.remove_suffix(1);
    return sv;
}

// Returns HTTP error status (400/413) or 0 on success.
int RecvFullHttpRequest(SOCKET s, HttpRequest& outReq)
{
    std::string raw;
    raw.reserve(4096);
    char buf[4096];

    size_t headerEnd = std::string::npos;
    while (headerEnd == std::string::npos) {
        const int n = ::recv(s, buf, sizeof(buf), 0);
        if (n <= 0) {
            return 400;
        }
        raw.append(buf, static_cast<size_t>(n));
        headerEnd = raw.find("\r\n\r\n");
        if (headerEnd == std::string::npos && raw.size() > kMaxHeaderBytes) {
            return 413;
        }
    }

    const std::string_view headerBlock(raw.data(), headerEnd);
    const size_t firstLineEnd = headerBlock.find("\r\n");
    const std::string_view reqLine =
        (firstLineEnd == std::string_view::npos) ? headerBlock : headerBlock.substr(0, firstLineEnd);

    const size_t sp1 = reqLine.find(' ');
    if (sp1 == std::string_view::npos) return 400;
    const size_t sp2 = reqLine.find(' ', sp1 + 1);
    if (sp2 == std::string_view::npos) return 400;

    outReq.method = std::string(reqLine.substr(0, sp1));
    const std::string_view target = reqLine.substr(sp1 + 1, sp2 - sp1 - 1);
    const size_t qpos = target.find('?');
    if (qpos == std::string_view::npos) {
        outReq.path = std::string(target);
        outReq.query.clear();
    } else {
        outReq.path = std::string(target.substr(0, qpos));
        outReq.query = std::string(target.substr(qpos + 1));
    }

    // Parse headers for Content-Length
    size_t contentLength = 0;
    bool hasContentLength = false;
    if (firstLineEnd != std::string_view::npos) {
        size_t pos = firstLineEnd + 2;
        while (pos < headerBlock.size()) {
            size_t next = headerBlock.find("\r\n", pos);
            std::string_view line =
                (next == std::string_view::npos) ? headerBlock.substr(pos) : headerBlock.substr(pos, next - pos);
            const size_t colon = line.find(':');
            if (colon != std::string_view::npos) {
                std::string name = ToLowerAscii(TrimAscii(line.substr(0, colon)));
                if (name == "content-length") {
                    std::string val(TrimAscii(line.substr(colon + 1)));
                    if (val.empty()) return 400;
                    for (char c : val) {
                        if (!std::isdigit(static_cast<unsigned char>(c))) return 400;
                    }
                    const unsigned long long parsed = std::strtoull(val.c_str(), nullptr, 10);
                    if (parsed > kMaxBodyBytes) return 413;
                    contentLength = static_cast<size_t>(parsed);
                    hasContentLength = true;
                }
            }
            if (next == std::string_view::npos) break;
            pos = next + 2;
        }
    }

    const size_t bodyStart = headerEnd + 4;
    if (bodyStart < raw.size()) {
        outReq.body.assign(raw.data() + bodyStart, raw.size() - bodyStart);
    }

    if (hasContentLength && contentLength > 0) {
        if (outReq.body.size() < contentLength) {
            outReq.body.reserve(contentLength);
            while (outReq.body.size() < contentLength) {
                const size_t remaining = contentLength - outReq.body.size();
                const int toRead = static_cast<int>((std::min)(remaining, sizeof(buf)));
                const int n = ::recv(s, buf, toRead, 0);
                if (n <= 0) {
                    return 400;
                }
                outReq.body.append(buf, static_cast<size_t>(n));
            }
        }
        if (outReq.body.size() > contentLength) {
            outReq.body.resize(contentLength);
        }
    }

    return 0;
}

} // namespace

LocalHttpServer::~LocalHttpServer()
{
    Stop(true);
}

bool LocalHttpServer::Start(uint16_t port, HttpHandler handler, std::string& outError)
{
    if (running_.load()) {
        return true;
    }

    WSADATA wsa{};
    const int wsaRes = WSAStartup(MAKEWORD(2, 2), &wsa);
    if (wsaRes != 0) {
        outError = "WSAStartup failed: " + std::to_string(wsaRes);
        return false;
    }
    wsaInitialized_ = true;

    SOCKET s = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) {
        outError = "socket() failed: " + std::to_string(WSAGetLastError());
        WSACleanup();
        wsaInitialized_ = false;
        return false;
    }

    BOOL reuse = TRUE;
    ::setsockopt(s, SOL_SOCKET, SO_REUSEADDR, reinterpret_cast<const char*>(&reuse), sizeof(reuse));

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    inet_pton(AF_INET, "127.0.0.1", &addr.sin_addr);

    if (::bind(s, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == SOCKET_ERROR) {
        outError = "bind(127.0.0.1:" + std::to_string(port) + ") failed: " + std::to_string(WSAGetLastError());
        ::closesocket(s);
        WSACleanup();
        wsaInitialized_ = false;
        return false;
    }

    if (::listen(s, SOMAXCONN) == SOCKET_ERROR) {
        outError = "listen() failed: " + std::to_string(WSAGetLastError());
        ::closesocket(s);
        WSACleanup();
        wsaInitialized_ = false;
        return false;
    }

    port_ = port;
    handler_ = std::move(handler);
    listenSocket_.store(static_cast<uintptr_t>(s));
    running_.store(true);
    thread_ = std::thread(&LocalHttpServer::AcceptLoop, this);
    return true;
}

void LocalHttpServer::Stop(bool joinThread)
{
    running_.store(false);
    const uintptr_t raw = listenSocket_.exchange(static_cast<uintptr_t>(INVALID_SOCKET));
    if (raw != static_cast<uintptr_t>(INVALID_SOCKET)) {
        SOCKET s = static_cast<SOCKET>(raw);
        ::shutdown(s, SD_BOTH);
        ::closesocket(s);
    }
    if (joinThread && thread_.joinable()) {
        if (thread_.get_id() != std::this_thread::get_id()) {
            thread_.join();
        } else {
            thread_.detach();
        }
    }
    if (joinThread && wsaInitialized_) {
        WSACleanup();
        wsaInitialized_ = false;
    }
}

void LocalHttpServer::AcceptLoop()
{
    while (running_.load()) {
        const uintptr_t raw = listenSocket_.load();
        if (raw == static_cast<uintptr_t>(INVALID_SOCKET)) {
            break;
        }
        SOCKET listenSock = static_cast<SOCKET>(raw);
        sockaddr_in peer{};
        int peerLen = sizeof(peer);
        SOCKET client = ::accept(listenSock, reinterpret_cast<sockaddr*>(&peer), &peerLen);
        if (client == INVALID_SOCKET) {
            if (!running_.load()) {
                break;
            }
            continue;
        }
        HandleClient(static_cast<uintptr_t>(client));
    }
}

void LocalHttpServer::HandleClient(uintptr_t clientSocket)
{
    SOCKET s = static_cast<SOCKET>(clientSocket);
    DWORD rcvTimeoutMs = 3000;
    DWORD sndTimeoutMs = 5000;
    ::setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<const char*>(&rcvTimeoutMs), sizeof(rcvTimeoutMs));
    ::setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, reinterpret_cast<const char*>(&sndTimeoutMs), sizeof(sndTimeoutMs));

    HttpRequest req;
    const int parseErr = RecvFullHttpRequest(s, req);
    if (parseErr != 0) {
        SendJsonResponse(s, parseErr, "{\"ok\":false,\"error\":\"malformed_http_request\"}");
    } else if (handler_) {
        HttpResponse resp = handler_(req);
        SendJsonResponse(s, resp.status, resp.body);
    } else {
        SendJsonResponse(s, 500, "{\"ok\":false,\"error\":\"no_handler\"}");
    }

    ::shutdown(s, SD_SEND);
    ::closesocket(s);
}

} // namespace bridge
