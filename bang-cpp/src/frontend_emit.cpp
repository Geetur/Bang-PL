#include "frontend_ast.hpp"
#include "builtin_catalog.hpp"

namespace bang::front {
namespace {

using Array = Json::Array;
using Object = Json::Object;

class Emitter {
    struct Loop {
        int start;
        int scope;
        std::vector<int> breaks;
    };
    struct Code {
        Array instructions;
        int scope = 0;
        std::vector<Loop> loops;
    };

    const AST& ast;
    Array names, constants, spans{{Array{1, 1, 2}}}, functions, calls, schemas, stages, slices;
    std::unordered_map<std::string, int> name_ids, constant_ids;
    std::map<std::array<int, 3>, int> span_ids{{{1, 1, 2}, 0}};
    Code current;

    int add(Array& table, Json item) {
        int index = static_cast<int>(table.size());
        table.push_back(std::move(item));
        return index;
    }

    int name(const std::string& text) {
        auto [it, inserted] = name_ids.try_emplace(text, static_cast<int>(names.size()));
        if (inserted) names.emplace_back(text);
        return it->second;
    }

    int constant(std::string kind, Json value) {
        auto key = kind + ':' + value.dump();
        auto [it, inserted] = constant_ids.try_emplace(key, static_cast<int>(constants.size()));
        if (inserted) constants.emplace_back(Array{std::move(kind), std::move(value)});
        return it->second;
    }

    int location(Span span) {
        if (!span.row) span = {};
        std::array key{span.row, span.start, span.end};
        auto [it, inserted] = span_ids.try_emplace(key, static_cast<int>(spans.size()));
        if (inserted) spans.emplace_back(Array{span.row, span.start, span.end});
        return it->second;
    }

    int offset() const { return static_cast<int>(current.instructions.size()); }

    int emit(Op op, int arg = 0, Span span = {}) {
        return add(current.instructions, Array{int(op), arg, location(span)});
    }

    void patch(int instruction) { current.instructions[instruction][1] = offset(); }

    void work(int amount, Span span) { emit(Op::TICK, amount, span); }

    Span at(Node* node) const {
        return node->kind == Kind::Expression && !node->span.row ? node->a->span : node->span;
    }

    int unit(const std::vector<Node*>& body, Node* fn = nullptr, std::string label = {}) {
        int index = add(functions, {});
        Array params;
        int variadic = -1;
        if (fn) {
            for (auto& p : fn->params) params.emplace_back(Array{name(p.name), p.value != nullptr});
            if (!fn->variadic.empty()) variadic = name(fn->variadic);
        }
        Code old = std::move(current);
        current = {};
        if (fn && std::any_of(fn->params.begin(), fn->params.end(), [](auto& p) { return p.value; })) {
            for (auto& p : fn->params) {
                emit(Op::HAS_ARGUMENT, name(p.name), p.span);
                if (p.value) {
                    int skip = emit(Op::SHORT_OR, 0, p.span);
                    expr(p.value);
                    emit(Op::INIT_PARAMETER, name(p.name), p.span);
                    patch(skip);
                }
                emit(Op::POP, 0, p.span);
            }
        }
        for (auto* stmt : body) statement(stmt);
        Span span = fn ? fn->span : Span{};
        emit(Op::CONST, constant("none", {}), span);
        emit(index == 0 ? Op::HALT : Op::RETURN, 0, span);
        functions[index] = Object{
            {"name", label.empty() ? Json{} : Json(label)},
            {"line", span.row},
            {"params", fn && fn->declared ? Json(std::move(params)) : Json{}},
            {"variadic", variadic},
            {"code", std::move(current.instructions)},
        };
        current = std::move(old);
        return index;
    }

    void function(Node* n, const std::string& binding) {
        const int index = unit(n->body, n, n->text.empty() ? binding : n->text);
        emit(Op::FUNCTION, index, n->span);
    }

    // These work units mirror the Python evaluator's expression tasks. The
    // loader moves them out of dispatch while retaining all staging boundaries.
    void expr(Node* expression, bool wrapper = false) {
        struct Task {
            Node* node;
            Op opcode = Op::COUNT;
            int arg = 0;
            Span span{};
            int entry = 0;
        };
        Node* root = unbox(expression);
        std::vector<Task> todo{{root, Op::COUNT, 0, {}, wrapper ? 3 : 1}};
        auto eval = [&](Node* n) { todo.push_back({unbox(n)}); };
        auto op = [&](Op code, int arg, Span loc) {
            todo.push_back({nullptr, code, arg, loc, 0});
        };
        while (!todo.empty()) {
            Task t = todo.back();
            todo.pop_back();
            if (!t.node) {
                if (t.opcode == Op::COUNT) patch(t.arg);
                else emit(t.opcode, t.arg, t.span);
                continue;
            }
            if (t.opcode == Op::SHORT_AND) {
                auto* logical = t.node;
                work(1, logical->span);
                int jump = emit(logical->op == "&&" ? Op::SHORT_AND : Op::SHORT_OR, 0, logical->span);
                op(Op::COUNT, jump, logical->span);
                eval(logical->b);
                continue;
            }
            auto* n = t.node;
            Span s = n->span;
            const bool leaf = n->kind <= Kind::Identifier;
            work(t.entry == 3 ? 3 : t.entry == 1 && !leaf ? 2 : 1, s);
            switch (n->kind) {
            case Kind::Integer: {
                auto start = n->text.find_first_not_of('0');
                std::string digits = start == std::string::npos ? "0" : n->text.substr(start);
                emit(Op::CONST, constant("int", std::move(digits)), s);
                break;
            }
            case Kind::Float:
                emit(Op::CONST, constant("float", std::strtod(n->text.c_str(), nullptr)), s);
                break;
            case Kind::String:
                emit(Op::CONST, constant("string", n->text), s);
                break;
            case Kind::Boolean:
                emit(Op::CONST, constant("int", n->text == "true" ? "1" : "0"), s);
                break;
            case Kind::None:
                emit(Op::CONST, constant("none", {}), s);
                break;
            case Kind::Error:
                emit(Op::CONST, constant("error", ""), s);
                break;
            case Kind::Identifier:
                emit(Op::LOAD, name(n->text), s);
                break;
            case Kind::Function:
                function(n, {});
                break;
            case Kind::Unary:
                op(Op::UNARY, name(n->op), s);
                op(Op::TICK, 1, s);
                eval(n->a);
                break;
            case Kind::Binary:
                if (n->op == "&&" || n->op == "||") {
                    // Use a task to emit the branch only after the left value is ready.
                    todo.push_back({n, Op::SHORT_AND});
                } else {
                    op(Op::BINARY, name(n->op), s);
                    op(Op::TICK, 1, s);
                    eval(n->b);
                    op(Op::OBSERVE_TRUTH, 0, s);
                    op(Op::TICK, 1, s);
                }
                eval(n->a);
                break;
            case Kind::Array:
                op(Op::ARRAY, static_cast<int>(n->items.size()), s);
                op(Op::TICK, 1, s);
                for (size_t i = n->items.size(); i--;) eval(n->items[i]);
                break;
            case Kind::Slice: {
                Array desc{0};
                int mask = 0;
                for (int i = 0; i < 3; ++i) {
                    if (n->items[i]) mask |= 1 << i;
                    desc.emplace_back(location(n->items[i] ? at(n->items[i]) : s));
                }
                desc[0] = mask;
                op(Op::SLICE, add(slices, std::move(desc)), s);
                op(Op::TICK, 1, s);
                for (size_t i = 3; i--;) if (n->items[i]) eval(n->items[i]);
                break;
            }
            case Kind::Index:
                op(Op::TICK, 1, s);
                for (size_t i = n->items.size(); i--;) {
                    op(Op::INDEX, static_cast<int>(i + 1), at(n->items[i]));
                    op(Op::TICK, 1, s);
                    eval(n->items[i]);
                    op(Op::TICK, 1, s);
                }
                eval(n->a);
                break;
            case Kind::Field:
                for (size_t i = n->labels.size(); i--;) op(Op::FIELD, name(n->labels[i]), n->locations[i]);
                op(Op::TICK, 1, s);
                eval(n->a);
                break;
            case Kind::Call: {
                Array labels;
                for (auto& label : n->labels) labels.emplace_back(label.empty() ? -1 : name(label));
                op(Op::CALL, add(calls, Array{static_cast<int>(n->items.size()), std::move(labels)}), s);
                op(Op::TICK, 1, s);
                for (size_t i = n->items.size(); i--;) eval(n->items[i]);
                op(Op::TICK, 1, s);
                eval(n->a);
                break;
            }
            case Kind::Interpolation:
                emit(Op::CONST, constant("string", ""), s);
                op(Op::TICK, 1, s);
                for (size_t i = n->items.size(); i--;) {
                    op(Op::CONCAT, 0, s);
                    if (auto* item = n->items[i]) {
                        op(Op::FORMAT, 0, at(item));
                        op(Op::TICK, 1, s);
                        eval(item);
                    } else op(Op::CONST, constant("string", n->labels[i]), s);
                    op(Op::TICK, 1, s);
                }
                break;
            default:
                throw std::logic_error("invalid expression in native compiler");
            }

        }
    }

    void place(Node* node) {
        auto* target = unbox(node);
        if (target->kind == Kind::Identifier) {
            emit(Op::PLACE_NAME, name(target->text), target->span);
        } else if (target->kind == Kind::Index) {
            expr(target->a);
            for (size_t i = 0; i < target->items.size(); ++i) {
                expr(target->items[i]);
                auto code = i + 1 == target->items.size() ? Op::PLACE_INDEX : Op::INDEX;
                emit(code, static_cast<int>(i + 1), at(target->items[i]));
            }
        } else {
            expr(target->a);
            for (size_t i = 0; i < target->labels.size(); ++i) {
                auto code = i + 1 == target->labels.size() ? Op::PLACE_FIELD : Op::FIELD;
                emit(code, name(target->labels[i]), target->locations[i]);
            }
        }
    }

    void store(Node* node, std::string_view op, Span span) {
        auto* target = unbox(node);
        if (target->kind == Kind::Array) {
            emit(Op::UNPACK, static_cast<int>(target->items.size()), span);
            for (size_t i = 0; i < target->items.size(); ++i) {
                emit(Op::DUP, 0, target->span);
                emit(Op::CONST, constant("int", std::to_string(i)), target->span);
                emit(Op::INDEX, 1, target->span);
                store(target->items[i], op, span);
            }
            emit(Op::POP, 0, target->span);
        } else if (target->kind == Kind::Identifier && op == "=") {
            emit(Op::STORE, name(target->text), target->span);
        } else {
            place(target);
            if (op != "=") {
                emit(Op::READ_PLACE, 1, target->span);
                emit(Op::BINARY, name(std::string(op.substr(0, op.size() - 1))), span);
            }
            emit(Op::WRITE_PLACE, 0, target->span);
        }
    }

    void scoped(const std::vector<Node*>& body, Span span) {
        emit(Op::ENTER, 0, span);
        ++current.scope;
        for (auto* n : body) statement(n);
        --current.scope;
        emit(Op::LEAVE, 0, span);
    }

    void stage(Node* n) {
        int desc = add(stages, Object{{"end", 0}, {"roots", static_cast<int>(n->items.size())}});
        emit(Op::STAGE_BEGIN, desc, n->span);
        for (auto* root : n->items) {
            auto* value = unbox(root);
            if (value->kind == Kind::Identifier) emit(Op::STAGE_ROOT, name(value->text) + 1, value->span);
            else {
                expr(root);
                emit(Op::STAGE_ROOT, 0, value->span);
            }
        }
        emit(Op::STAGE_GRANT, 0, n->span);
        auto loops = std::move(current.loops);
        current.loops.clear();
        ++current.scope;
        for (auto* stmt : n->body) statement(stmt);
        --current.scope;
        current.loops = std::move(loops);
        emit(Op::STAGE_END, 0, n->span);
        stages[desc].at("end") = offset();
    }

    static const char* statement_name(Kind kind) {
        switch (kind) {
        case Kind::Function: return "FunctionNode";
        case Kind::Assignment: return "AssignmentNode";
        case Kind::If: return "IFNode";
        case Kind::For: return "ForNode";
        case Kind::While: return "WhileNode";
        case Kind::Break: return "BreakNode";
        case Kind::Continue: return "ContinueNode";
        case Kind::Return: return "ReturnNode";
        case Kind::Data: return "DataClassNode";
        case Kind::Edit: return "EditNode";
        default: return "ExpressionNode";
        }
    }

    void statement(Node* n) {
        Span s = at(n);
        emit(Op::TRACE, name(statement_name(n->kind)), s);
        work(1, s);
        switch (n->kind) {
        case Kind::Assignment:
            if (n->op != "=" && n->a->kind != Kind::Array) {
                place(n->a);
                emit(Op::READ_PLACE, 0, n->a->span);
                expr(n->b);
                emit(Op::BINARY, name(n->op.substr(0, n->op.size() - 1)), s);
                emit(Op::WRITE_PLACE, 0, s);
            } else {
                auto* rhs = unbox(n->b);
                if (n->op == "=" && n->a->kind == Kind::Identifier && rhs->kind == Kind::Function)
                    function(rhs, n->a->text);
                else expr(rhs);
                store(n->a, n->op, s);
            }
            break;
        case Kind::Function:
            function(n, {});
            emit(Op::STORE, name(n->text), s);
            break;
        case Kind::Data: {
            std::unordered_set<std::string> seen;
            Array fields;
            for (auto& f : n->labels) if (seen.insert(f).second) fields.emplace_back(f);
            emit(Op::SCHEMA, add(schemas, Array{n->text, std::move(fields)}), s);
            emit(Op::STORE, name(n->text), s);
            break;
        }
        case Kind::If: {
            std::vector<int> ends;
            auto branch = [&](Node* b) {
                expr(b->a);
                int skip = emit(Op::FALSE_JUMP, 0, s);
                scoped(b->body, s);
                ends.push_back(emit(Op::JUMP, 0, s));
                patch(skip);
            };
            branch(n);
            for (auto* b : n->elifs) branch(b);
            for (auto* b : n->elses) scoped(b->body, s);
            for (auto jump : ends) patch(jump);
            break;
        }
        case Kind::While:
        case Kind::For: {
            bool iterates = n->kind == Kind::For;
            if (iterates) {
                expr(n->b);
                emit(Op::ITER_BEGIN, 0, s);
            }
            emit(Op::ENTER, 0, s);
            ++current.scope;
            int start = offset(), done;
            if (iterates) {
                done = emit(Op::ITER_NEXT, 0, s);
                store(n->a, "=", n->a->span);
            } else {
                expr(n->a);
                done = emit(Op::FALSE_JUMP, 0, s);
            }
            current.loops.push_back({start, current.scope, {}});
            for (auto* stmt : n->body) statement(stmt);
            emit(Op::JUMP, start, s);
            patch(done);
            for (auto jump : current.loops.back().breaks) patch(jump);
            current.loops.pop_back();
            emit(Op::LEAVE, 0, s);
            --current.scope;
            if (iterates) emit(Op::ITER_END, 0, s);
            break;
        }
        case Kind::Break:
        case Kind::Continue: {
            bool is_break = n->kind == Kind::Break;
            if (current.loops.empty()) emit(Op::ESCAPE, is_break ? 0 : 1, s);
            else {
                auto& loop = current.loops.back();
                for (int i = loop.scope; i < current.scope; ++i) emit(Op::LEAVE, 0, s);
                if (is_break) loop.breaks.push_back(emit(Op::JUMP, 0, s));
                else emit(Op::JUMP, loop.start, s);
            }
            break;
        }
        case Kind::Return:
            emit(Op::RETURN_CHECK, 0, s);
            expr(n->a);
            emit(Op::RETURN, 0, s);
            break;
        case Kind::Edit:
            stage(n);
            if (n->a) store(n->a, n->op, s);
            else if (n->return_edit) {
                emit(Op::RETURN_CHECK, 1, s);
                emit(Op::RETURN, 0, s);
            } else emit(Op::POP, 0, s);
            break;
        default:
            expr(n, n->kind == Kind::Expression);
            emit(Op::POP, 0, s);
        }
    }

public:
    explicit Emitter(const AST& tree) : ast(tree) {}
    Json compile() {
        unit(ast.roots, nullptr, "<program>");
        return Object{{"format", 1}, {"source", ast.source},
            {"names", std::move(names)}, {"constants", std::move(constants)},
            {"spans", std::move(spans)}, {"functions", std::move(functions)},
            {"calls", std::move(calls)}, {"schemas", std::move(schemas)},
            {"stages", std::move(stages)}, {"slices", std::move(slices)},
            {"builtins", builtin_binding_schema()}};
    }
};
}

Json emit_module(const AST& ast) { return Emitter(ast).compile(); }
}
