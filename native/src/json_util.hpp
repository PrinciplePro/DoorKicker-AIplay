#pragma once

#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "game_bindings.hpp"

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

// Lightweight recursive-descent JSON DOM for Phase 1B request payloads.
struct JsonValue {
    enum class Kind { Null, Bool, Number, String, Array, Object };

    Kind kind = Kind::Null;
    bool boolVal = false;
    double numVal = 0.0;
    bool isInt = false;
    int64_t intVal = 0;
    std::string strVal;
    std::vector<JsonValue> arrVal;
    std::map<std::string, JsonValue> objVal;

    bool IsNull() const { return kind == Kind::Null; }
    bool IsBool() const { return kind == Kind::Bool; }
    bool IsNumber() const { return kind == Kind::Number; }
    bool IsString() const { return kind == Kind::String; }
    bool IsArray() const { return kind == Kind::Array; }
    bool IsObject() const { return kind == Kind::Object; }

    bool TryGetFloat(float& out) const
    {
        if (kind != Kind::Number || !std::isfinite(numVal)) {
            return false;
        }
        out = static_cast<float>(numVal);
        return std::isfinite(out);
    }

    bool TryGetInt64(int64_t& out) const
    {
        if (kind != Kind::Number) {
            return false;
        }
        if (isInt) {
            out = intVal;
            return true;
        }
        if (!std::isfinite(numVal)) {
            return false;
        }
        double truncVal = std::trunc(numVal);
        if (truncVal != numVal) {
            return false;
        }
        if (truncVal < static_cast<double>((std::numeric_limits<int64_t>::min)()) ||
            truncVal > static_cast<double>((std::numeric_limits<int64_t>::max)())) {
            return false;
        }
        out = static_cast<int64_t>(truncVal);
        return true;
    }
};

namespace detail {

class JsonParser {
  public:
    explicit JsonParser(std::string_view src) : src_(src) {}

    bool Parse(JsonValue& out, std::string& err)
    {
        SkipWs();
        if (!ParseValue(out, 0, err)) {
            return false;
        }
        SkipWs();
        if (pos_ != src_.size()) {
            err = "trailing characters after JSON value";
            return false;
        }
        return true;
    }

  private:
    static constexpr int kMaxDepth = 32;

    void SkipWs()
    {
        while (pos_ < src_.size() && std::isspace(static_cast<unsigned char>(src_[pos_]))) {
            ++pos_;
        }
    }

    bool ParseValue(JsonValue& out, int depth, std::string& err)
    {
        if (depth > kMaxDepth) {
            err = "JSON nesting depth exceeded";
            return false;
        }
        SkipWs();
        if (pos_ >= src_.size()) {
            err = "unexpected end of JSON";
            return false;
        }
        const char c = src_[pos_];
        if (c == '{') return ParseObject(out, depth + 1, err);
        if (c == '[') return ParseArray(out, depth + 1, err);
        if (c == '"') {
            out.kind = JsonValue::Kind::String;
            return ParseString(out.strVal, err);
        }
        if (c == 't' && src_.substr(pos_, 4) == "true") {
            pos_ += 4;
            out.kind = JsonValue::Kind::Bool;
            out.boolVal = true;
            return true;
        }
        if (c == 'f' && src_.substr(pos_, 5) == "false") {
            pos_ += 5;
            out.kind = JsonValue::Kind::Bool;
            out.boolVal = false;
            return true;
        }
        if (c == 'n' && src_.substr(pos_, 4) == "null") {
            pos_ += 4;
            out.kind = JsonValue::Kind::Null;
            return true;
        }
        if (c == '-' || std::isdigit(static_cast<unsigned char>(c))) {
            return ParseNumber(out, err);
        }
        err = "unexpected token in JSON";
        return false;
    }

    bool ParseString(std::string& out, std::string& err)
    {
        if (pos_ >= src_.size() || src_[pos_] != '"') {
            err = "expected '\"'";
            return false;
        }
        ++pos_;
        out.clear();
        while (pos_ < src_.size()) {
            const char c = src_[pos_++];
            if (c == '"') {
                return true;
            }
            if (static_cast<unsigned char>(c) < 0x20) {
                err = "unescaped control character in string";
                return false;
            }
            if (c == '\\') {
                if (pos_ >= src_.size()) {
                    err = "unterminated escape sequence";
                    return false;
                }
                const char esc = src_[pos_++];
                switch (esc) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    if (pos_ + 4 > src_.size()) {
                        err = "incomplete \\u escape";
                        return false;
                    }
                    uint32_t cp = 0;
                    for (int k = 0; k < 4; ++k) {
                        const char h = src_[pos_++];
                        cp <<= 4;
                        if (h >= '0' && h <= '9') cp |= static_cast<uint32_t>(h - '0');
                        else if (h >= 'a' && h <= 'f') cp |= static_cast<uint32_t>(10 + h - 'a');
                        else if (h >= 'A' && h <= 'F') cp |= static_cast<uint32_t>(10 + h - 'A');
                        else {
                            err = "invalid hex digit in \\u escape";
                            return false;
                        }
                    }
                    if (cp < 0x80) {
                        out.push_back(static_cast<char>(cp));
                    } else {
                        out.push_back('?');
                    }
                    break;
                }
                default:
                    err = "unknown escape sequence";
                    return false;
                }
            } else {
                out.push_back(c);
            }
        }
        err = "unterminated string literal";
        return false;
    }

    bool ParseNumber(JsonValue& out, std::string& err)
    {
        const size_t start = pos_;
        bool hasDotOrExp = false;
        if (src_[pos_] == '-') {
            ++pos_;
        }
        if (pos_ >= src_.size() || !std::isdigit(static_cast<unsigned char>(src_[pos_]))) {
            err = "invalid number";
            return false;
        }
        if (src_[pos_] == '0') {
            ++pos_;
        } else {
            while (pos_ < src_.size() && std::isdigit(static_cast<unsigned char>(src_[pos_]))) {
                ++pos_;
            }
        }
        if (pos_ < src_.size() && src_[pos_] == '.') {
            hasDotOrExp = true;
            ++pos_;
            if (pos_ >= src_.size() || !std::isdigit(static_cast<unsigned char>(src_[pos_]))) {
                err = "invalid fractional number";
                return false;
            }
            while (pos_ < src_.size() && std::isdigit(static_cast<unsigned char>(src_[pos_]))) {
                ++pos_;
            }
        }
        if (pos_ < src_.size() && (src_[pos_] == 'e' || src_[pos_] == 'E')) {
            hasDotOrExp = true;
            ++pos_;
            if (pos_ < src_.size() && (src_[pos_] == '+' || src_[pos_] == '-')) {
                ++pos_;
            }
            if (pos_ >= src_.size() || !std::isdigit(static_cast<unsigned char>(src_[pos_]))) {
                err = "invalid exponent in number";
                return false;
            }
            while (pos_ < src_.size() && std::isdigit(static_cast<unsigned char>(src_[pos_]))) {
                ++pos_;
            }
        }

        const std::string token(src_.substr(start, pos_ - start));
        char* endPtr = nullptr;
        const double d = std::strtod(token.c_str(), &endPtr);
        if (!endPtr || static_cast<size_t>(endPtr - token.c_str()) != token.size() || !std::isfinite(d)) {
            err = "number out of range";
            return false;
        }
        out.kind = JsonValue::Kind::Number;
        out.numVal = d;
        out.isInt = false;
        out.intVal = 0;
        if (!hasDotOrExp) {
            char* iEnd = nullptr;
            const long long iv = std::strtoll(token.c_str(), &iEnd, 10);
            if (iEnd && static_cast<size_t>(iEnd - token.c_str()) == token.size()) {
                out.isInt = true;
                out.intVal = static_cast<int64_t>(iv);
            }
        }
        return true;
    }

    bool ParseArray(JsonValue& out, int depth, std::string& err)
    {
        ++pos_; // skip '['
        out.kind = JsonValue::Kind::Array;
        out.arrVal.clear();
        SkipWs();
        if (pos_ < src_.size() && src_[pos_] == ']') {
            ++pos_;
            return true;
        }
        while (pos_ < src_.size()) {
            JsonValue elem;
            if (!ParseValue(elem, depth, err)) {
                return false;
            }
            out.arrVal.push_back(std::move(elem));
            SkipWs();
            if (pos_ >= src_.size()) {
                err = "unterminated array";
                return false;
            }
            if (src_[pos_] == ',') {
                ++pos_;
                continue;
            }
            if (src_[pos_] == ']') {
                ++pos_;
                return true;
            }
            err = "expected ',' or ']' in array";
            return false;
        }
        err = "unterminated array";
        return false;
    }

    bool ParseObject(JsonValue& out, int depth, std::string& err)
    {
        ++pos_; // skip '{'
        out.kind = JsonValue::Kind::Object;
        out.objVal.clear();
        SkipWs();
        if (pos_ < src_.size() && src_[pos_] == '}') {
            ++pos_;
            return true;
        }
        while (pos_ < src_.size()) {
            SkipWs();
            std::string key;
            if (!ParseString(key, err)) {
                return false;
            }
            SkipWs();
            if (pos_ >= src_.size() || src_[pos_] != ':') {
                err = "expected ':' after object key";
                return false;
            }
            ++pos_;
            JsonValue val;
            if (!ParseValue(val, depth, err)) {
                return false;
            }
            out.objVal[std::move(key)] = std::move(val);
            SkipWs();
            if (pos_ >= src_.size()) {
                err = "unterminated object";
                return false;
            }
            if (src_[pos_] == ',') {
                ++pos_;
                continue;
            }
            if (src_[pos_] == '}') {
                ++pos_;
                return true;
            }
            err = "expected ',' or '}' in object";
            return false;
        }
        err = "unterminated object";
        return false;
    }

    std::string_view src_;
    size_t pos_ = 0;
};

inline bool ParsePointXZ(const JsonValue& v, Vec2& out, std::string& err)
{
    if (v.IsArray()) {
        if (v.arrVal.size() == 2) {
            if (!v.arrVal[0].TryGetFloat(out.x) || !v.arrVal[1].TryGetFloat(out.y)) {
                err = "point [x, z] elements must be finite numbers";
                return false;
            }
            return true;
        }
        if (v.arrVal.size() == 3) {
            float dummyY = 0.0f;
            if (!v.arrVal[0].TryGetFloat(out.x) || !v.arrVal[1].TryGetFloat(dummyY) ||
                !v.arrVal[2].TryGetFloat(out.y)) {
                err = "point [x, y, z] elements must be finite numbers";
                return false;
            }
            return true;
        }
        err = "point array must have 2 [x,z] or 3 [x,y,z] numbers";
        return false;
    }
    if (v.IsObject()) {
        auto itX = v.objVal.find("x");
        auto itZ = v.objVal.find("z");
        if (itX == v.objVal.end() || itZ == v.objVal.end()) {
            err = "point object must contain numeric 'x' and 'z'";
            return false;
        }
        if (!itX->second.TryGetFloat(out.x) || !itZ->second.TryGetFloat(out.y)) {
            err = "point object 'x' and 'z' must be finite numbers";
            return false;
        }
        return true;
    }
    err = "point must be [x, z], [x, y, z], or {\"x\": ..., \"z\": ...}";
    return false;
}

inline bool ParseVec3Flexible(const JsonValue& v, Vec3& out, std::string& err)
{
    if (v.IsArray()) {
        if (v.arrVal.size() == 2) {
            out.y = 0.0f;
            if (!v.arrVal[0].TryGetFloat(out.x) || !v.arrVal[1].TryGetFloat(out.z)) {
                err = "vector [x, z] elements must be finite numbers";
                return false;
            }
            return true;
        }
        if (v.arrVal.size() == 3) {
            if (!v.arrVal[0].TryGetFloat(out.x) || !v.arrVal[1].TryGetFloat(out.y) ||
                !v.arrVal[2].TryGetFloat(out.z)) {
                err = "vector [x, y, z] elements must be finite numbers";
                return false;
            }
            return true;
        }
        err = "vector array must have 2 [x,z] or 3 [x,y,z] numbers";
        return false;
    }
    if (v.IsObject()) {
        auto itX = v.objVal.find("x");
        auto itZ = v.objVal.find("z");
        if (itX == v.objVal.end() || itZ == v.objVal.end()) {
            err = "vector object must contain numeric 'x' and 'z'";
            return false;
        }
        out.y = 0.0f;
        if (!itX->second.TryGetFloat(out.x) || !itZ->second.TryGetFloat(out.z)) {
            err = "vector object 'x' and 'z' must be finite numbers";
            return false;
        }
        auto itY = v.objVal.find("y");
        if (itY != v.objVal.end() && !itY->second.TryGetFloat(out.y)) {
            err = "vector object 'y' must be a finite number";
            return false;
        }
        return true;
    }
    err = "vector must be [x, z], [x, y, z], or {\"x\": ..., \"z\": ...}";
    return false;
}

} // namespace detail

inline bool ParseJson(std::string_view body, JsonValue& out, std::string& err)
{
    detail::JsonParser parser(body);
    return parser.Parse(out, err);
}

// POST /control/pause payload (Phase 1A compatible + Phase 1B auto_pause_events & max_run_ms)
struct PauseControlPayload {
    std::optional<bool> paused;
    std::optional<bool> autoPauseOnNewEnemy;
    std::optional<bool> autoPauseTrooperInjured;
    std::optional<bool> autoPauseTrooperPathDone;
    std::optional<bool> autoPauseMissionEnded;
    std::optional<bool> resetSeenEnemies;
    std::optional<int32_t> maxRunMs; // 0 disables max_run_ms cap
};

inline bool ParsePauseControlJson(std::string_view body, PauseControlPayload& out, std::string& err)
{
    JsonValue root;
    if (!ParseJson(body, root, err)) {
        return false;
    }
    if (!root.IsObject()) {
        err = "expected JSON object";
        return false;
    }

    for (const auto& [key, val] : root.objVal) {
        if (key == "paused") {
            if (!val.IsBool()) {
                err = "'paused' must be boolean";
                return false;
            }
            out.paused = val.boolVal;
        } else if (key == "auto_pause_on_new_enemy" || key == "new_enemy") {
            if (!val.IsBool()) {
                err = "'" + key + "' must be boolean";
                return false;
            }
            out.autoPauseOnNewEnemy = val.boolVal;
        } else if (key == "trooper_injured") {
            if (!val.IsBool()) {
                err = "'trooper_injured' must be boolean";
                return false;
            }
            out.autoPauseTrooperInjured = val.boolVal;
        } else if (key == "trooper_path_done") {
            if (!val.IsBool()) {
                err = "'trooper_path_done' must be boolean";
                return false;
            }
            out.autoPauseTrooperPathDone = val.boolVal;
        } else if (key == "mission_ended") {
            if (!val.IsBool()) {
                err = "'mission_ended' must be boolean";
                return false;
            }
            out.autoPauseMissionEnded = val.boolVal;
        } else if (key == "reset_seen_enemies") {
            if (!val.IsBool()) {
                err = "'reset_seen_enemies' must be boolean";
                return false;
            }
            out.resetSeenEnemies = val.boolVal;
        } else if (key == "max_run_ms") {
            if (val.IsNull()) {
                out.maxRunMs = 0;
            } else {
                int64_t ms = 0;
                if (!val.TryGetInt64(ms) || ms < 0 || ms > 3600000) {
                    err = "'max_run_ms' must be null or integer in [0, 3600000]";
                    return false;
                }
                out.maxRunMs = static_cast<int32_t>(ms);
            }
        } else if (key == "auto_pause_events") {
            if (!val.IsObject()) {
                err = "'auto_pause_events' must be JSON object";
                return false;
            }
            for (const auto& [ek, ev] : val.objVal) {
                if (!ev.IsBool()) {
                    err = "'auto_pause_events." + ek + "' must be boolean";
                    return false;
                }
                if (ek == "new_enemy") {
                    out.autoPauseOnNewEnemy = ev.boolVal;
                } else if (ek == "trooper_injured") {
                    out.autoPauseTrooperInjured = ev.boolVal;
                } else if (ek == "trooper_path_done") {
                    out.autoPauseTrooperPathDone = ev.boolVal;
                } else if (ek == "mission_ended") {
                    out.autoPauseMissionEnded = ev.boolVal;
                } else {
                    err = "unknown field 'auto_pause_events." + ek + "'";
                    return false;
                }
            }
        } else {
            err = "unknown field '" + key + "'";
            return false;
        }
    }
    return true;
}

// POST /trooper/{id}/path payload
struct PathWritePayload {
    std::vector<Vec2> points;
    bool autoActions = false;
};

inline bool ParsePathWriteJson(std::string_view body, PathWritePayload& out, std::string& err)
{
    JsonValue root;
    if (!ParseJson(body, root, err)) {
        return false;
    }
    if (!root.IsObject()) {
        err = "expected JSON object";
        return false;
    }
    bool sawPoints = false;
    for (const auto& [key, val] : root.objVal) {
        if (key == "points") {
            if (!val.IsArray()) {
                err = "'points' must be an array";
                return false;
            }
            if (val.arrVal.size() > 512) {
                err = "'points' exceeds maximum length of 512";
                return false;
            }
            out.points.clear();
            out.points.reserve(val.arrVal.size());
            for (size_t i = 0; i < val.arrVal.size(); ++i) {
                Vec2 pt{};
                std::string ptErr;
                if (!detail::ParsePointXZ(val.arrVal[i], pt, ptErr)) {
                    err = "points[" + std::to_string(i) + "]: " + ptErr;
                    return false;
                }
                out.points.push_back(pt);
            }
            sawPoints = true;
        } else if (key == "auto_actions") {
            if (!val.IsBool()) {
                err = "'auto_actions' must be boolean";
                return false;
            }
            out.autoActions = val.boolVal;
        } else {
            err = "unknown field '" + key + "'";
            return false;
        }
    }
    if (!sawPoints) {
        err = "missing required field 'points'";
        return false;
    }
    return true;
}

// POST /trooper/{id}/action payload
struct ActionWritePayload {
    std::optional<std::string> typeName;
    std::optional<int32_t> typeValue;
    std::optional<int32_t> wpIndex;
    std::optional<Vec2> pos;
    std::optional<Vec3> direction;
    std::optional<Vec3> v1;
    std::optional<float> v2x;
    std::optional<uint32_t> targetId;
    std::optional<std::string> inventorySlotName;
    std::optional<int32_t> inventorySlotValue;
    std::optional<std::string> gocodeName;
    std::optional<int32_t> gocodeValue;
    std::optional<uint32_t> flags;
};

inline bool ParseActionWriteJson(std::string_view body, ActionWritePayload& out, std::string& err)
{
    JsonValue root;
    if (!ParseJson(body, root, err)) {
        return false;
    }
    if (!root.IsObject()) {
        err = "expected JSON object";
        return false;
    }
    for (const auto& [key, val] : root.objVal) {
        if (key == "type") {
            if (val.IsString()) {
                out.typeName = val.strVal;
            } else {
                int64_t iv = 0;
                if (!val.TryGetInt64(iv) || iv < 0 || iv > 255) {
                    err = "'type' must be action name string or non-negative integer";
                    return false;
                }
                out.typeValue = static_cast<int32_t>(iv);
            }
        } else if (key == "wp_index") {
            if (!val.IsNull()) {
                int64_t iv = 0;
                if (!val.TryGetInt64(iv) || iv < -1 || iv > 16383) {
                    err = "'wp_index' must be integer in [-1, 16383]";
                    return false;
                }
                out.wpIndex = static_cast<int32_t>(iv);
            }
        } else if (key == "pos") {
            if (!val.IsNull()) {
                Vec2 p{};
                std::string pe;
                if (!detail::ParsePointXZ(val, p, pe)) {
                    err = "pos: " + pe;
                    return false;
                }
                out.pos = p;
            }
        } else if (key == "direction" || key == "look_at_pos") {
            if (!val.IsNull()) {
                Vec3 d{};
                std::string de;
                if (!detail::ParseVec3Flexible(val, d, de)) {
                    err = key + ": " + de;
                    return false;
                }
                out.direction = d;
            }
        } else if (key == "v1" || key == "target_pos") {
            if (!val.IsNull()) {
                Vec3 v{};
                std::string ve;
                if (!detail::ParseVec3Flexible(val, v, ve)) {
                    err = key + ": " + ve;
                    return false;
                }
                out.v1 = v;
            }
        } else if (key == "v2_x") {
            if (!val.IsNull()) {
                float f = 0.0f;
                if (!val.TryGetFloat(f)) {
                    err = "'v2_x' must be finite number";
                    return false;
                }
                out.v2x = f;
            }
        } else if (key == "target_id") {
            if (!val.IsNull()) {
                int64_t iv = 0;
                if (!val.TryGetInt64(iv) || iv < 0 || iv >= 12000) {
                    err = "'target_id' must be integer in [0, 11999]";
                    return false;
                }
                out.targetId = static_cast<uint32_t>(iv);
            }
        } else if (key == "inventory_slot") {
            if (!val.IsNull()) {
                if (val.IsString()) {
                    out.inventorySlotName = val.strVal;
                } else {
                    int64_t iv = 0;
                    if (!val.TryGetInt64(iv) || iv < 0 || iv > 64) {
                        err = "'inventory_slot' must be slot name string or integer in [0, 64]";
                        return false;
                    }
                    out.inventorySlotValue = static_cast<int32_t>(iv);
                }
            }
        } else if (key == "gocode") {
            if (!val.IsNull()) {
                if (val.IsString()) {
                    out.gocodeName = val.strVal;
                } else {
                    int64_t iv = 0;
                    if (!val.TryGetInt64(iv) || iv < 0 || iv > 16) {
                        err = "'gocode' must be string ('A'..'D') or integer";
                        return false;
                    }
                    out.gocodeValue = static_cast<int32_t>(iv);
                }
            }
        } else if (key == "flags") {
            if (!val.IsNull()) {
                int64_t iv = 0;
                if (!val.TryGetInt64(iv) || iv < 0 || iv > 0xFFFF) {
                    err = "'flags' must be unsigned integer";
                    return false;
                }
                out.flags = static_cast<uint32_t>(iv);
            }
        } else {
            err = "unknown field '" + key + "'";
            return false;
        }
    }
    if (!out.typeName.has_value() && !out.typeValue.has_value()) {
        err = "missing required field 'type'";
        return false;
    }
    return true;
}

// POST /control/roe payload
struct RoeControlPayload {
    std::optional<bool> silent;
    std::optional<bool> alwaysWait;
    std::optional<bool> allowShoot;
    std::optional<bool> toggleSilent;
    std::optional<uint32_t> trooperId;
};

inline bool ParseRoeControlJson(std::string_view body, RoeControlPayload& out, std::string& err)
{
    if (body.empty()) {
        return true;
    }
    JsonValue root;
    if (!ParseJson(body, root, err)) {
        return false;
    }
    if (!root.IsObject()) {
        err = "expected JSON object";
        return false;
    }
    for (const auto& [key, val] : root.objVal) {
        if (key == "silent") {
            if (!val.IsBool()) {
                err = "'silent' must be boolean";
                return false;
            }
            out.silent = val.boolVal;
        } else if (key == "always_wait") {
            if (!val.IsBool()) {
                err = "'always_wait' must be boolean";
                return false;
            }
            out.alwaysWait = val.boolVal;
        } else if (key == "allow_shoot") {
            if (!val.IsBool()) {
                err = "'allow_shoot' must be boolean";
                return false;
            }
            out.allowShoot = val.boolVal;
        } else if (key == "toggle_silent") {
            if (!val.IsBool()) {
                err = "'toggle_silent' must be boolean";
                return false;
            }
            out.toggleSilent = val.boolVal;
        } else if (key == "trooper_id") {
            if (!val.IsNull()) {
                int64_t iv = 0;
                if (!val.TryGetInt64(iv) || iv <= 0 || iv >= 12000) {
                    err = "'trooper_id' must be integer in [1, 11999]";
                    return false;
                }
                out.trooperId = static_cast<uint32_t>(iv);
            }
        } else {
            err = "unknown field '" + key + "'";
            return false;
        }
    }
    return true;
}

} // namespace bridge
