#pragma once
#include <charconv>
#include <cmath>
#include <cstdint>
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>
#include <variant>
#include <vector>

namespace bang {
    struct Json {
        using Array = std::vector<Json>;
        using Object = std::map<std::string, Json, std::less<>>;
        std::variant<std::nullptr_t, bool, double, std::string, Array, Object> data;
        Json():data(nullptr){}
        bool operator==(const Json&) const = default;
        Json(int v):data(double(v)){}
        Json(const char* v):data(std::string(v)){}
        Array& array() {
            return std::get<Array>(data);
        }
        Object& object() {
            return std::get<Object>(data);
        }
        Json& at(std::string_view key) {
            return object().at(std::string(key));
        }
        Json& operator[](size_t i) {
            return array().at(i);
        }
        std::string dump()const;
        template<class T> Json(T value):data(std::move(value)){}
        bool null() const{return std::holds_alternative<std::nullptr_t>(data); }
        const Array& array()const{return std::get<Array>(data); }
        const Object& object()const{return std::get<Object>(data); }
        const std::string& string()const{return std::get<std::string>(data); }
        double number()const{return std::get<double>(data); }
        int integer()const{double n = number(); if (n<INT32_MIN || n>INT32_MAX || n != std::trunc(n))throw std::runtime_error("invalid integer operand"); return int(n); }
        bool boolean()const{return std::get<bool>(data); }
        const Json& at(std::string_view key)const{return object().at(std::string(key)); }
        const Json& operator[](size_t i)const{return array().at(i); }
        static void utf8(std::string& out, uint32_t c) {
            if (c<128)out += char(c);
            else if (c<2048) {
                out += char(192|(c>>6));
                out += char(128|(c&63));
            }
            else if (c<65536) {
                out += char(224|(c>>12));
                out += char(128|((c>>6)&63));
                out += char(128|(c&63));
            }
            else {
                out += char(240|(c>>18));
                out += char(128|((c>>12)&63));
                out += char(128|((c>>6)&63));
                out += char(128|(c&63));
            }
        }
        struct Parser {
            std::string_view text;
            size_t p = 0;
            unsigned depth = 0;
            [[noreturn]] void fail()const{throw std::runtime_error("invalid bytecode JSON at byte "+std::to_string(p)); }
            void ws() {
                while (p<text.size() && (text[p] == ' ' || text[p] == '\n' || text[p] == '\r' || text[p] == '\t'))++p;
            }
            bool take(char c) {
                ws();
                if (p<text.size() && text[p] == c) {
                    ++p;
                    return true;
                }
                return false;
            }
            uint32_t hex() {
                uint32_t v = 0;
                for (int i = 0; i<4; ++i) {
                    if (p >= text.size())fail();
                    char c = text[p++];
                    int d = c >= '0' && c <= '9'?c-'0':c >= 'a' && c <= 'f'?c-'a'+10:c >= 'A' && c <= 'F'?c-'A'+10:-1;
                    if (d<0)fail();
                    v = (v<<4)|unsigned(d);
                }
                return v;
            }
            std::string str() {
                if (!take('"'))fail();
                std::string out;
                while (p<text.size()) {
                    unsigned char c = text[p++];
                    if (c == '"')return out;
                    if (c<32)fail();
                    if (c != '\\') {
                        out += char(c);
                        continue;
                    }
                    if (p == text.size())fail();
                    c = text[p++];
                    switch (c) {
                        case '"':case '\\':case '/':out += char(c);
                        break;
                        case 'n':out += '\n';
                        break;
                        case 'r':out += '\r';
                        break;
                        case 't':out += '\t';
                        break;
                        case 'b':out += '\b';
                        break;
                        case 'f':out += '\f';
                        break;
                        case 'u': {
                            uint32_t cp = hex();
                            if (cp >= 0xd800 && cp <= 0xdbff) {
                                if (p+2>text.size() || text[p++] != '\\' || text[p++] != 'u')fail();
                                uint32_t low = hex();
                                if (low<0xdc00 || low>0xdfff)fail();
                                cp = 0x10000+((cp-0xd800)<<10)+(low-0xdc00);
                            } else if (cp >= 0xdc00 && cp <= 0xdfff)fail();
                            utf8(out, cp);
                            break;
                        }
                        default:fail();
                    }
                }
                fail();
            }
            Json value() {
                ws();
                if (p == text.size() || ++depth>256)fail();
                Json out;
                if (text[p] == '"')out = Json(str());
                else if (take('[')) {
                    Array a;
                    if (!take(']')) {
                        do{if (a.size()>16000000)fail(); a.push_back(value()); }while (take(','));
                        if (!take(']'))fail();
                    }
                    out = Json(std::move(a));
                }
                else if (take('{')) {
                    Object o;
                    if (!take('}')) {
                        do{auto k = str(); if (!take(':'))fail(); auto v = value(); if (!o.emplace(std::move(k), std::move(v)).second)fail(); }while (take(','));
                        if (!take('}'))fail();
                    }
                    out = Json(std::move(o));
                }
                else if (text.substr(p, 4) == "null") {
                    p += 4;
                    out = Json();
                }
                else if (text.substr(p, 4) == "true") {
                    p += 4;
                    out = Json(true);
                }
                else if (text.substr(p, 5) == "false") {
                    p += 5;
                    out = Json(false);
                }
                else {
                    size_t start = p;
                    if (text[p] == '-')++p;
                    while (p<text.size() && text[p] >= '0' && text[p] <= '9')++p;
                    if (p<text.size() && text[p] == '.') {
                        ++p;
                        while (p<text.size() && text[p] >= '0' && text[p] <= '9')++p;
                    }
                    if (p<text.size() && (text[p] == 'e' || text[p] == 'E')) {
                        ++p;
                        if (p<text.size() && (text[p] == '+' || text[p] == '-'))++p;
                        while (p<text.size() && text[p] >= '0' && text[p] <= '9')++p;
                    }
                    double n = 0;
                    auto r = std::from_chars(text.data()+start, text.data()+p, n);
                    if (r.ec != std::errc() || r.ptr != text.data()+p || !std::isfinite(n))fail();
                    out = Json(n);
                }
                --depth;
                return out;
            }
        };
        static Json parse(std::string_view source) {
            Parser p{source};
            Json j = p.value();
            p.ws();
            if (p.p != source.size())p.fail();
            return j;
        }
    };
    inline std::string json_quote(std::string_view s) {
        std::string out = "\"";
        constexpr char hex[] = "0123456789abcdef";
        for (unsigned char c:s) {
            switch (c) {
                case '"':out += "\\\"";
                break;
                case '\\':out += "\\\\";
                break;
                case '\n':out += "\\n";
                break;
                case '\r':out += "\\r";
                break;
                case '\t':out += "\\t";
                break;
                case '\b':out += "\\b";
                break;
                case '\f':out += "\\f";
                break;
                default:if (c<32) {
                    out += "\\u00";
                    out += hex[c>>4];
                    out += hex[c&15];
                } else out += char(c);
            }
        }
        return out+'"';
    }
}

namespace bang {
    inline std::string Json::dump()const{if (null())return "null"; if (auto p = std::get_if<bool>(&data))return *p?"true":"false"; if (auto p = std::get_if<double>(&data)) {
        char b[64];
        auto r = std::to_chars(b, b+64, *p);
        return std::string(b, r.ptr);
    }
    if (auto p = std::get_if<std::string>(&data))return json_quote(*p); std::string out; if (auto p = std::get_if<Array>(&data)) {
        out = "[";
        for (auto&v:*p) {
            if (out.size()>1)out += ',';
            out += v.dump();
        }
        return out+']';
    }
    out = "{"; for (auto&[k, v]:object()) {
        if (out.size()>1)out += ',';
        out += json_quote(k)+':'+v.dump();
    }
    return out+'}'; }
}
