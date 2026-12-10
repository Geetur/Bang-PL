#include "stdlib.hpp"
#include <locale>

namespace bang {
namespace {

constexpr unsigned json_depth = 256;
constexpr size_t json_digits = 4300;
constexpr unsigned json_indent = 16;

class DataJsonParser : public Json::Parser {
    VM& vm;

    void digits() {
        size_t start = p;
        while (p < text.size() && text[p] >= '0' && text[p] <= '9') ++p;
        if (p == start) fail();
    }

    Value number() {
        size_t start = p;
        if (text[p] == '-') ++p;
        if (p < text.size() && text[p] == '0') ++p;
        else digits();
        bool real = false;
        if (p < text.size() && text[p] == '.') {
            ++p;
            digits();
            real = true;
        }
        if (p < text.size() && (text[p] == 'e' || text[p] == 'E')) {
            ++p;
            if (p < text.size() && (text[p] == '+' || text[p] == '-')) ++p;
            digits();
            real = true;
        }
        auto token = text.substr(start, p - start);
        auto end = token.data() + token.size();
        if (!real) {
            if (token.size() - size_t(token.starts_with('-')) > json_digits) fail();
            int64_t value;
            auto parsed = std::from_chars(token.data(), end, value);
            if (parsed.ec == std::errc() && parsed.ptr == end) return Value::integer(value);
            return vm.integer(big_parse(std::string(token)));
        }
        double value = 0;
        auto parsed = std::from_chars(token.data(), end, value);
        if (parsed.ec == std::errc::result_out_of_range) {
            // Formatted extraction accepts underflow to zero, including very small exponents.
            std::istringstream stream{std::string(token)};
            stream.imbue(std::locale::classic());
            if (!(stream >> value) || !stream.eof()) fail();
        } else if (parsed.ec != std::errc() || parsed.ptr != end) fail();
        if (!std::isfinite(value)) fail();
        return Value::real(value);
    }

    Value item(unsigned level) {
        ws();
        if (p == text.size() || level > json_depth) fail();
        if (text[p] == '"') return vm.string(str());
        if (take('[')) {
            std::vector<Value> entries;
            if (!take(']')) {
                do { entries.push_back(item(level + 1)); } while (take(','));
                if (!take(']')) fail();
            }
            return vm.array(std::move(entries));
        }
        if (take('{')) {
            auto* object = vm.make<Mapping>();
            if (!take('}')) {
                do {
                    auto key = vm.string(str());
                    if (object->get(key) || !take(':')) fail();
                    object->put(key, item(level + 1));
                } while (take(','));
                if (!take('}')) fail();
            }
            return Value::object(object);
        }
        if (text.substr(p, 4) == "null") { p += 4; return {}; }
        if (text.substr(p, 4) == "true") { p += 4; return Value::boolean(true); }
        if (text.substr(p, 5) == "false") { p += 5; return Value::boolean(false); }
        return number();
    }

public:
    DataJsonParser(VM& vm, std::string_view source) : Json::Parser{source}, vm(vm) {}
    Value parse() {
        auto result = item(0);
        ws();
        if (p != text.size()) fail();
        return result;
    }
};

class DataJsonWriter {
    const StandardCall& call;
    unsigned indent;
    std::unordered_set<Obj*> active;
    std::string output;

    void new_line(unsigned level) {
        if (!indent) return;
        output += '\n';
        output.append(level * indent, ' ');
    }

    void quote(Value value) {
        auto* string = value.as<String>();
        try {
            string->validate();
        } catch (const std::invalid_argument&) {
            call.fail("stringify_json: JSON strings must be valid UTF-8");
        }
        output += json_quote(string->text);
    }

    void container(Value value, unsigned level) {
        if (!active.insert(value.obj).second) call.fail("stringify_json: cyclic data cannot be encoded as JSON");
        bool object = value.tag == Tag::Dict;
        size_t count = object ? value.as<Mapping>()->entries.size() : value.as<Sequence>()->values.size();
        output += object ? '{' : '[';
        for (size_t index = 0; index < count; ++index) {
            if (index) output += ',';
            new_line(level + 1);
            if (object) {
                auto [key, member] = value.as<Mapping>()->entries[index];
                if (key.tag != Tag::String) call.fail("stringify_json: JSON object keys must be strings");
                quote(key);
                output += indent ? ": " : ":";
                item(member, level + 1);
            } else item(value.as<Sequence>()->values[index], level + 1);
        }
        if (count) new_line(level);
        output += object ? '}' : ']';
        active.erase(value.obj);
    }

    void item(Value value, unsigned level) {
        if (level > json_depth) call.fail("stringify_json: JSON nesting is too deep");
        switch (value.tag) {
        case Tag::None: output += "null"; break;
        case Tag::Bool: output += value.i ? "true" : "false"; break;
        case Tag::Int: output += std::to_string(value.i); break;
        case Tag::Float:
            if (!std::isfinite(value.d)) call.fail("stringify_json: JSON numbers must be finite");
            output += format(value);
            break;
        case Tag::BigInt: {
            auto digits = big_string(value.as<BigInteger>()->value);
            if (digits.size() - size_t(digits.starts_with('-')) > json_digits)
                call.fail("stringify_json: integer exceeds the digit limit");
            output += digits;
            break;
        }
        case Tag::String: quote(value); break;
        case Tag::Array: case Tag::Dict: container(value, level); break;
        default: call.fail("stringify_json: value cannot be encoded as JSON");
        }
    }

public:
    DataJsonWriter(const StandardCall& call, unsigned indent) : call(call), indent(indent) {}
    std::string write(Value value) {
        item(value, 0);
        return std::move(output);
    }
};

std::string_view csv_separator(const StandardCall& call) {
    if (!call.bound.has("sep")) return ",";
    auto* separator = call.text("sep");
    if (separator->chars().size() != 2 || separator->text == "\"" || separator->text == "\n" ||
        separator->text == "\r" || separator->text[0] == '\0')
        call.fail(call.name + " sep must be one character other than a quote, line ending, or NUL");
    return separator->text;
}

Value parse_csv(const StandardCall& call, std::string_view text, std::string_view separator) {
    enum class State { Start, Bare, Quoted, Closed };
    auto state = State::Start;
    std::vector<Value> rows, row;
    std::string field;
    auto finish_field = [&] {
        row.push_back(call.vm.string(std::move(field)));
        field.clear();
        state = State::Start;
    };
    auto finish_row = [&] {
        if (state != State::Start || !row.empty()) finish_field();
        rows.push_back(call.vm.array(std::move(row)));
        row.clear();
    };
    size_t i = 0;
    while (i < text.size()) {
        char c = text[i++];
        if (state == State::Quoted) {
            if (c != '"') field += c;
            else if (i < text.size() && text[i] == '"') {
                field += c;
                ++i;
            } else state = State::Closed;
        } else if (text.substr(i - 1, separator.size()) == separator) {
            finish_field();
            i += separator.size() - 1;
        } else if (c == '\n' || c == '\r') {
            finish_row();
            if (c == '\r' && i < text.size() && text[i] == '\n') ++i;
        } else if (state == State::Closed) {
            call.fail("parse_csv: unexpected character after closing quote");
        } else if (state == State::Start && c == '"') {
            state = State::Quoted;
        } else {
            field += c;
            state = State::Bare;
        }
    }
    if (state == State::Quoted) call.fail("parse_csv: unterminated quoted field");
    if (state != State::Start || !row.empty()) finish_row();
    return call.vm.array(std::move(rows));
}

Value stringify_csv(const StandardCall& call, std::string_view separator) {
    auto input = call.value();
    if (input.tag != Tag::Array) call.fail("stringify_csv expects an array of rows");
    std::string output;
    for (auto row : input.as<Sequence>()->values) {
        if (row.tag != Tag::Array) call.fail("stringify_csv expects an array of rows");
        const auto& cells = row.as<Sequence>()->values;
        for (size_t index = 0; index < cells.size(); ++index) {
            if (index) output += separator;
            auto cell = cells[index];
            if (cell.tag != Tag::None && !cell.number() && cell.tag != Tag::String)
                call.fail("stringify_csv cells must be strings, numbers, or none");
            auto text = cell.tag == Tag::None ? std::string() : format(cell);
            bool quoted = text.find(separator) != text.npos || text.find_first_of("\"\r\n") != text.npos ||
                (text.empty() && cells.size() == 1);
            if (quoted) {
                output += '"';
                for (char c : text) {
                    if (c == '"') output += '"';
                    output += c;
                }
                output += '"';
            } else output += text;
        }
        output += "\r\n";
    }
    return call.vm.string(std::move(output));
}

}

Value data_builtin(const StandardCall& call) {
    if (call.name == "parse_json") {
        auto* text = call.text();
        try {
            text->validate();
            return DataJsonParser(call.vm, text->text).parse();
        } catch (const std::runtime_error&) {
            call.fail("parse_json expects valid JSON with unique keys and finite numbers");
        } catch (const std::invalid_argument&) {
            call.fail("parse_json expects valid JSON with unique keys and finite numbers");
        }
    }
    if (call.name == "stringify_json") {
        auto indent = call.integer("indent", Value::integer(0));
        if (indent < 0 || indent > json_indent) call.fail("stringify_json indent must be from 0 through 16");
        return call.vm.string(DataJsonWriter(call, unsigned(big_int64(indent))).write(call.value()));
    }
    if (call.name == "parse_csv") {
        auto* text = call.text();
        return parse_csv(call, text->text, csv_separator(call));
    }
    if (call.name == "stringify_csv") return stringify_csv(call, csv_separator(call));
    call.fail("unknown standard builtin '" + call.name + "'");
}
}
