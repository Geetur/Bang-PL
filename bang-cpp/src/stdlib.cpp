#include "stdlib.hpp"
#include "numeric.hpp"
#include <cstdlib>
#include <numbers>

namespace bang {
namespace {

Value reverse(const StandardCall& call, Value input) {
    if (input.tag == Tag::String) {
        auto* text = input.as<String>();
        const auto& offsets = text->chars();
        std::string result;
        result.reserve(text->text.size());
        for (size_t end = offsets.size() - 1; end > 0; --end)
            result.append(text->text, offsets[end - 1], offsets[end] - offsets[end - 1]);
        return call.vm.string(std::move(result));
    }
    auto values = call.vm.iterable(call.name, input, call.span);
    std::reverse(values.begin(), values.end());
    return call.vm.array(std::move(values));
}

Value unique(const StandardCall& call, Value input) {
    auto values = call.vm.iterable(call.name, input, call.span);
    std::vector<Value> result, unhashable;
    std::unordered_set<Value, VHash, VEqual> seen;
    auto contains = [](const std::vector<Value>& sequence, Value item) {
        return std::ranges::any_of(sequence, [&](Value current) { return equal(current, item); });
    };
    for (auto item : values) {
        if (hashable(item)) {
            if (contains(unhashable, item) || !seen.insert(item).second) continue;
        } else {
            if (contains(result, item)) continue;
            unhashable.push_back(item);
        }
        result.push_back(item);
    }
    return call.vm.array(std::move(result));
}

Value flatten(const StandardCall& call, Value input) {
    if (input.tag != Tag::Array) call.fail("flatten expects an array input (got " + type_name(input) + ")");
    Big depth = call.integer("depth", Value::integer(1));
    if (depth < 0) call.fail("flatten depth must be nonnegative");
    struct Cursor {
        Sequence* source;
        size_t index;
        Big remaining;
    };
    auto* root = input.as<Sequence>();
    std::vector<Cursor> stack{{root, 0, std::move(depth)}};
    std::unordered_set<Sequence*> active{root};
    std::vector<Value> result;
    while (!stack.empty()) {
        auto& cursor = stack.back();
        if (cursor.index == cursor.source->values.size()) {
            active.erase(cursor.source);
            stack.pop_back();
            continue;
        }
        auto value = cursor.source->values[cursor.index++];
        if (value.tag == Tag::Array && cursor.remaining > 0) {
            auto* child = value.as<Sequence>();
            if (!active.insert(child).second) call.fail("flatten cannot expand a cyclic array");
            Big remaining = cursor.remaining - 1;
            stack.push_back({child, 0, std::move(remaining)});
        } else result.push_back(value);
    }
    return call.vm.array(std::move(result));
}

Value endpoint(const StandardCall& call, Value input) {
    bool first = call.name == "first";
    if (input.tag == Tag::String) {
        auto* text = input.as<String>();
        const auto& offsets = text->chars();
        if (offsets.size() <= 1) return call.value("default");
        size_t at = first ? 0 : offsets.size() - 2;
        return call.vm.character(std::string_view(text->text).substr(offsets[at], offsets[at + 1] - offsets[at]));
    }
    if (input.tag == Tag::Dict) {
        const auto& entries = input.as<Mapping>()->entries;
        if (entries.empty()) return call.value("default");
        return first ? entries.front().first : entries.back().first;
    }
    if (input.tag != Tag::Array && input.tag != Tag::Set && input.tag != Tag::Frozen)
        call.fail(call.name + " expects an iterable input (got " + type_name(input) + ")");
    const auto& values = input.as<Sequence>()->values;
    if (values.empty()) return call.value("default");
    return first ? values.front() : values.back();
}

Value prod(const StandardCall& call, Value input) {
    auto values = call.vm.iterable(call.name, input, call.span);
    auto result = call.value("initial", Value::integer(1));
    if (!result.number()) call.fail("prod initial value must be a number");
    for (auto item : values) {
        if (!item.number()) call.fail("prod items must be numbers");
        if (result.tag == Tag::Float || item.tag == Tag::Float) {
            double product = as_double(result) * as_double(item);
            if (!std::isfinite(product)) call.fail("prod result must be finite");
            result = Value::real(product);
        } else if (!(small_int(result) && small_int(item) &&
                     inline_integer(BinaryOp::Multiply, result.i, item.i, result))) {
            result = call.vm.integer(as_big(result) * as_big(item));
        }
    }
    return result;
}

Big power_of_ten(unsigned exponent) {
    Big result = 1, base = 10;
    while (exponent) {
        if (exponent & 1) result *= base;
        exponent >>= 1;
        if (exponent) base *= base;
    }
    return result;
}

Big nearest_even(const Big& numerator, const Big& denominator) {
    Big quotient = numerator / denominator, remainder = numerator % denominator;
    if (remainder < 0) remainder = -remainder;
    Big twice = remainder * 2;
    if (twice > denominator || (twice == denominator && quotient % 2 != 0))
        quotient += numerator < 0 ? -1 : 1;
    return quotient;
}

Value round_number(const StandardCall& call, Value number) {
    bool has_digits = call.bound.has("digits");
    Big digits = call.integer("digits", Value::integer(0));
    if (number.integral()) {
        auto value = as_big(number);
        if (digits >= 0) return call.vm.integer(std::move(value));
        if (-digits > big_bits(value)) return Value::integer(0);
        Big step = power_of_ten(unsigned(-big_int64(digits)));
        return call.vm.integer(nearest_even(value, step) * step);
    }
    if (digits > 323) return number;
    if (digits < -308) return Value::real(std::copysign(0.0, number.d));
    int decimal_places = int(big_int64(digits));
    int exponent;
    double mantissa = std::frexp(number.d, &exponent);
    Big numerator = big_i64(int64_t(std::ldexp(mantissa, 53)));
    Big denominator = 1;
    if (exponent >= 53) numerator <<= exponent - 53;
    else denominator <<= 53 - exponent;
    Big scale = power_of_ten(unsigned(std::abs(decimal_places)));
    if (decimal_places >= 0) numerator *= scale;
    else denominator *= scale;
    Big rounded = nearest_even(numerator, denominator);
    if (!has_digits) return call.vm.integer(std::move(rounded));
    if (!rounded) return Value::real(std::copysign(0.0, number.d));
    try {
        if (decimal_places >= 0) return Value::real(big_ratio(rounded, scale));
        double result = big_double(rounded * scale);
        if (std::isfinite(result)) return Value::real(result);
    } catch (const std::overflow_error&) {
        call.fail("round result must be finite");
    }
    call.fail("round result must be finite");
}

Value number_builtin(const StandardCall& call, Value number) {
    if (!number.number()) call.fail(call.name + " expects a number (got " + type_name(number) + ")");
    if (call.name == "round") return round_number(call, number);
    if (call.name == "sqrt") {
        double input = as_double(number);
        if (input < 0) call.fail("sqrt expects a nonnegative number");
        if (!std::isfinite(input)) call.fail("sqrt input is too large for a float");
        return Value::real(std::sqrt(input));
    }
    if (number.integral()) return call.vm.integer(as_big(number));
    return call.vm.integer(big_from_double(call.name == "floor" ? std::floor(number.d) : std::ceil(number.d)));
}

Value gcd(const StandardCall& call) {
    Big left = call.integer("input"), right = call.integer("other");
    if (left < 0) left = -left;
    if (right < 0) right = -right;
    while (right != 0) {
        Big remainder = left % right;
        left = std::move(right);
        right = std::move(remainder);
    }
    return call.vm.integer(std::move(left));
}

Value random(const StandardCall& call) {
    auto& state = call.vm.random_state;
    if (call.bound.has("seed")) {
        const Big modulus = Big(1) << 64;
        Big seed = call.integer("seed") % modulus;
        if (seed < 0) seed += modulus;
        state = big_fits(seed) ? uint64_t(big_int64(seed)) : std::stoull(big_string(seed));
    }
    // SplitMix64, using the top 53 bits to obtain a reproducible double in [0, 1).
    auto bits = (state += 0x9E3779B97F4A7C15ull);
    bits = (bits ^ (bits >> 30)) * 0xBF58476D1CE4E5B9ull;
    bits = (bits ^ (bits >> 27)) * 0x94D049BB133111EBull;
    return Value::real(std::ldexp(double((bits ^ (bits >> 31)) >> 11), -53));
}

Value read_environment(const StandardCall& call) {
    const auto& name = call.text()->text;
    if (name.empty() || name.find('=') != name.npos || name.find('\0') != name.npos)
        call.fail("env expects a nonempty name without '=' or NUL");
    if (!call.vm.allow_env) call.fail("environment access is disabled (enable --allow-env)");
#ifdef _WIN32
    auto wide_name = std::filesystem::u8path(name);
    const wchar_t* value = _wgetenv(wide_name.c_str());
    if (!value) return call.value("default");
    auto utf8 = std::filesystem::path(value).u8string();
    std::string result(utf8.begin(), utf8.end());
#else
    const char* value = std::getenv(name.c_str());
    if (!value) return call.value("default");
    std::string result(value);
#endif
    try {
        validate_utf8(result);
    } catch (const std::invalid_argument&) {
        call.fail("env value is not valid UTF-8");
    }
    return call.vm.string(std::move(result));
}

HeapEntry heap_entry(const StandardCall& call, HeapObject& target, Value value, Value priority) {
    if (!priority.number() && priority.tag != Tag::String)
        call.fail("heap priorities must be numbers or strings");
    if (!target.entries.empty() &&
        (priority.tag == Tag::String) != (target.entries.front().priority.tag == Tag::String))
        call.fail("heap priorities must all be numeric or all be strings");
    return {priority, value, target.next_order++};
}

auto heap_order(const HeapObject& target) {
    return [descending = target.descending](const HeapEntry& left, const HeapEntry& right) {
        int order = compare(left.priority, right.priority);
        if (!order) return left.order > right.order;
        return descending ? order < 0 : order > 0;
    };
}

Value heap_builtin(const StandardCall& call, Value input) {
    if (call.name == "heap") {
        auto* target = call.vm.make<HeapObject>(call.flag("max"));
        if (call.bound.has("input")) {
            auto values = call.vm.iterable(call.name, input, call.span);
            target->entries.reserve(values.size());
            for (auto value : values) target->entries.push_back(heap_entry(call, *target, value, value));
            std::make_heap(target->entries.begin(), target->entries.end(), heap_order(*target));
        }
        return Value::object(target);
    }
    if (input.tag != Tag::Heap)
        call.fail(call.name + " expects a heap input (got " + type_name(input) + ")");
    auto* target = input.as<HeapObject>();
    auto& entries = target->entries;
    if (call.name == "heap_push") {
        auto value = call.value("value");
        entries.push_back(heap_entry(call, *target, value, call.value("priority", value)));
        std::push_heap(entries.begin(), entries.end(), heap_order(*target));
        return input;
    }
    if (entries.empty()) return call.value("default");
    Value result = entries.front().value;
    if (call.name == "heap_pop") {
        std::pop_heap(entries.begin(), entries.end(), heap_order(*target));
        entries.pop_back();
    }
    return result;
}

Value deque_builtin(const StandardCall& call, Value input) {
    if (call.name == "deque") {
        auto* target = call.vm.make<DequeObject>();
        if (call.bound.has("input")) {
            auto values = call.vm.iterable(call.name, input, call.span);
            target->items.assign(values.begin(), values.end());
        }
        return Value::object(target);
    }
    if (input.tag != Tag::Deque)
        call.fail(call.name + " expects a deque input (got " + type_name(input) + ")");
    auto& items = input.as<DequeObject>()->items;
    if (call.name == "deque_push") {
        if (call.flag("front")) items.push_front(call.value("value"));
        else items.push_back(call.value("value"));
        return input;
    }
    if (items.empty()) return call.value("default");
    bool front = call.flag("front", true);
    Value result = front ? items.front() : items.back();
    if (call.name == "deque_pop") {
        if (front) items.pop_front();
        else items.pop_back();
    }
    return result;
}

} // namespace

Value standard_builtin(const StandardCall& call) {
    auto input = call.value();
    const auto& name = call.name;
    if (name == "keys" || name == "values") {
        if (input.tag != Tag::Dict) call.fail(name + " expects a dictionary input (got " + type_name(input) + ")");
        const auto& entries = input.as<Mapping>()->entries;
        std::vector<Value> result;
        result.reserve(entries.size());
        for (auto [key, value] : entries) result.push_back(name == "keys" ? key : value);
        return call.vm.array(std::move(result));
    }
    if (name == "reverse") return reverse(call, input);
    if (name == "unique") return unique(call, input);
    if (name == "flatten") return flatten(call, input);
    if (name == "first" || name == "last") return endpoint(call, input);
    if (name == "prod") return prod(call, input);
    if (name == "round" || name == "ceil" || name == "floor" || name == "sqrt") return number_builtin(call, input);
    if (name == "pi") return Value::real(std::numbers::pi);
    if (name == "gcd") return gcd(call);
    if (name == "args") {
        std::vector<Value> result;
        result.reserve(call.vm.program_args.size());
        for (const auto& text : call.vm.program_args) {
            try {
                validate_utf8(text);
            } catch (const std::invalid_argument&) {
                call.fail("args contains text that is not valid UTF-8");
            }
            result.push_back(call.vm.string(text));
        }
        return call.vm.array(std::move(result));
    }
    if (name == "env") return read_environment(call);
    if (name == "exit") {
        Big code = call.integer("code", Value::integer(0));
        if (code < 0 || code > 255) call.fail("exit code must be from 0 through 255");
        throw ProgramExit{int(big_int64(code))};
    }
    if (name == "clock") {
        if (!call.vm.allow_clock) call.fail("clock access is disabled (enable --allow-clock)");
        return Value::real(std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count());
    }
    if (name == "random") return random(call);
    if (name.starts_with("heap")) return heap_builtin(call, input);
    if (name.starts_with("deque")) return deque_builtin(call, input);
    if (auto result = text_builtin(call)) return *result;
    return data_builtin(call);
}
}
