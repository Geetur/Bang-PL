#include "edits.hpp"
#include "numeric.hpp"
#include "builtin_catalog.hpp"
#include <cstring>
#include <iomanip>

namespace bang {
    VM::VM() {
        error_literal = make<Error>("error", "", Span{0, 0, 0});
        error_literal->constructor = true;
    }
    VM::~VM() = default;
    void VM::load(const std::filesystem::path&path) {
        std::ifstream input(path, std::ios::binary);
        if (!input)throw std::runtime_error("cannot open bytecode module");
        std::array<char, 16>header{};
        input.read(header.data(), header.size());
        if (input.gcount() != 16 || std::memcmp(header.data(), "BANGBC01", 8))throw std::runtime_error("invalid bytecode magic/version");
        uint64_t size = 0;
        for (unsigned i = 0; i<8; ++i)size |= uint64_t(uint8_t(header[8+i]))<<(8*i);
        if (size>256ull*1024*1024)throw std::runtime_error("bytecode module exceeds loader size limit");
        std::string bytes(size, '\0');
        input.read(bytes.data(), std::streamsize(size));
        if (uint64_t(input.gcount()) != size || input.peek() != EOF)throw std::runtime_error("truncated or trailing bytecode data");
        load(Json::parse(bytes));
    }
    void VM::load(const Json& root) {
        if (root.at("format").integer() != 1)throw std::runtime_error("unsupported bytecode format");
        module.source = root.at("source").string();
        validate_utf8(module.source);
        for (auto&n:root.at("names").array()) {
            auto name = n.string();
            validate_utf8(name);
            if (module.name_ids.contains(name))throw std::runtime_error("duplicate module symbol");
            module.name_ids.emplace(name, int(module.names.size()));
            module.names.push_back(name);
            module.name_values.push_back(string(name));
        }
        for (auto&c:root.at("constants").array()) {
            if (c.array().size() != 2)throw std::runtime_error("invalid constant descriptor");
            auto&kind = c[0].string();
            Value value;
            if (kind == "none") {
                if (!c[1].null())throw std::runtime_error("invalid none constant");
            }
            else if (kind == "error")value = Value::object(error_literal);
            else if (kind == "int") {
                auto&s = c[1].string();
                size_t begin = !s.empty() && s[0] == '-';
                if (s.size() <= begin || s.size()-begin>4300 || !std::all_of(s.begin()+begin, s.end(), [](char c) {
                    return c >= '0' && c <= '9';
                }))throw std::runtime_error("invalid integer constant");
                value = integer(big_parse(s));
            }
            else if (kind == "float")value = Value::real(c[1].number());
            else if (kind == "string") {
                validate_utf8(c[1].string());
                value = string(c[1].string());
            }
            else throw std::runtime_error("unknown constant kind");
            module.constants.push_back(value);
        }
        for (auto&s:root.at("spans").array()) {
            if (s.array().size() != 3)throw std::runtime_error("invalid source span");
            Span span{s[0].integer(), s[1].integer(), s[2].integer()};
            if (span.row<1 || size_t(span.row)>module.source.size()+1 || span.start<1 || span.end<span.start || size_t(span.end)>module.source.size()+2)throw std::runtime_error("invalid source coordinates");
            module.spans.push_back(span);
        }
        for (auto&u:root.at("functions").array()) {
            Unit unit;
            unit.name = u.at("name").null()?"":u.at("name").string();
            unit.line = u.at("line").integer();
            unit.variadic = u.at("variadic").integer();
            unit.declared = !u.at("params").null();
            if (unit.declared)for (auto&p:u.at("params").array()) {
                if (p.array().size() != 2)throw std::runtime_error("invalid parameter descriptor");
                unit.params.emplace_back(p[0].integer(), p[1].boolean());
            }
            for (auto&v:u.at("code").array()) {
                if (v.array().size() != 3)throw std::runtime_error("invalid instruction descriptor");
                int op = v[0].integer(), arg = v[1].integer(), span = v[2].integer();
                if (op<0 || op >= int(Op::COUNT) || arg<0 || span<0)throw std::runtime_error("invalid instruction operand");
                unit.code.push_back({Op(op), 0, 0, uint32_t(arg)});
                unit.spans.push_back(uint32_t(span));
            }
            module.units.push_back(std::move(unit));
        }
        for (auto&c:root.at("calls").array()) {
            if (c.array().size() != 2)throw std::runtime_error("invalid call descriptor");
            CallSite site{c[0].integer(),{}};
            for (auto&v:c[1].array())site.labels.push_back(v.integer());
            module.calls.push_back(std::move(site));
        }
        for (auto&s:root.at("schemas").array()) {
            std::vector<std::string>fields;
            for (auto&f:s[1].array())fields.push_back(f.string());
            module.schemas.push_back(make<Schema>(s[0].string(), std::move(fields)));
        }
        for (auto&s:root.at("stages").array())module.stages.push_back({s.at("end").integer(), s.at("roots").integer()});
        for (auto&d:root.at("slices").array()) {
            if (d.array().size() != 4)throw std::runtime_error("invalid slice descriptor");
            std::array<int, 4>parts;
            for (size_t i = 0; i<4; ++i)parts[i] = d[i].integer();
            if (parts[0]<0 || parts[0]>7)throw std::runtime_error("invalid slice mask");
            for (size_t i = 1; i<4; ++i)if (parts[i]<0 || size_t(parts[i]) >= module.spans.size())throw std::runtime_error("invalid slice span");
            module.slices.push_back(parts);
        }
        const auto& bindings = builtin_binding_schema().object();
        for (const auto& [name, signature] : root.at("builtins").object()) {
            auto supported = bindings.find(name);
            if (supported == bindings.end() || signature != supported->second)
                throw std::runtime_error("module builtin signatures differ from this VM");
            auto symbol = module.name_ids.find(name);
            if (symbol == module.name_ids.end()) continue;
            const auto& spec = builtin_signatures().at(name);
            Value v = Value::object(make<Builtin>(spec, name));
            builtin_values.push_back(v);
            builtin_by_name.emplace(symbol->second, v);
        }
        verify();
        optimize();
    }
    void VM::verify() {
        if (module.units.empty() || module.spans.empty())throw std::runtime_error("module has no entry point/source map");
        auto name_ok = [&](int n) {
            return n >= 0 && size_t(n)<module.names.size();
        };
        for (auto&c:module.calls) {
            if (c.count<0 || c.count>1000000 || (!c.labels.empty() && c.labels.size() != size_t(c.count)))throw std::runtime_error("invalid argument descriptor");
            for (auto n:c.labels)if (n != -1 && !name_ok(n))throw std::runtime_error("invalid argument name");
        }
        std::vector<bool> stage_used(module.stages.size());
        for (size_t function = 0; function<module.units.size(); ++function) {
            auto& u = module.units[function];
            if (u.code.empty() || u.code.size()>16000000)throw std::runtime_error("invalid function code size");
            if (u.variadic != -1 && !name_ok(u.variadic))throw std::runtime_error("invalid variadic parameter");
            std::set<int>params;
            for (auto[n, _]:u.params)if (!name_ok(n) || !params.insert(n).second)throw std::runtime_error("invalid parameter name");
            if ((function == 0 && (!u.params.empty() || u.declared || u.variadic != -1)) || (function != 0 && !u.declared && u.variadic<0) || params.contains(u.variadic))
            throw std::runtime_error("invalid function signature");
            struct Region {
                int id = -1, roots = 0;
                bool granted = false;
                bool operator == (const Region&)const = default;
            };
            std::vector<Region> regions(u.code.size());
            std::vector<Region> open;
            for (size_t p = 0; p<u.code.size(); ++p) {
                auto i = u.code[p];
                auto a = i.arg;
                if (!open.empty())regions[p] = open.back();
                if (u.spans[p] >= module.spans.size())throw std::runtime_error("invalid instruction source span");
                switch (i.op) {
                    case Op::LOAD:case Op::STORE:case Op::UNARY:case Op::BINARY:case Op::PLACE_NAME:case Op::FIELD:case Op::PLACE_FIELD:case Op::HAS_ARGUMENT:case Op::INIT_PARAMETER:case Op::TRACE:if (!name_ok(int(a)))throw std::runtime_error("invalid name operand");
                    break;
                    case Op::CONST:if (a >= module.constants.size())throw std::runtime_error("invalid constant operand");
                    break;
                    case Op::FUNCTION:if (!a || a >= module.units.size())throw std::runtime_error("invalid function operand");
                    break;
                    case Op::SCHEMA:if (a >= module.schemas.size())throw std::runtime_error("invalid schema operand");
                    break;
                    case Op::CALL:if (a >= module.calls.size())throw std::runtime_error("invalid call operand");
                    break;
                    case Op::JUMP:case Op::FALSE_JUMP:case Op::SHORT_AND:case Op::SHORT_OR:case Op::ITER_NEXT:if (a >= u.code.size())throw std::runtime_error("invalid branch target");
                    break;
                    case Op::STAGE_BEGIN:
                    if (a >= module.stages.size() || stage_used[a] || module.stages[a].roots <= 0 || module.stages[a].end <= int(p) || size_t(module.stages[a].end) >= u.code.size())
                    throw std::runtime_error("invalid edit region");
                    stage_used[a] = true;
                    open.push_back({int(a), 0, false});
                    break;
                    case Op::STAGE_ROOT:
                    if (open.empty() || open.back().granted || (a && a-1 >= module.names.size()))
                    throw std::runtime_error("invalid edit root");
                    ++open.back().roots;
                    break;
                    case Op::STAGE_GRANT:
                    if (open.empty() || open.back().granted || open.back().roots != module.stages[open.back().id].roots)
                    throw std::runtime_error("invalid edit grant");
                    open.back().granted = true;
                    break;
                    case Op::STAGE_END:
                    if (open.empty() || !open.back().granted || module.stages[open.back().id].end != int(p+1))
                    throw std::runtime_error("invalid edit completion");
                    open.pop_back();
                    break;
                    case Op::HALT:
                    if (function || !open.empty())throw std::runtime_error("halt outside program entry");
                    break;
                    case Op::SLICE:if (a >= module.slices.size())throw std::runtime_error("invalid slice descriptor");
                    break;
                    case Op::INDEX:case Op::PLACE_INDEX:if (!a)throw std::runtime_error("invalid indexing level");
                    break;
                    default:break;
                }
            }
            if (!open.empty())throw std::runtime_error("unterminated edit region");
            for (size_t p = 0; p<u.code.size(); ++p) {
                auto in = u.code[p];
                switch (in.op) {
                    case Op::JUMP:case Op::FALSE_JUMP:case Op::SHORT_AND:case Op::SHORT_OR:case Op::ITER_NEXT:
                    if (regions[p] != regions[in.arg])throw std::runtime_error("branch crosses an edit region boundary");
                    break;
                    case Op::HAS_ARGUMENT:case Op::INIT_PARAMETER:
                    if (!params.contains(int(in.arg)))throw std::runtime_error("unknown parameter slot");
                    break;
                    default:break;
                }
            }
            // Stack effects are checked over the control-flow graph, including asymmetric edges.
            struct State {
                int stack, scopes, places, iters;
                bool operator == (const State&)const = default;
            };
            std::vector<std::optional<State>>states(u.code.size());
            std::vector<size_t>todo{0};
            states[0] = State{0, 0, 0, 0};
            auto next = [&](size_t p, State s) {
                if (s.stack<0 || s.scopes<0 || s.places<0 || s.iters<0 || s.stack>1000000 || s.scopes>1000000 || s.places>1000000 || s.iters>1000000)throw std::runtime_error("invalid bytecode stack/scope state");
                if (p >= u.code.size())throw std::runtime_error("bytecode falls outside function");
                u.max_stack=std::max(u.max_stack, size_t(s.stack));
                if (states[p]) {
                    if (!(*states[p] == s))throw std::runtime_error("inconsistent bytecode control-flow stack");
                } else {
                    states[p] = s;
                    todo.push_back(p);
                }
            };
            while (!todo.empty()) {
                size_t p = todo.back();
                todo.pop_back();
                State s = *states[p];
                auto i = u.code[p];
                int a = int(i.arg);
                bool terminal = false;
                auto need = [&](int n) {
                    if (s.stack<n)throw std::runtime_error("bytecode value-stack underflow");
                };
                switch (i.op) {
                    case Op::CONST:case Op::LOAD:case Op::FUNCTION:case Op::SCHEMA:case Op::HAS_ARGUMENT:++s.stack;
                    break;
                    case Op::POP:case Op::STORE:need(1);
                    --s.stack;
                    break;
                    case Op::DUP:need(1);
                    ++s.stack;
                    break;
                    case Op::UNARY:case Op::FORMAT:case Op::FIELD:case Op::INIT_PARAMETER:case Op::OBSERVE_TRUTH:need(1);
                    break;
                    case Op::BINARY:case Op::INDEX:case Op::CONCAT:need(2);
                    --s.stack;
                    break;
                    case Op::ARRAY:need(a);
                    s.stack += 1-a;
                    break;
                    case Op::SLICE: {
                        int count = std::popcount(unsigned(module.slices[i.arg][0]));
                        need(count);
                        s.stack += 1-count;
                        break;
                    }
                    case Op::ENTER:++s.scopes;
                    break;
                    case Op::LEAVE:--s.scopes;
                    break;
                    case Op::PLACE_NAME:++s.places;
                    break;
                    case Op::PLACE_INDEX:need(2);
                    s.stack -= 2;
                    ++s.places;
                    break;
                    case Op::PLACE_FIELD:need(1);
                    --s.stack;
                    ++s.places;
                    break;
                    case Op::READ_PLACE:if (!s.places)throw std::runtime_error("bytecode place-stack underflow");
                    if (a)need(1);
                    ++s.stack;
                    break;
                    case Op::WRITE_PLACE:need(1);
                    --s.stack;
                    --s.places;
                    break;
                    case Op::UNPACK:need(1);
                    break;
                    case Op::CALL:need(module.calls[a].count+1);
                    s.stack -= module.calls[a].count;
                    break;
                    case Op::RETURN:case Op::HALT:need(1);
                    terminal = true;
                    break;
                    case Op::ESCAPE:terminal = true;
                    break;
                    case Op::JUMP:next(a, s);
                    terminal = true;
                    break;
                    case Op::FALSE_JUMP:need(1);
                    --s.stack;
                    next(a, s);
                    break;
                    case Op::SHORT_AND:case Op::SHORT_OR:need(1);
                    next(a, s);
                    --s.stack;
                    break;
                    case Op::ITER_BEGIN:need(1);
                    --s.stack;
                    ++s.iters;
                    break;
                    case Op::ITER_NEXT:if (!s.iters)throw std::runtime_error("bytecode iterator underflow");
                    next(a, s);
                    ++s.stack;
                    break;
                    case Op::ITER_END:--s.iters;
                    break;
                    case Op::STAGE_BEGIN: {
                        auto failure = s;
                        ++failure.stack;
                        next(module.stages[a].end, failure);
                        break;
                    }
                    case Op::STAGE_ROOT:if (!a) {
                        need(1);
                        --s.stack;
                    }
                    break;
                    case Op::STAGE_END:++s.stack;
                    break;
                    default:break;
                }
                if (!terminal)next(p+1, s);
            }
        }
    }
    // Remove evaluator bookkeeping from the dispatch stream. Preserve labels as
    // boundaries so a jump never pays work belonging to an untaken predecessor.
    void VM::optimize() {
        for (auto&u:module.units) {
            auto code = std::move(u.code);
            auto spans = std::move(u.spans);
            std::unordered_set<size_t>targets;
            for (auto in:code) {
                if (in.op == Op::JUMP || in.op == Op::FALSE_JUMP || in.op == Op::SHORT_AND || in.op == Op::SHORT_OR || in.op == Op::ITER_NEXT)targets.insert(in.arg);
                if (in.op == Op::STAGE_BEGIN)targets.insert(size_t(module.stages[in.arg].end));
            }
            std::vector<uint32_t>mapping(code.size());
            uint32_t work = 0, location = 0;
            uint8_t effects = 0;
            auto flush = [&]() {
                if (work || effects) {
                    u.code.push_back({Op::TICK, effects, 0, 0});
                    u.spans.push_back(location);
                    u.work.push_back(work);
                    work = 0;
                    effects = 0;
                }
            };
            auto local = [&](uint32_t n) {
                return int(n) == u.variadic || std::any_of(u.params.begin(), u.params.end(), [&](auto p) {
                    return p.first == int(n);
                });
            };
            for (size_t p = 0; p<code.size(); ++p) {
                if (targets.contains(p))flush();
                mapping[p] = uint32_t(u.code.size());
                auto in = code[p];
                location = spans[p];
                if (in.op == Op::TICK) {
                    if (in.arg>UINT32_MAX-work)throw std::runtime_error("excessive edit work metadata");
                    work += in.arg;
                    continue;
                }
                if (in.op == Op::OBSERVE_TRUTH) {
                    effects |= ObserveTruth;
                    continue;
                }
                if (in.op == Op::TRACE && !trace_enabled)continue;
                in.flags = effects;
                if (in.op == Op::BINARY)in.reserved = uint16_t(binary_opcode(module.names[in.arg]));
                if ((in.op == Op::LOAD || in.op == Op::STORE) && local(in.arg))in.flags |= ParameterSlot;
                u.code.push_back(in);
                u.spans.push_back(location);
                u.work.push_back(work);
                work = 0;
                effects = 0;
            }
            flush();
            for (auto&in:u.code) {
                if (in.op == Op::JUMP || in.op == Op::FALSE_JUMP || in.op == Op::SHORT_AND || in.op == Op::SHORT_OR || in.op == Op::ITER_NEXT)in.arg = mapping.at(in.arg);
                if (in.op == Op::STAGE_BEGIN)module.stages[in.arg].end = int(mapping.at(size_t(module.stages[in.arg].end)));
            }
            if (trace_enabled)continue;
            std::unordered_set<size_t> boundaries;
            for (auto in:u.code) {
                if (in.op == Op::JUMP || in.op == Op::FALSE_JUMP || in.op == Op::SHORT_AND || in.op == Op::SHORT_OR || in.op == Op::ITER_NEXT)boundaries.insert(in.arg);
                if (in.op == Op::STAGE_BEGIN)boundaries.insert(module.stages[in.arg].end);
            }
            auto enclosed = [&](size_t first, size_t last) {
                for (size_t i = first+1; i <= last; ++i)if (boundaries.contains(i))return false;
                return true;
            };
            for (size_t i = 0; i+4<u.code.size(); ++i) {
                auto& head = u.code[i];
                if (head.op == Op::PLACE_NAME && u.code[i+1].op == Op::READ_PLACE && u.code[i+1].arg == 0 && (u.code[i+2].op == Op::LOAD || u.code[i+2].op == Op::CONST) && u.code[i+3].op == Op::BINARY && u.code[i+4].op == Op::WRITE_PLACE && enclosed(i, i+4) && u.compounds.size()<UINT16_MAX) {
                    auto rhs = u.code[i+2];
                    head.flags |= FusedOperands;
                    head.reserved = uint16_t(u.compounds.size());
                    u.compounds.push_back({head.arg, rhs.arg, uint8_t(u.code[i+3].reserved), rhs.op == Op::CONST});
                    if (i >= 2 && i+5<u.code.size() && u.code[i-2].op == Op::ITER_NEXT && u.code[i-1].op == Op::STORE && rhs.op == Op::LOAD && rhs.arg == u.code[i-1].arg && rhs.arg != head.arg && u.code[i+5].op == Op::JUMP && u.code[i+5].arg == i-2 && enclosed(i-2, i+5)) {
                        auto& loop = u.code[i-2];
                        loop.flags |= FusedOperands;
                        loop.reserved = head.reserved;
                    }
                }
            }
            for (size_t i = 0; i+2<u.code.size(); ++i) {
                auto& head = u.code[i];
                auto ring_op = [](Instruction ins) {
                    auto kind = BinaryOp(ins.reserved);
                    return ins.op == Op::BINARY && (kind == BinaryOp::Add ||
                        kind == BinaryOp::Subtract || kind == BinaryOp::Multiply);
                };
                if (ring_op(head) && (u.code[i+1].op == Op::LOAD || u.code[i+1].op == Op::CONST) &&
                    ring_op(u.code[i+2]) && enclosed(i, i+2)) head.flags |= FusedOperands;
                if (head.op == Op::LOAD && (head.flags & ParameterSlot) && u.code[i+1].op == Op::CONST && small_int(module.constants[u.code[i+1].arg]) && u.code[i+2].op == Op::BINARY && enclosed(i, i+2))
                head.flags |= FusedOperands;
            }

            lower_integer_function(u);
            if (specialize_regions && !gc_stress)lower_regions(module, u);
        }
    }
    std::string VM::source_line(int row) const {
    if (row<1)return {};
    size_t begin = 0;
    int line = 1;
    const auto& s = module.source;
    for (size_t i = 0; i<s.size(); ++i) {
        unsigned char c = s[i];
        size_t span = 0;
        if (c == '\r')span = i+1<s.size() && s[i+1] == '\n'?2:1;
        else if (c == '\n' || c == '\v' || c == '\f' || (c >= 28 && c <= 30))span = 1;
        else if (s.compare(i, 2, "\xc2\x85") == 0)span = 2;
        else if (s.compare(i, 3, "\xe2\x80\xa8") == 0 || s.compare(i, 3, "\xe2\x80\xa9") == 0)span = 3;
        if (span) {
            if (line == row)return s.substr(begin, i-begin);
            ++line;
            i += span-1;
            begin = i+1;
        }
    }
    return line == row?s.substr(begin):std::string{};
    }
    std::string VM::render(const Failure& error) const {
    std::string source = source_line(error.span.row), prefix;
    auto offsets = utf8_offsets(source);
    size_t length = offsets.size()-1;
    for (int i = 0; i<error.span.start-1; ++i)
    prefix += (size_t(i)<length && source[offsets[i]] == '\t')?'\t':' ';
    int width = std::max(1, std::min(error.span.end-error.span.start, int(length)-error.span.start+1));
    return "[EvaluatorError] Line "+std::to_string(error.span.row)+", Column "+ std::to_string(error.span.start)+'-'+std::to_string(error.span.end)+":\n"+ strip_unicode(source, true)+'\n'+prefix+std::string(width, '^')+'\n'+error.message;
    }
    void VM::trace(std::string_view event, Span span, std::string detail) {
        if (!trace_enabled)return;
        std::string clean;
        for (char c:detail) {
            if (c == '\n')clean += "\\n";
            else if (c == '\r')clean += "\\r";
            else clean += c;
            if (clean.size() >= 240)break;
        }
        std::cerr<<"[trace] "<<span.row<<':'<<span.start<<" depth="<<call_depth<<(context?" stage":"")<<' '<<event;
        if (!clean.empty())std::cerr<<' '<<clean;
        std::cerr<<'\n';
        if (!std::cerr)trace_enabled = false;
    }
    void VM::collect() {
        std::vector<Obj*>pending = temporary_roots;
        pending.push_back(error_literal);
        if (change_type)pending.push_back(change_type);
        if (conflict_type)pending.push_back(conflict_type);
        for (auto v:module.constants)edge(pending, v);
        for (auto [_, v]:char_cache)edge(pending, v);
        for (auto v:ascii_chars)edge(pending, v);
        for (auto e:scope_cache)pending.push_back(e);
        for (auto v:module.name_values)edge(pending, v);
        for (auto v:builtin_values)edge(pending, v);
        for (auto s:module.schemas)pending.push_back(s);
        edge(pending, last_result);
        for (size_t i = 0; i<frames.size(); ++i) {
            auto&f = frames[i];
            if (f.local)pending.push_back(f.local);
            if (i >= depth)continue;
            for (auto e:f.scopes)pending.push_back(e);
            for (auto v:f.stack)edge(pending, v);
            for (auto [_, v]:f.pending_parameters)edge(pending, v);
            for (auto&p:f.places) {
                if (p.target)pending.push_back(p.target);
                edge(pending, p.key);
                edge(pending, p.old);
            }
            for (auto&it:f.iterators) {
                edge(pending, it.source);
                edge(pending, it.wide_position);
            }
            if (f.builtin) {
                auto&t = *f.builtin;
                for (auto&[_, v]:t.bound.values)edge(pending, v);
                for (auto v:t.bound.items)edge(pending, v);
                for (auto*v: {
                    &t.values, &t.keys, &t.result
                })for (auto x:*v)edge(pending, x);
                for (auto v: {
                    t.callback, t.accumulator, t.selected, t.selected_key
                })edge(pending, v);
            }
        }
        if (context)context->trace(pending);
        while (!pending.empty()) {
            Obj*o = pending.back();
            pending.pop_back();
            if (o->marked)continue;
            o->marked = true;
            if (o->tracking)for (auto&[r, _]:o->tracking->stamp.versions)edge(pending, r.key);
            o->trace(pending);
        }
        std::erase_if(heap, [](auto&p) {
            if (!p->marked)return true;
            p->marked = false;
            return false;
        });
        std::erase_if(revision_cache, [](const auto&item) {
            return item.second.expired();
        });
        ++collections;
        allocated_since_gc = 0;
        gc_threshold = std::max<size_t>(4096, heap.size());
    }
    void VM::disassemble(std::ostream&out)const{for (size_t u = 0; u<module.units.size(); ++u) {
        out<<"function "<<u<<' '<<module.units[u].name<<'\n';
        auto&unit = module.units[u];
        for (size_t i = 0; i<unit.code.size(); ++i) {
            auto in = unit.code[i];
            auto span = module.spans[unit.spans[i]];
            out<<std::setw(6)<<i<<"  "<<opcode_names[int(in.op)]<<' '<<in.arg<<"  @"<<span.row<<':'<<span.start<<'\n';
        }
    }
    }
}

