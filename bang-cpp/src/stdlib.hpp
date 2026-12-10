#pragma once
#include "runtime.hpp"

namespace bang {
struct StandardCall {
    VM& vm;
    const std::string& name;
    const Bound& bound;
    Span span;

    Value value(const std::string& key = "input", Value fallback = {}) const {
        return bound.get(key, fallback);
    }
    Big integer(const std::string& key, Value fallback = {}) const {
        auto arg = value(key, fallback);
        if (!arg.integral()) fail(name + " parameter '" + key + "' must be an integer");
        return as_big(arg);
    }
    String* text(const std::string& key = "input") const {
        auto arg = value(key);
        if (arg.tag != Tag::String) fail(name + " parameter '" + key + "' must be a string");
        return arg.as<String>();
    }
    bool flag(const std::string& key, bool fallback = false) const {
        return bound.has(key) ? plain_truth(value(key)) : fallback;
    }
    [[noreturn]] void fail(std::string message) const {
        vm.fail(std::move(message), span);
    }
};

Value standard_builtin(const StandardCall&);
std::optional<Value> text_builtin(const StandardCall&);
Value data_builtin(const StandardCall&);
}
