#include "stdlib.hpp"
#include "unicode.hpp"
#include "unicode_case.hpp"

namespace bang {
namespace {

uint32_t codepoint(const String& text, const std::vector<size_t>& offsets, size_t position) {
    return decode_codepoint(text.text, offsets[position], offsets[position + 1]);
}

size_t limit_from(const StandardCall& call, const std::string& name, size_t maximum) {
    auto count = call.integer(name, Value::integer(-1));
    return count < 0 || count > big_i64(int64_t(maximum)) ? maximum : size_t(big_int64(count));
}

Value strip(const StandardCall& call, const String& text) {
    if (!call.bound.has("chars")) return call.vm.string(strip_unicode(text.text));
    auto& chars = *call.text("chars");
    const auto& chars_offsets = chars.chars();
    const auto& offsets = text.chars();
    std::unordered_set<uint32_t> remove;
    for (size_t i = 0; i + 1 < chars_offsets.size(); ++i)
        remove.insert(codepoint(chars, chars_offsets, i));
    size_t first = 0, last = offsets.size() - 1;
    while (first < last && remove.contains(codepoint(text, offsets, first))) ++first;
    while (first < last && remove.contains(codepoint(text, offsets, last - 1))) --last;
    return call.vm.string(text.text.substr(offsets[first], offsets[last] - offsets[first]));
}

Value replace(const StandardCall& call, const String& input) {
    const auto& source = input.text;
    const auto& old = call.text("old")->text;
    const auto& replacement = call.text("new")->text;
    size_t count = limit_from(call, "count", source.size() + 1);
    std::string out;
    out.reserve(source.size());
    if (old.empty()) {
        const auto& offsets = input.chars();
        for (size_t i = 0; i < offsets.size(); ++i) {
            if (i < count) out += replacement;
            if (i + 1 < offsets.size()) out.append(source, offsets[i], offsets[i + 1] - offsets[i]);
        }
    } else {
        size_t last = 0;
        while (count) {
            size_t at = source.find(old, last);
            if (at == source.npos) break;
            out.append(source, last, at - last);
            out += replacement;
            last = at + old.size();
            --count;
        }
        out.append(source, last);
    }
    return call.vm.string(std::move(out));
}

Value change_case(const StandardCall& call, const String& text) {
    const auto& offsets = text.chars();
    bool upper = call.name == "upper";
    std::string result;
    result.reserve(text.text.size());
    bool preceded_by_cased = false;
    for (size_t i = 0; i + 1 < offsets.size(); ++i) {
        auto point = codepoint(text, offsets, i);
        if (!upper && point == 0x3a3 && preceded_by_cased) {
            size_t next = i + 1;
            while (next + 1 < offsets.size() && unicode_case_ignorable(codepoint(text, offsets, next)))
                ++next;
            bool followed_by_cased = next + 1 < offsets.size() && unicode_cased(codepoint(text, offsets, next));
            Json::utf8(result, followed_by_cased ? 0x3c3 : 0x3c2);
        } else if (point < 128) {
            if (upper && point >= 'a' && point <= 'z') point -= 'a' - 'A';
            else if (!upper && point >= 'A' && point <= 'Z') point += 'a' - 'A';
            result += char(point);
        } else {
            auto mapping = upper ? unicode_upper(point) : unicode_lower(point);
            if (mapping.empty()) result.append(text.text, offsets[i], offsets[i + 1] - offsets[i]);
            else result.append(mapping);
        }
        // Final_Sigma looks past case-ignorable characters in either direction.
        auto original = codepoint(text, offsets, i);
        if (!upper && !unicode_case_ignorable(original)) preceded_by_cased = unicode_cased(original);
    }
    return call.vm.string(std::move(result));
}

Value find(const StandardCall& call, const String& text) {
    const auto& needle = call.text("needle")->text;
    const auto& offsets = text.chars();
    int64_t length = int64_t(offsets.size() - 1);
    Big start = call.integer("start", Value::integer(0));
    Big stop = call.integer("stop", Value::integer(length));
    Big size = big_i64(length);
    if (start < 0) start += size;
    if (stop < 0) stop += size;
    if (start < 0) start = 0;
    if (stop < 0) stop = 0;
    if (stop > size) stop = size;
    if (stop < start) return Value::integer(-1);
    size_t first = offsets[size_t(big_int64(start))], last = offsets[size_t(big_int64(stop))];
    auto byte = std::string_view(text.text).substr(first, last - first).find(needle);
    if (byte == std::string_view::npos) return Value::integer(-1);
    auto position = std::lower_bound(offsets.begin(), offsets.end(), first + byte);
    return Value::integer(int64_t(position - offsets.begin()));
}

Value split(const StandardCall& call, const String& input) {
    const auto& text = input.text;
    bool explicit_separator = call.bound.has("sep");
    std::string_view separator = explicit_separator ? call.text("sep")->text : std::string_view{};
    if (explicit_separator && separator.empty()) call.fail("split separator must not be empty");
    size_t count = limit_from(call, "maxsplit", text.size());
    std::vector<Value> parts;
    if (explicit_separator) {
        size_t start = 0;
        while (count) {
            size_t at = text.find(separator, start);
            if (at == text.npos) break;
            parts.push_back(call.vm.string(text.substr(start, at - start)));
            start = at + separator.size();
            --count;
        }
        parts.push_back(call.vm.string(text.substr(start)));
    } else {
        const auto& offsets = input.chars();
        size_t end = offsets.size() - 1, position = 0;
        auto space = [&](size_t i) { return unicode_space(codepoint(input, offsets, i)); };
        while (position < end) {
            while (position < end && space(position)) ++position;
            if (position == end) break;
            size_t start = position;
            if (!count) {
                parts.push_back(call.vm.string(text.substr(offsets[start])));
                break;
            }
            while (position < end && !space(position)) ++position;
            parts.push_back(call.vm.string(text.substr(offsets[start], offsets[position] - offsets[start])));
            --count;
        }
    }
    return call.vm.array(std::move(parts));
}

}

std::optional<Value> text_builtin(const StandardCall& call) {
    const auto& name = call.name;
    if (name == "strip") return strip(call, *call.text());
    if (name == "replace") return replace(call, *call.text());
    if (name == "lower" || name == "upper") return change_case(call, *call.text());
    if (name == "startswith" || name == "endswith") {
        const auto& text = call.text()->text;
        if (name == "startswith") return Value::boolean(text.starts_with(call.text("prefix")->text));
        return Value::boolean(text.ends_with(call.text("suffix")->text));
    }
    if (name == "find") return find(call, *call.text());
    if (name == "split") return split(call, *call.text());
    return std::nullopt;
}
}
