#pragma once

#include <cmath>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <optional>
#include <string>
#include <string_view>

namespace bridge {

class JsonWriter {
  public:
    JsonWriter() { buf_.reserve(4096); }

    void Reserve(size_t n) { buf_.reserve(n); }

    std::string Take() { return std::move(buf_); }

    void BeginObject() { buf_.push_back('{'); }
    void EndObject() { buf_.push_back('}'); }
    void BeginArray() { buf_.push_back('['); }
    void EndArray() { buf_.push_back(']'); }
    void Comma() { buf_.push_back(','); }

    void Key(std::string_view k)
    {
        String(k);
        buf_.push_back(':');
    }

    void Null() { buf_.append("null"); }
    void Bool(bool v) { buf_.append(v ? "true" : "false"); }

    void Int(int64_t v)
    {
        char tmp[32];
        int n = std::snprintf(tmp, sizeof(tmp), "%lld", static_cast<long long>(v));
        if (n > 0) {
            buf_.append(tmp, static_cast<size_t>(n));
        }
    }

    void UInt(uint64_t v)
    {
        char tmp[32];
        int n = std::snprintf(tmp, sizeof(tmp), "%llu", static_cast<unsigned long long>(v));
        if (n > 0) {
            buf_.append(tmp, static_cast<size_t>(n));
        }
    }

    void Float(float v)
    {
        if (!std::isfinite(v)) {
            Null();
            return;
        }
        char tmp[48];
        int n = std::snprintf(tmp, sizeof(tmp), "%.4f", static_cast<double>(v));
        if (n > 0) {
            buf_.append(tmp, static_cast<size_t>(n));
        }
    }

    void HexU32(uint32_t v)
    {
        char tmp[16];
        int n = std::snprintf(tmp, sizeof(tmp), "0x%08X", v);
        if (n > 0) {
            String(std::string_view(tmp, static_cast<size_t>(n)));
        }
    }

    void String(std::string_view s)
    {
        buf_.push_back('"');
        for (unsigned char c : s) {
            switch (c) {
            case '"': buf_.append("\\\""); break;
            case '\\': buf_.append("\\\\"); break;
            case '\b': buf_.append("\\b"); break;
            case '\f': buf_.append("\\f"); break;
            case '\n': buf_.append("\\n"); break;
            case '\r': buf_.append("\\r"); break;
            case '\t': buf_.append("\\t"); break;
            default:
                if (c < 0x20) {
                    char esc[8];
                    std::snprintf(esc, sizeof(esc), "\\u%04x", static_cast<unsigned int>(c));
                    buf_.append(esc);
                } else {
                    buf_.push_back(static_cast<char>(c));
                }
                break;
            }
        }
        buf_.push_back('"');
    }

    void Vec2(float x, float y)
    {
        BeginArray();
        Float(x);
        Comma();
        Float(y);
        EndArray();
    }

    void Vec3(float x, float y, float z)
    {
        BeginArray();
        Float(x);
        Comma();
        Float(y);
        Comma();
        Float(z);
        EndArray();
    }

  private:
    std::string buf_;
};

// Minimal strict JSON parser for flat boolean control objects such as:
// {"paused": true, "auto_pause_on_new_enemy": true, "reset_seen_enemies": false}
struct PauseControlPayload {
    std::optional<bool> paused;
    std::optional<bool> autoPauseOnNewEnemy;
    std::optional<bool> resetSeenEnemies;
};

inline bool ParsePauseControlJson(std::string_view body, PauseControlPayload& out, std::string& err)
{
    size_t i = 0;
    auto skipWs = [&]() {
        while (i < body.size() && std::isspace(static_cast<unsigned char>(body[i]))) {
            ++i;
        }
    };
    auto parseString = [&](std::string& s) -> bool {
        skipWs();
        if (i >= body.size() || body[i] != '"') {
            return false;
        }
        ++i;
        s.clear();
        while (i < body.size()) {
            char c = body[i++];
            if (c == '"') {
                return true;
            }
            if (c == '\\') {
                if (i >= body.size()) {
                    return false;
                }
                char esc = body[i++];
                switch (esc) {
                case '"': s.push_back('"'); break;
                case '\\': s.push_back('\\'); break;
                case '/': s.push_back('/'); break;
                case 'n': s.push_back('\n'); break;
                case 'r': s.push_back('\r'); break;
                case 't': s.push_back('\t'); break;
                default: s.push_back(esc); break;
                }
            } else {
                s.push_back(c);
            }
        }
        return false;
    };
    auto parseBool = [&](bool& val) -> bool {
        skipWs();
        if (body.substr(i, 4) == "true") {
            val = true;
            i += 4;
            return true;
        }
        if (body.substr(i, 5) == "false") {
            val = false;
            i += 5;
            return true;
        }
        return false;
    };

    skipWs();
    if (i >= body.size() || body[i] != '{') {
        err = "expected JSON object";
        return false;
    }
    ++i;
    skipWs();
    if (i < body.size() && body[i] == '}') {
        ++i;
        skipWs();
        if (i != body.size()) {
            err = "trailing characters after JSON object";
            return false;
        }
        return true;
    }

    while (i < body.size()) {
        std::string key;
        if (!parseString(key)) {
            err = "expected string key";
            return false;
        }
        skipWs();
        if (i >= body.size() || body[i] != ':') {
            err = "expected ':' after key";
            return false;
        }
        ++i;
        bool val = false;
        if (!parseBool(val)) {
            err = "expected boolean value for key '" + key + "'";
            return false;
        }
        if (key == "paused") {
            out.paused = val;
        } else if (key == "auto_pause_on_new_enemy") {
            out.autoPauseOnNewEnemy = val;
        } else if (key == "reset_seen_enemies") {
            out.resetSeenEnemies = val;
        } else {
            err = "unknown field '" + key + "'";
            return false;
        }

        skipWs();
        if (i >= body.size()) {
            err = "unexpected end of JSON object";
            return false;
        }
        if (body[i] == ',') {
            ++i;
            continue;
        }
        if (body[i] == '}') {
            ++i;
            break;
        }
        err = "expected ',' or '}'";
        return false;
    }

    skipWs();
    if (i != body.size()) {
        err = "trailing characters after JSON object";
        return false;
    }
    return true;
}

} // namespace bridge
