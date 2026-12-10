#include "frontend_ast.hpp"
#include "builtin_catalog.hpp"

namespace bang::front {
namespace {

enum class Type {
    Dynamic, Number, Boolean, String, None, Error, Array, Dict, Set, Frozen,
    Slice, Function, Builtin, Schema, Record
};

struct Fact {
    Type type = Type::Dynamic;
    std::optional<Value> scalar;
    std::optional<std::vector<Fact*>> items;
    std::map<std::string, Fact*> fields;
    Fact* schema = nullptr;
    Node* declaration = nullptr;
    std::string builtin;
    bool error_constructor = false;
};

using Scope = std::map<std::string, Fact*>;
using Scopes = std::vector<Scope>;

const char* describe(Type type) {
    switch (type) {
    case Type::Number: return "number";
    case Type::Boolean: return "boolean";
    case Type::String: return "string";
    case Type::None: return "none";
    case Type::Error: return "error";
    case Type::Array: return "array";
    case Type::Dict: return "dictionary";
    case Type::Set: return "set";
    case Type::Frozen: return "frozen set";
    case Type::Slice: return "slice";
    case Type::Function: return "function";
    case Type::Builtin: return "builtin function";
    case Type::Schema: return "record constructor";
    case Type::Record: return "record";
    default: return "value";
    }
}

bool numeric(Type type) { return type == Type::Number || type == Type::Boolean; }
bool iterable(Type type) {
    return type == Type::Array || type == Type::String || type == Type::Dict ||
           type == Type::Set || type == Type::Frozen;
}
bool unhashable(Type type) { return type == Type::Array || type == Type::Dict || type == Type::Set; }
bool immutable_fact(Type type) {
    return type == Type::Function || type == Type::Builtin || type == Type::Schema;
}
bool integer_option(const Fact* fact) {
    return fact->type == Type::Dynamic || (numeric(fact->type) && (!fact->scalar || fact->scalar->integral()));
}

class Checker {
    const AST& ast;
    const Json& builtin_specs = builtin_schema();
    VM literals;
    std::vector<std::unique_ptr<Fact>> arena;
    Fact* unknown = nullptr;
    Scopes scopes{1};
    Scope builtins;
    std::vector<std::unordered_set<std::string>> forward;
    int loop_depth = 0;
    int function_depth = 0;
    int edit_depth = 0;

    static Span at(Node* n) {
        if (n->kind == Kind::Expression && !n->span.row) return n->a->span;
        return n->span;
    }

    [[noreturn]] static void error(std::string msg, Span span) {
        throw SourceFailure("SemanticError", std::move(msg), span, 3);
    }

    Fact* make(Type t, std::optional<Value> value = {}) {
        auto ptr = std::make_unique<Fact>();
        auto* fact = ptr.get();
        fact->type = t;
        fact->scalar = value;
        arena.push_back(std::move(ptr));
        return fact;
    }

    Fact* array(std::vector<Fact*> items) {
        auto* result = make(Type::Array);
        result->items = std::move(items);
        return result;
    }

    Fact* lookup(const std::string& name) {
        for (auto it = scopes.rbegin(); it != scopes.rend(); ++it) {
            auto found = it->find(name);
            if (found != it->end()) return found->second;
        }
        if (function_depth) {
            for (auto it = forward.rbegin(); it != forward.rend(); ++it)
                if (it->contains(name)) return unknown;
        }
        auto found = builtins.find(name);
        return found == builtins.end() ? nullptr : function_depth ? unknown : found->second;
    }

    std::pair<Fact*, size_t> binding(const std::string& name) {
        for (size_t i = scopes.size(); i--;) {
            auto found = scopes[i].find(name);
            if (found != scopes[i].end()) {
                size_t dest = i == 0 && function_depth && !edit_depth ? scopes.size() - 1 : i;
                return {found->second, dest};
            }
        }
        return {lookup(name), scopes.size() - 1};
    }

    void bind(const std::string& name, Fact* fact) { scopes[binding(name).second][name] = fact; }

    Scopes copy_scopes(const Scopes& source) {
        Scopes result(source.size());
        std::unordered_map<Fact*, Fact*> copies;
        std::vector<std::pair<Fact*, Fact*>> work;
        auto copy = [&](Fact* fact) {
            if (fact == unknown || immutable_fact(fact->type)) return fact;
            auto [it, inserted] = copies.try_emplace(fact, nullptr);
            if (inserted) {
                it->second = make(fact->type);
                work.emplace_back(fact, it->second);
            }
            return it->second;
        };
        for (size_t i = 0; i < source.size(); ++i)
            for (auto& [name, fact] : source[i]) result[i][name] = copy(fact);
        for (size_t i = 0; i < work.size(); ++i) {
            auto [old, fresh] = work[i];
            *fresh = *old;
            if (fresh->items) for (auto*& item : *fresh->items) item = copy(item);
            for (auto& [_, field] : fresh->fields) field = copy(field);
        }
        return result;
    }

    std::vector<Fact*> visible() const {
        std::vector<Fact*> work;
        for (auto& scope : scopes) for (auto& [_, fact] : scope) work.push_back(fact);
        return work;
    }

    void invalidate(std::vector<Fact*> work) {
        std::unordered_set<Fact*> seen;
        while (!work.empty()) {
            auto* fact = work.back();
            work.pop_back();
            if (!seen.insert(fact).second) continue;
            if (fact->items) {
                work.insert(work.end(), fact->items->begin(), fact->items->end());
                fact->items.reset();
            }
            if (fact->type == Type::Record) {
                for (auto& [_, field] : fact->fields) {
                    work.push_back(field);
                    field = unknown;
                }
            }
        }
    }

    void invalidate_call() {
        invalidate(visible());
        for (auto& scope : scopes) for (auto& [_, fact] : scope) fact = unknown;
    }

    Fact* binary(std::string_view op, Fact* left, Fact* right, Span span) {
        Type a = left->type, b = right->type;
        if (a == Type::Dynamic || b == Type::Dynamic || op == "&&" || op == "||") return unknown;
        auto bad = [&]() {
            error("operator '" + std::string(op) + "' does not support " + describe(a) + " and " + describe(b), span);
        };
        bool arithmetic = op == "+" || op == "-" || op == "*" || op == "/" ||
                          op == "//" || op == "**" || op == "%";
        if (arithmetic && (a == Type::Array || b == Type::Array)) {
            if (a == b) {
                if (op != "+" && op != "-") error("two arrays support only '+' concatenation and '-' removal", span);
            } else {
                if (!numeric(a == Type::Array ? b : a)) bad();
                std::vector<Fact*> work{a == Type::Array ? left : right};
                std::unordered_set<Fact*> seen;
                while (!work.empty()) {
                    auto* fact = work.back();
                    work.pop_back();
                    if (!seen.insert(fact).second) continue;
                    if (fact->type == Type::Array) {
                        if (fact->items) work.insert(work.end(), fact->items->begin(), fact->items->end());
                    } else if (fact->type != Type::Dynamic && !numeric(fact->type)) {
                        error("array arithmetic requires numeric elements", span);
                    }
                }
            }
            return make(Type::Array);
        }
        if (op == "%") {
            if (!numeric(a) || !numeric(b)) error("modulo operands must be numbers", span);
            return make(Type::Number);
        }
        auto set = [](Type t) { return t == Type::Set || t == Type::Frozen; };
        if ((op == "+" || op == "-") && set(a) && set(b)) return make(a);
        if (op == "in") {
            if (!iterable(b) || (b == Type::String && a != b)) bad();
            return make(Type::Boolean);
        }
        if (!arithmetic) return make(Type::Boolean);
        if (numeric(a) && numeric(b)) return make(Type::Number);
        if (a == b) {
            if (a == Type::String && op == "/") return make(Type::Array);
            return iterable(a) ? make(a) : unknown;
        }
        if (op == "*" && ((a == Type::String && numeric(b)) || (numeric(a) && b == Type::String)))
            return make(Type::String);
        bad();
        return unknown;
    }

    Fact* field(Fact* base, const std::string& name, Span span) {
        if (base->type == Type::Dynamic) return unknown;
        if (base->type == Type::Error) {
            if (name == "line" || name == "column" || name == "end_column") return make(Type::Number);
            if (name == "kind" || name == "message" || name == "source" || name == "diagnostic")
                return make(Type::String);
            error("error has no field '" + name + "'", span);
        }
        if (base->type != Type::Record) {
            std::string note = base->type == Type::Dict ? "; use indexing for dictionary keys" : "";
            error("cannot access field '" + name + "' on " + describe(base->type) + note, span);
        }
        auto found = base->fields.find(name);
        if (found != base->fields.end()) return found->second;
        std::string fields;
        std::unordered_set<std::string> seen;
        for (auto& f : base->schema->declaration->labels) {
            if (!seen.insert(f).second) continue;
            if (seen.size() == 13) { fields += ", ..."; break; }
            if (!fields.empty()) fields += ", ";
            fields += f;
        }
        error("record has no field '" + name + "'; available fields: " + (fields.empty() ? "(none)" : fields), span);
    }

    static std::vector<size_t> positions(const Slice* slice, size_t length) {
        auto [start, stop, step] = slice_indices(slice, length);
        std::vector<size_t> result;
        for (int64_t i = start; step > 0 ? i < stop : i > stop;) {
            result.push_back(static_cast<size_t>(i));
            if ((step > 0 && i > INT64_MAX - step) || (step < 0 && i < INT64_MIN - step)) break;
            i += step;
        }
        return result;
    }

    size_t position(Value key, size_t length, Span span, std::string_view level) {
        Big value = as_big(key);
        if (value < 0) value += big_i64(int64_t(length));
        if (value < 0 || value >= big_i64(int64_t(length)))
            error("index " + diagnostic(key) + " out of bounds" + std::string(level) +
                  " (length " + std::to_string(length) + ")", span);
        return static_cast<size_t>(big_int64(value));
    }

    Fact* index(Fact* base, Fact* selector, Span span, size_t level) {
        auto t = base->type;
        auto suffix = " at level " + std::to_string(level);
        if (t == Type::Dynamic) return unknown;
        if (selector->type == Type::Slice) {
            if (t != Type::Array && t != Type::String)
                error("slicing requires an array or string" + suffix + " (got " + describe(t) + ")", span);
            if (!selector->scalar) return make(t);
            auto* slice = selector->scalar->as<Slice>();
            if (t == Type::Array && base->items) {
                std::vector<Fact*> items;
                for (auto p : positions(slice, base->items->size())) items.push_back((*base->items)[p]);
                return array(std::move(items));
            }
            if (t == Type::String && base->scalar) {
                auto* text = base->scalar->as<String>();
                auto& offsets = text->chars();
                std::string selected;
                for (auto p : positions(slice, offsets.size() - 1))
                    selected.append(text->text, offsets[p], offsets[p + 1] - offsets[p]);
                return make(t, literals.string(std::move(selected)));
            }
            return make(t);
        }
        if (t == Type::Dict) return unknown;
        if (t != Type::Array && t != Type::String)
            error("cannot index " + std::string(describe(t)) + suffix +
                  "; expected an array, string, or dictionary", span);
        if (!numeric(selector->type) && selector->type != Type::Dynamic)
            error(std::string(describe(t)) + " index" + suffix + " must be an integer (got " +
                  describe(selector->type) + ")", span);
        if (!selector->scalar || !(base->items || base->scalar)) return unknown;
        auto key = *selector->scalar;
        if (!key.integral())
            error(std::string(describe(t)) + " index" + suffix + " must be an integer (got " +
                  describe(selector->type) + " " + diagnostic(key) + ")", span);
        if (t == Type::Array) return (*base->items)[position(key, base->items->size(), span, suffix)];
        auto* text = base->scalar->as<String>();
        auto& offsets = text->chars();
        size_t p = position(key, offsets.size() - 1, span, suffix);
        return make(Type::String, literals.string(text->text.substr(offsets[p], offsets[p + 1] - offsets[p])));
    }

    struct Place {
        Fact* current;
        std::function<void(Fact*)> write;
    };

    Place place(Node* target, bool require_existing) {
        if (target->kind == Kind::Identifier) {
            auto [old, depth] = binding(target->text);
            if (require_existing && !old) error("variable not initialized", target->span);
            return {old ? old : unknown, [this, target, depth](Fact* value) {
                scopes[depth][target->text] = value;
            }};
        }
        Fact* base = expression(target->a);
        if (target->kind == Kind::Field) {
            for (size_t i = 0; i + 1 < target->labels.size(); ++i)
                base = field(base, target->labels[i], target->locations[i]);
            auto name = target->labels.back();
            return {field(base, name, target->locations.back()), [this, base, name](Fact* value) {
                if (base->type == Type::Record) base->fields[name] = value;
                else invalidate(visible());
            }};
        }
        size_t last = target->items.size() - 1;
        for (size_t i = 0; i < last; ++i)
            base = index(base, expression(target->items[i]), at(target->items[i]), i + 1);
        auto* selector = expression(target->items[last]);
        Span span = at(target->items[last]);
        return {index(base, selector, span, last + 1), [this, base, selector, span, last](Fact* value) {
            auto suffix = " at level " + std::to_string(last + 1);
            if (selector->type == Type::Slice) {
                if (base->type == Type::String)
                    error("slice assignment requires an array target; strings are immutable", span);
                if (value->type != Type::Array && value->type != Type::Dynamic)
                    error("slice assignment requires an array value (got " + std::string(describe(value->type)) + ")", span);
                if (base->type == Type::Dynamic) invalidate(visible());
                if (base->type != Type::Array) return;
                if (!base->items || !selector->scalar || !value->items) {
                    base->items.reset();
                    return;
                }
                auto* slice = selector->scalar->as<Slice>();
                auto [start, stop, step] = slice_indices(slice, base->items->size());
                auto replacement = *value->items;
                auto& items = *base->items;
                if (step == 1) {
                    auto first = items.begin() + start;
                    auto pos = items.erase(first, items.begin() + std::max(start, stop));
                    items.insert(pos, replacement.begin(), replacement.end());
                } else {
                    auto indexes = positions(slice, items.size());
                    if (indexes.size() != replacement.size())
                        error("extended slice assignment length mismatch" + suffix + " (expected " +
                              std::to_string(indexes.size()) + " values, got " +
                              std::to_string(replacement.size()) + ")", span);
                    for (size_t i = 0; i < indexes.size(); ++i) items[indexes[i]] = replacement[i];
                }
                return;
            }
            if (base->type == Type::Dynamic) invalidate(visible());
            else if (base->type == Type::Dict) base->items.reset();
            else if (base->type == Type::Array) {
                if (base->items && selector->scalar && selector->scalar->integral())
                    (*base->items)[position(*selector->scalar, base->items->size(), span, suffix)] = value;
                else base->items.reset();
            }
        }};
    }

    void assign(Node* target, std::string_view op, Span span, Fact* value) {
        target = unbox(target);
        if (target->kind == Kind::Array) {
            if (value->type != Type::Array && value->type != Type::Dynamic)
                error("multi-variable assignment requires an array", span);
            for (size_t i = 0; i < target->items.size(); ++i) {
                if (value->items && value->items->size() < target->items.size())
                    error("not enough values to unpack", span);
                assign(target->items[i], op, span, value->items ? (*value->items)[i] : unknown);
            }
            return;
        }
        auto destination = place(target, op != "=");
        destination.write(op == "=" ? value : binary(op.substr(0, op.size() - 1), destination.current, value, span));
    }

    Fact* function(Node* node, const std::string& name = {}) {
        auto* result = make(Type::Function);
        result->declaration = node;
        if (!name.empty()) bind(name, result);
        auto old = std::move(scopes);
        scopes.resize(old.size() + 1);
        std::unordered_set<std::string> parameters;
        for (auto& p : node->params) parameters.insert(p.name);
        if (!node->variadic.empty()) parameters.insert(node->variadic);
        for (size_t i = 0; i < old.size(); ++i)
            for (auto& [key, _] : old[i]) if (!parameters.contains(key)) scopes[i][key] = unknown;
        int loops = std::exchange(loop_depth, 0), edits = std::exchange(edit_depth, 0);
        ++function_depth;
        if (!node->variadic.empty()) scopes.back()[node->variadic] = unknown;
        for (auto& p : node->params) {
            if (p.value) expression(p.value);
            scopes.back()[p.name] = unknown;
        }
        block(node->body);
        --function_depth;
        scopes = std::move(old);
        loop_depth = loops;
        edit_depth = edits;
        return result;
    }

    static bool is_callable(Fact* fact) {
        return immutable_fact(fact->type) || fact->error_constructor;
    }

    Scope bind_call(Node* call, const std::vector<Fact*>& arguments,
                    const std::vector<Node::Parameter>& params, const std::string& variadic) {
        Scope supplied;
        size_t position = 0;
        for (size_t i = 0; i < arguments.size(); ++i) {
            std::string name = call->labels.empty() ? "" : call->labels[i];
            if (name.empty()) {
                if (!variadic.empty()) continue;
                if (position == params.size()) {
                    auto count = call->labels.empty() ? arguments.size() :
                        static_cast<size_t>(std::count(call->labels.begin(), call->labels.end(), ""));
                    error("too many positional arguments (expected at most " +
                          std::to_string(params.size()) + ", got " + std::to_string(count) + ")", call->span);
                }
                name = params[position++].name;
            } else if (std::none_of(params.begin(), params.end(), [&](auto& p) { return p.name == name; })) {
                std::string expected;
                for (size_t p = 0; p < std::min(params.size(), size_t(12)); ++p) {
                    if (p) expected += ", ";
                    expected += params[p].name;
                }
                if (expected.empty()) expected = "(none)";
                if (params.size() > 12) expected += ", ...";
                error("unknown argument '" + name + "'; declared parameters: " + expected, call->span);
            }
            if (!supplied.emplace(name, arguments[i]).second)
                error("multiple values for argument '" + name + "'", call->span);
        }
        for (auto& p : params) {
            if (p.value || supplied.contains(p.name)) continue;
            std::string hint;
            if (!variadic.empty())
                hint = "; '" + p.name + "' is a named option: use " + p.name +
                       "=...; positional arguments are collected in '" + variadic + "'";
            error("missing required argument '" + p.name + "'" + hint, call->span);
        }
        return supplied;
    }

    struct BuiltinArgs {
        Scope options;
        std::vector<Fact*> items;
        bool uncertain = false;
        Fact* get(const std::string& name) const {
            auto found = options.find(name);
            return found == options.end() ? nullptr : found->second;
        }
    };

    BuiltinArgs bind_builtin(Node* call, const std::string& name, const Json& spec,
                            const std::vector<Fact*>& arguments) {
        BuiltinArgs result;
        std::vector<std::string> parameters, options;
        for (auto& p : spec.at("parameters").array()) parameters.push_back(p.string());
        for (auto& p : spec.at("options").array()) options.push_back(p.string());
        std::vector<Fact*> positional;
        auto duplicate = [&](const std::string& key) {
            error(name + " received multiple values for '" + key + "'", call->span);
        };
        for (size_t i = 0; i < arguments.size(); ++i) {
            auto label = call->labels.empty() ? "" : call->labels[i];
            if (label.empty()) { positional.push_back(arguments[i]); continue; }
            auto original = label;
            for (auto& alias : spec.at("aliases").array())
                if (alias[0].string() == label) { label = alias[1].string(); break; }
            if (std::find(parameters.begin(), parameters.end(), label) == parameters.end() &&
                std::find(options.begin(), options.end(), label) == options.end()) {
                std::string allowed;
                for (auto* list : {&parameters, &options})
                    for (auto& key : *list) { if (!allowed.empty()) allowed += ", "; allowed += key; }
                error(name + " has no option '" + original + "'; allowed parameters: " + allowed, call->span);
            }
            if (!result.options.emplace(label, arguments[i]).second) duplicate(label);
        }
        if ((name == "map" || name == "filter" || name == "reduce") &&
            positional.size() >= 2 && !result.get("input")) {
            auto* first = positional[0];
            auto* second = positional[1];
            if (is_callable(first) && iterable(second->type)) std::swap(positional[0], positional[1]);
            else result.uncertain = (is_callable(first) || first->type == Type::Dynamic) &&
                                    (iterable(second->type) || second->type == Type::Dynamic);
        }
        if (spec.at("variadic").boolean()) {
            if (!positional.empty() && result.get("input")) duplicate("input");
            result.items = positional;
            if (positional.size() == 1) result.options["input"] = positional[0];
            if (positional.empty() && result.get("input")) result.items.push_back(result.get("input"));
        } else {
            if (name == "range" && positional.size() > 1) parameters = {"start", "input", "step"};
            if (positional.size() > parameters.size()) {
                if (name == "sum" || name == "set")
                    error(name + " expects one iterable input; put the values in an array", call->span);
                error(name + " received too many positional arguments (expected at most " +
                      std::to_string(parameters.size()) + ", got " + std::to_string(positional.size()) + ")", call->span);
            }
            for (size_t i = 0; i < positional.size(); ++i)
                if (!result.options.emplace(parameters[i], positional[i]).second) duplicate(parameters[i]);
        }
        for (auto& p : spec.at("required").array()) {
            auto key = p.string();
            if (!result.get(key) && !(key == "input" && !result.items.empty()))
                error(name + " is missing required argument '" + key + "'", call->span);
        }
        return result;
    }

    void check_dict(Node* call, const BuiltinArgs& bound) {
        auto fail = [&](std::string message) { error(std::move(message), call->span); };
        std::vector<Fact*> keys;
        auto items = bound.items;
        if (auto* values = bound.get("values")) {
            auto* key = items.size() == 1 ? items[0] : array(items);
            for (auto [role, fact] : {std::pair{"keys", key}, std::pair{"values", values}})
                if (!iterable(fact->type) && fact->type != Type::Dynamic)
                    fail("dict " + std::string(role) + " must be iterable (got " + describe(fact->type) + ")");
            if (key->type == Type::Array && values->type == Type::Array && key->items && values->items) {
                if (key->items->size() != values->items->size())
                    fail("dict keys/values length mismatch (" + std::to_string(key->items->size()) +
                         " and " + std::to_string(values->items->size()) + ")");
                keys = *key->items;
            }
        } else {
            if (items.size() == 1) {
                auto* fact = items[0];
                if (fact->type == Type::Dynamic || fact->type == Type::Dict) return;
                if (fact->type == Type::Set || fact->type == Type::Frozen) {
                    if (fact->items && (fact->items->size() % 2)) fail("dict requires a value for every key");
                    return;
                }
                if (fact->type != Type::Array) fail("dict needs key/value pairs, a mapping, or an array of pairs");
                if (!fact->items) return;
                items = *fact->items;
            }
            if (!items.empty() && std::all_of(items.begin(), items.end(), [](auto* x) { return x->type == Type::Array; })) {
                for (size_t i = 0; i < items.size(); ++i) {
                    if (!items[i]->items) return;
                    if (items[i]->items->size() != 2)
                        fail("dict pair " + std::to_string(i + 1) + " must contain exactly two values");
                    keys.push_back((*items[i]->items)[0]);
                }
            } else {
                if (items.size() % 2) fail("dict requires a value for every key");
                for (size_t i = 0; i < items.size(); i += 2) keys.push_back(items[i]);
            }
        }
        if (std::any_of(keys.begin(), keys.end(), [](auto* x) { return unhashable(x->type); }))
            fail("dict requires hashable elements or keys");
    }

    Fact* builtin(Node* call, const std::string& name, const std::vector<Fact*>& arguments) {
        const auto& spec = builtin_specs.at(name);
        auto bound = bind_builtin(call, name, spec, arguments);
        auto get = [&](const std::string& key) { return bound.get(key); };
        auto fail = [&](std::string message) { error(std::move(message), call->span); };
        auto* input = get("input");
        auto type = input ? input->type : Type::Dynamic;
        bool callback = false;
        for (auto& option : spec.at("booleans").array()) if (auto* fact = get(option.string())) {
            if (!integer_option(fact) || (fact->scalar &&
                !equal(*fact->scalar, Value::integer(0)) && !equal(*fact->scalar, Value::integer(1))))
                fail(name + " option '" + option.string() + "' must be true or false (1 or 0)");
        }
        for (auto& option : spec.at("callbacks").array()) if (auto* fact = get(option.string())) {
            callback = true;
            if (!bound.uncertain && !is_callable(fact) && fact->type != Type::Dynamic)
                fail(name + " option '" + option.string() + "' must be callable");
        }
        if (name == "apply" || name == "undo") { invalidate_call(); return unknown; }
        if (name == "compose" || name == "inverse" || name == "preview") return unknown;
        if (name == "changes" || name == "conflicts") return make(Type::Array);
        if (name == "abs") {
            if (!numeric(type) && type != Type::Dynamic) fail("abs expects a number");
            return make(Type::Number);
        }
        if (name == "append" || name == "extend" || name == "pop") {
            if (type != Type::Array && type != Type::Dynamic)
                fail(name + " expects an array input (got " + describe(type) + ")");
            if (name == "extend" && !iterable(get("values")->type) && get("values")->type != Type::Dynamic)
                fail("extend values must be iterable");
            if (name == "pop" && get("index") && !integer_option(get("index")))
                fail("pop index must be an integer");
            invalidate(type == Type::Dynamic ? visible() : std::vector<Fact*>{input});
            return name == "pop" || type == Type::Dynamic ? unknown : input;
        }
        const std::set<std::string_view> sequence_builtins{"enumerate", "any", "all", "array", "join", "counts",
            "group_by", "sum", "set", "len", "map", "filter", "reduce",
            "reverse", "unique", "first", "last", "prod", "heap", "deque"};
        if (sequence_builtins.contains(name) && !bound.uncertain && type != Type::Dynamic && !iterable(type))
            fail(name + " expects an iterable input (got " + describe(type) + ")");
        if ((name == "get" || name == "items" || name == "keys" || name == "values") &&
            type != Type::Dict && type != Type::Dynamic)
            fail(name + " expects a dictionary input (got " + describe(type) + ")");
        if (name == "flatten" && type != Type::Array && type != Type::Dynamic)
            fail("flatten expects an array input (got " + std::string(describe(type)) + ")");
        if (name == "enumerate" && get("start") && !integer_option(get("start")))
            fail("enumerate start must be an integer");
        if (name == "zip") {
            if (type != Type::Array && type != Type::Dynamic) fail("zip expects an array of iterable inputs");
            if (input && input->items) for (size_t i = 0; i < input->items->size(); ++i) {
                auto t = (*input->items)[i]->type;
                if (!iterable(t) && t != Type::Dynamic)
                    fail("zip input " + std::to_string(i + 1) + " must be iterable");
            }
        }
        if (name == "get" && unhashable(get("key")->type)) fail("get key must be hashable");
        if (name == "counts" && !get("key") && type == Type::Array && input->items &&
            std::any_of(input->items->begin(), input->items->end(), [](auto* x) { return unhashable(x->type); }))
            fail("counts keys must be hashable");
        if (name == "join" && type == Type::Array && input->items)
            for (size_t i = 0; i < input->items->size(); ++i) {
                auto t = (*input->items)[i]->type;
                if (t != Type::String && t != Type::Dynamic)
                    fail("join item " + std::to_string(i + 1) + " must be a string");
            }
        if (name == "float" && !numeric(type) && type != Type::String && type != Type::Dynamic)
            fail("float expects a number or numeric string");
        auto check_string = [&](const std::string& key) {
            auto* fact = get(key);
            if (fact && fact->type != Type::String && fact->type != Type::Dynamic)
                fail(name + " parameter '" + key + "' must be a string");
        };
        if (name == "join") check_string("sep");
        if (name == "assert") check_string("message");
        if (name == "read" || name == "write") check_string("input");
        if (name == "write") check_string("path");
        if (name == "strip" || name == "replace" || name == "lower" || name == "upper" ||
            name == "startswith" || name == "endswith" || name == "find" || name == "split" ||
            name == "parse_json" || name == "parse_csv" || name == "env") check_string("input");
        if (name == "strip") check_string("chars");
        if (name == "replace") { check_string("old"); check_string("new"); }
        if (name == "startswith") check_string("prefix");
        if (name == "endswith") check_string("suffix");
        if (name == "find") check_string("needle");
        if (name == "split" || name == "parse_csv" || name == "stringify_csv") check_string("sep");
        if (name == "print") for (auto key : {"sep", "end"}) {
            auto* fact = get(key);
            if (fact && fact->type != Type::String && fact->type != Type::Dynamic)
                fail("print options 'sep' and 'end' must be strings");
        }
        if (name == "input" && type != Type::String && type != Type::Dynamic)
            fail("input prompt must be a string (got " + std::string(describe(type)) + ")");
        if (name == "set" && !get("transform") && type == Type::Array && input->items &&
            std::any_of(input->items->begin(), input->items->end(), [](auto* x) { return unhashable(x->type); }))
            fail("set requires hashable elements or keys");
        if (name == "dict") check_dict(call, bound);
        if (name == "sort") if (auto* flag = get("in_place"); flag && (!flag->scalar || plain_truth(*flag->scalar))) {
            auto* target = bound.items.size() == 1 ? bound.items[0] : nullptr;
            if (flag->scalar && (!target || (target->type != Type::Array && target->type != Type::Dynamic)))
                fail("sort in_place=true requires one array input");
            if (target) invalidate({target});
        }
        if (name == "map" || name == "filter" || name == "reduce" || callback) invalidate_call();
        if (name == "print" || name == "assert") return make(Type::None);
        const auto& declared_result = spec.at("result").string();
        if (declared_result == "array") return make(Type::Array);
        if (declared_result == "string") return make(Type::String);
        if (declared_result == "boolean") return make(Type::Boolean);
        if (declared_result == "number") return make(Type::Number);
        if (declared_result == "none") return make(Type::None);
        if (name == "len" || name == "int" || name == "float" || name == "any" || name == "all" || name == "write")
            return make(Type::Number);
        if (name == "input" && get("eof") && get("eof")->type != Type::String) return unknown;
        if (name == "input" || name == "str" || name == "join") return make(Type::String);
        if (name == "map" || name == "filter" || name == "sort" || name == "range" ||
            name == "enumerate" || name == "zip" || name == "items" || name == "array") return make(Type::Array);
        if (name == "dict" || name == "counts" || name == "group_by") return make(Type::Dict);
        if (name == "read") {
            auto* flag = get("lines");
            return flag && !flag->scalar ? unknown : make(flag && plain_truth(*flag->scalar) ? Type::Array : Type::String);
        }
        if (name == "set") {
            auto* flag = get("frozen");
            if (flag && !flag->scalar) return unknown;
            auto* result = make(flag && plain_truth(*flag->scalar) ? Type::Frozen : Type::Set);
            if (!get("transform")) {
                std::optional<std::vector<Fact*>> items;
                if (!input) items.emplace();
                else if (input->items) items = input->items;
                else if (type == Type::String && input->scalar) {
                    auto* text = input->scalar->as<String>();
                    auto& offsets = text->chars();
                    items.emplace();
                    for (size_t i = 1; i < offsets.size(); ++i)
                        items->push_back(make(Type::String, literals.string(text->text.substr(offsets[i - 1], offsets[i] - offsets[i - 1]))));
                }
                if (items) {
                    std::unordered_set<Value, VHash, VEqual> seen;
                    std::vector<Fact*> unique;
                    bool known = true;
                    for (auto* fact : *items) {
                        Value value;
                        if (fact->type == Type::Error) value = Value::object(literals.error_literal);
                        else if (fact->type != Type::None) {
                            if (!fact->scalar || !hashable(*fact->scalar)) { known = false; break; }
                            value = *fact->scalar;
                        }
                        if (seen.insert(value).second) unique.push_back(fact);
                    }
                    if (known) result->items = std::move(unique);
                }
            }
            return result;
        }
        return unknown;
    }

    Fact* call(Node* node, Fact* callee, const std::vector<Fact*>& args) {
        auto type = callee->type;
        if (type == Type::Error) {
            if (!callee->error_constructor) error("only the error literal constructs error values", node->span);
            auto supplied = bind_call(node, args, {{"message", node, node->span}}, {});
            if (auto it = supplied.find("message"); it != supplied.end() &&
                it->second->type != Type::String && it->second->type != Type::Dynamic)
                error("error message must be a string", node->span);
            return make(Type::Error);
        }
        if (!node->labels.empty() && type != Type::Dynamic && type != Type::Function && type != Type::Builtin)
            error("named arguments require a function with declared parameters", node->span);
        if (type == Type::Function) {
            auto* fn = callee->declaration;
            if (fn->declared) bind_call(node, args, fn->params, fn->variadic);
            else if (!node->labels.empty()) error("variadic functions accept positional arguments only", node->span);
        }
        if (type == Type::Schema) {
            std::vector<std::string> fields;
            std::unordered_set<std::string> seen;
            for (auto& f : callee->declaration->labels) if (seen.insert(f).second) fields.push_back(f);
            if (args.size() > fields.size())
                error("too many constructor arguments (expected at most " + std::to_string(fields.size()) +
                      ", got " + std::to_string(args.size()) + ")", node->span);
            auto* record = make(Type::Record);
            record->schema = callee;
            for (size_t i = 0; i < fields.size(); ++i)
                record->fields[fields[i]] = i < args.size() ? args[i] : make(Type::None);
            return record;
        }
        if (type == Type::Builtin) return builtin(node, callee->builtin, args);
        if (type != Type::Dynamic && type != Type::Function)
            error("attempt to call a non-function (got " + std::string(describe(type)) + ")", node->span);
        invalidate_call();
        return unknown;
    }

    Fact* expression(Node* root) {
        enum class Step { Eval, Unary, Binary, Array, Slice, Index, Indexed, Field, Callee, Call, String };
        struct Task { Step step; Node* node; size_t count = 0; Fact* base = nullptr; };
        std::vector<Task> work{{Step::Eval, unbox(root)}};
        std::vector<Fact*> values;
        auto eval = [&](Node* n) { work.push_back({Step::Eval, unbox(n)}); };
        auto pop = [&]() { auto* result = values.back(); values.pop_back(); return result; };
        auto take = [&](size_t count) {
            std::vector<Fact*> result(values.end() - count, values.end());
            values.resize(values.size() - count);
            return result;
        };
        while (!work.empty()) {
            auto [step, n, count, base] = work.back();
            work.pop_back();
            switch (step) {
            case Step::Eval:
                switch (n->kind) {
                case Kind::Integer: values.push_back(make(Type::Number, literals.integer(big_parse(n->text)))); break;
                case Kind::Float: values.push_back(make(Type::Number, Value::real(std::strtod(n->text.c_str(), nullptr)))); break;
                case Kind::String: values.push_back(make(Type::String, literals.string(n->text))); break;
                case Kind::Boolean: values.push_back(make(Type::Boolean, Value::boolean(n->text == "true"))); break;
                case Kind::None: values.push_back(make(Type::None)); break;
                case Kind::Error: values.push_back(make(Type::Error)); values.back()->error_constructor = true; break;
                case Kind::Identifier: {
                    auto* value = lookup(n->text);
                    if (!value) error("variable not initialized '" + n->text + "'", n->span);
                    values.push_back(value);
                    break;
                }
                case Kind::Function: values.push_back(function(n)); break;
                case Kind::Unary: work.push_back({Step::Unary, n}); eval(n->a); break;
                case Kind::Binary: work.push_back({Step::Binary, n}); eval(n->b); eval(n->a); break;
                case Kind::Index: work.push_back({Step::Index, n}); eval(n->a); break;
                case Kind::Field: work.push_back({Step::Field, n}); eval(n->a); break;
                case Kind::Call: work.push_back({Step::Callee, n}); eval(n->a); break;
                case Kind::Array:
                case Kind::Slice:
                case Kind::Interpolation: {
                    size_t supplied = static_cast<size_t>(std::count_if(n->items.begin(), n->items.end(), [](auto* x) { return x; }));
                    auto after = n->kind == Kind::Array ? Step::Array : n->kind == Kind::Slice ? Step::Slice : Step::String;
                    work.push_back({after, n, supplied});
                    for (size_t i = n->items.size(); i--;) if (n->items[i]) eval(n->items[i]);
                    break;
                }
                default: error("invalid expression node", n->span);
                }
                break;
            case Step::Unary: {
                auto* right = pop();
                if (n->op == "!") values.push_back(make(Type::Boolean));
                else if (right->type == Type::Dynamic) values.push_back(unknown);
                else if (numeric(right->type)) values.push_back(make(Type::Number));
                else error("unary '" + n->op.substr(0, 1) + "' requires a number (got " + describe(right->type) + ")", n->span);
                break;
            }
            case Step::Binary: {
                auto* right = pop();
                auto* left = pop();
                values.push_back(binary(n->op, left, right, n->span));
                break;
            }
            case Step::Array: values.push_back(array(take(count))); break;
            case Step::String: values.resize(values.size() - count); values.push_back(make(Type::String)); break;
            case Step::Slice: {
                auto supplied = take(count);
                std::array<Value, 3> bounds{};
                unsigned mask = 0;
                bool known = true;
                constexpr const char* roles[]{"start", "stop", "step"};
                for (size_t i = 0, j = 0; i < 3; ++i) if (n->items[i]) {
                    auto* fact = supplied[j++];
                    if (!integer_option(fact))
                        error("slice " + std::string(roles[i]) + " must be an integer (got " + describe(fact->type) + ")", at(n->items[i]));
                    if (fact->scalar) {
                        mask |= 1u << i;
                        bounds[i] = *fact->scalar;
                    } else known = false;
                }
                if ((mask & 4) && !plain_truth(bounds[2])) error("slice step cannot be zero", at(n->items[2]));
                auto* fact = make(Type::Slice);
                if (known) fact->scalar = Value::object(literals.make<Slice>(bounds, uint8_t(mask)));
                values.push_back(fact);
                break;
            }
            case Step::Index: {
                auto* value = pop();
                if (count == n->items.size()) values.push_back(value);
                else {
                    work.push_back({Step::Indexed, n, count, value});
                    eval(n->items[count]);
                }
                break;
            }
            case Step::Indexed:
                values.push_back(index(base, pop(), at(n->items[count]), count + 1));
                work.push_back({Step::Index, n, count + 1});
                break;
            case Step::Field: {
                auto* value = pop();
                for (size_t i = 0; i < n->labels.size(); ++i) value = field(value, n->labels[i], n->locations[i]);
                values.push_back(value);
                break;
            }
            case Step::Callee:
                work.push_back({Step::Call, n, n->items.size(), pop()});
                for (size_t i = n->items.size(); i--;) eval(n->items[i]);
                break;
            case Step::Call: values.push_back(call(n, base, take(count))); break;
            }
        }
        return pop();
    }

    void widen(Node* loop) {
        std::vector<Node*> nodes{loop};
        std::set<std::string> written;
        auto target = [&](Node* n) {
            std::vector<Node*> todo{n};
            while (!todo.empty()) {
                auto* t = unbox(todo.back());
                todo.pop_back();
                if (t->kind == Kind::Identifier) written.insert(t->text);
                else if (t->kind == Kind::Array) todo.insert(todo.end(), t->items.begin(), t->items.end());
                else if (t->kind == Kind::Index || t->kind == Kind::Field) todo.push_back(t->a);
            }
        };
        while (!nodes.empty()) {
            auto* n = nodes.back();
            nodes.pop_back();
            if (n->kind == Kind::Assignment) target(n->a);
            else if (n->kind == Kind::Function || n->kind == Kind::Data) written.insert(n->text);
            else {
                if (n->kind == Kind::For) target(n->a);
                for (auto* body : {&n->body, &n->elifs, &n->elses})
                    nodes.insert(nodes.end(), body->begin(), body->end());
            }
        }
        for (auto& name : written) for (auto it = scopes.rbegin(); it != scopes.rend(); ++it) {
            auto found = it->find(name);
            if (found == it->end()) continue;
            invalidate({found->second});
            found->second = unknown;
            break;
        }
    }

    Scopes path(Node* n, bool loop = false) {
        auto old = std::move(scopes);
        scopes = copy_scopes(old);
        if (loop) {
            widen(n);
            if (n->kind == Kind::While) expression(n->a);
        }
        scopes.emplace_back();
        if (n->kind == Kind::For) assign(n->a, "=", n->span, unknown);
        block(n->body);
        scopes.pop_back();
        return std::exchange(scopes, std::move(old));
    }

    void merge(const std::vector<Scopes>& paths) {
        using Signature = std::vector<Fact*>;
        struct Binding { Fact** slot; Signature options; bool record; };
        std::vector<Binding> bindings;
        std::map<std::pair<size_t, Fact*>, Signature> owners;
        std::set<Signature> ambiguous;
        for (size_t d = 0; d < scopes.size(); ++d) for (auto& [key, before] : scopes[d]) {
            Signature options{before};
            for (auto& branch : paths) options.push_back(branch[d].at(key));
            bool record = before->type == Type::Record && std::all_of(options.begin(), options.end(), [&](Fact* f) {
                return f->type == Type::Record && f->schema == before->schema;
            });
            if (record) for (size_t i = 0; i < options.size(); ++i) {
                auto [owner, inserted] = owners.try_emplace({i, options[i]}, options);
                if (!inserted && owner->second != options) { ambiguous.insert(owner->second); ambiguous.insert(options); }
            }
            bindings.push_back({&before, std::move(options), record});
        }
        std::map<Signature, Fact*> records;
        for (auto& b : bindings) {
            auto* before = *b.slot;
            auto type = before->type;
            bool scalar = type == Type::None || iterable(type) || numeric(type);
            if (scalar && std::all_of(b.options.begin(), b.options.end(), [&](Fact* f) { return f->type == type; }))
                *b.slot = make(type);
            else if (immutable_fact(type) && std::all_of(b.options.begin(), b.options.end(), [&](Fact* f) { return f == before; }))
                continue;
            else if (b.record && !ambiguous.contains(b.options)) {
                auto [record, inserted] = records.try_emplace(b.options, nullptr);
                if (inserted) {
                    record->second = make(Type::Record);
                    record->second->schema = before->schema;
                    for (auto& [key, _] : before->fields) record->second->fields[key] = unknown;
                }
                *b.slot = record->second;
            } else *b.slot = unknown;
        }
    }

    void block(const std::vector<Node*>& statements) {
        auto& future = forward.emplace_back();
        for (auto* n : statements) {
            if (n->kind == Kind::Function) future.insert(n->text);
            else if (n->kind == Kind::Assignment && n->op == "=" && n->a->kind == Kind::Identifier &&
                     unbox(n->b)->kind == Kind::Function) future.insert(n->a->text);
        }
        // The edit checker can recover from a semantic error inside its block.
        struct PopForward { decltype(forward)& stack; ~PopForward() { stack.pop_back(); } } pop{forward};
        for (auto* n : statements) statement(n);
    }

    void statement(Node* n) {
        switch (n->kind) {
        case Kind::Assignment:
            if (n->op == "=" && n->a->kind == Kind::Identifier && unbox(n->b)->kind == Kind::Function) {
                function(unbox(n->b), n->a->text);
            } else if (n->op != "=" && n->a->kind != Kind::Array) {
                auto dest = place(n->a, true);
                auto* rhs = expression(n->b);
                dest.write(binary(n->op.substr(0, n->op.size() - 1), dest.current, rhs, n->span));
            } else assign(n->a, n->op, n->span, expression(n->b));
            break;
        case Kind::Function: function(n, n->text); break;
        case Kind::Data: {
            auto* schema = make(Type::Schema);
            schema->declaration = n;
            bind(n->text, schema);
            break;
        }
        case Kind::If: {
            auto old = std::move(scopes);
            scopes = copy_scopes(old);
            std::vector<Scopes> paths;
            auto branch = [&](Node* b) { expression(b->a); paths.push_back(path(b)); };
            branch(n);
            for (auto* b : n->elifs) branch(b);
            for (auto* b : n->elses) paths.push_back(path(b));
            paths.push_back(std::exchange(scopes, std::move(old)));
            merge(paths);
            break;
        }
        case Kind::For:
        case Kind::While:
            if (n->kind == Kind::For) expression(n->b);
            ++loop_depth;
            merge({path(n, true)});
            --loop_depth;
            break;
        case Kind::Break:
            if (!loop_depth) error("cannot break outside of loop scope", n->span);
            break;
        case Kind::Continue:
            if (!loop_depth) error("cannot continue outside of loop scope", n->span);
            break;
        case Kind::Return:
            if (!function_depth) error("cannot return outside of function scope", n->span);
            expression(n->a);
            break;
        case Kind::Edit: {
            auto old = std::move(scopes);
            scopes.resize(old.size() + 1);
            for (size_t i = 0; i < old.size(); ++i)
                for (auto& [key, _] : old[i]) scopes[i][key] = unknown;
            int loops = std::exchange(loop_depth, 0), functions = function_depth, edits = edit_depth++;
            try {
                for (auto* target : n->items) expression(target);
                block(n->body);
            } catch (const SourceFailure&) {
                // Staging converts language errors into edit values at runtime.
            }
            scopes = std::move(old);
            loop_depth = loops;
            function_depth = functions;
            edit_depth = edits;
            if (n->return_edit && !function_depth) error("'return edit' is only valid inside a function", n->span);
            if (n->a) assign(n->a, n->op, n->span, unknown);
            break;
        }
        default: expression(n);
        }
    }

public:
    explicit Checker(const AST& tree) : ast(tree) {
        unknown = make(Type::Dynamic);
        for (auto& [name, _] : builtin_specs.object()) {
            auto* fact = make(Type::Builtin);
            fact->builtin = name;
            builtins.emplace(name, fact);
        }
    }

    void check() { block(ast.roots); }
};
}

void analyze(const AST& tree) { Checker(tree).check(); }
}
