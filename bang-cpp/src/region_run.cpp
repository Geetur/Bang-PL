#include "runtime.hpp"
#include "numeric.hpp"

namespace bang {
namespace {
// Only the first store can introduce a private binding. A sentinel keeps
// names whose stores have yet to execute out of a materialized frame.
struct LeafLocals {
    std::optional<std::array<Value, Region::temporaries>> values;
    std::array<uint32_t, Region::temporaries> names;
    size_t count = 0;

    Value* reserve(uint32_t name) {
        if (count == names.size()) return nullptr;
        if (!values) values.emplace();
        names[count] = name;
        (*values)[count] = Value::special(Tag::Unbound);
        return &(*values)[count++];
    }
    void materialize(Env& env) const {
        for (size_t i = 0; i < count; ++i) {
            auto value = (*values)[i];
            if (value.tag != Tag::Unbound) env.put(int(names[i]), value);
        }
    }
};

// Bound cells remain valid throughout a region. A leaf's private names use
// call-local storage, while captured writes still target the original cells.
struct Registers {
    std::array<Value, Region::temporaries> temporary;
    std::array<Value*, Region::capacity> cell;
    Env* pending_induction = nullptr;
    uint32_t induction_name = 0;

    bool bind(VM& vm, const Region& region, std::span<Env* const> scopes,
              std::span<Value> parameters, bool inside_function, LeafLocals* locals = nullptr,
              bool allow_capture_writes = true) {
        for (unsigned i = 0; i < region.temp_count; ++i) cell[i] = &temporary[i];
        size_t next = Region::temporaries;
        for (const auto& input : region.inputs) {
            Value* address = nullptr;
            if (input.constant) address = &vm.module.constants[input.id];
            else if (region.leaf && input.parameter >= 0) address = &parameters[input.parameter];
            else {
                for (size_t s = scopes.size(); s-- > 0;) {
                    auto* env = scopes[s];
                    if (!env->present[input.id]) continue;
                    if (input.written && s == 0 && inside_function) break;
                    if (input.written && (env->tracking || !allow_capture_writes)) return false;
                    address = &env->slots[input.id];
                    break;
                }
                if (!address && locals && input.initializes) address = locals->reserve(input.id);
                else if (!address) {
                    // ITER_NEXT binds only when it yields an element. Short or
                    // empty iterables must preserve absence and insertion order.
                    if (!region.empty_loop_pc || region.code.front().op != RegionOp::Iterate ||
                        region.code.front().out != next || scopes.back()->tracking) return false;
                    pending_induction = scopes.back();
                    induction_name = input.id;
                    address = &pending_induction->slots[input.id];
                } else if (address->tag == Tag::Unbound) return false;
            }
            if (!address) return false;
            cell[next++] = address;
        }
        return true;
    }
};

bool calculate(VM& vm, BinaryOp op, Value a, Value b, Value& out) {
    if (small_int(a) && small_int(b)) return inline_integer(op, a.i, b.i, out);
    if (a.tag == Tag::String && b.tag == Tag::String &&
        (op == BinaryOp::Equal || op == BinaryOp::NotEqual)) {
        bool equal = a.obj == b.obj || a.as<String>()->text == b.as<String>()->text;
        out = Value::boolean(equal == (op == BinaryOp::Equal));
        return true;
    }
    return mixed_integer(vm, op, a, b, out);
}
bool array_index(Value array, Value index, size_t& at) {
    if (array.tag != Tag::Array || !small_int(index)) return false;
    size_t size = array.as<Sequence>()->values.size();
    int64_t adjusted = index.i < 0 ? int64_t(size) + index.i : index.i;
    if (uint64_t(adjusted) >= size) return false;
    at = size_t(adjusted);
    return true;
}

struct Outcome {
    uint32_t pc;
    unsigned scopes;
    bool returned, bailout;
    Value value;
};

// Guarded operations commit only after every check succeeds. On an exit the
// caller resumes before this expression, with previous stores already visible.
Outcome execute(VM& vm, const Region& region, Registers& regs, Iterator* iterator) {
    unsigned scopes = 0;
    uint64_t steps = 0;
    uint32_t ip = 0;
    ++vm.region_entries;
    const auto* code = region.code.data();
    auto finish = [&](uint32_t pc, bool returned, bool bailout, Value value = {}) {
        vm.region_steps += steps;
        vm.instructions += steps;
        vm.region_exits += bailout;
        return Outcome{pc, scopes, returned, bailout, value};
    };
    for (;;) {
        const RegionInst& ins = code[ip++];
        if ((++steps & 255) == 0) {
            vm.poll_interrupt();
            // The canonical frame is the GC root map. Re-enter it before a
            // collection so temporary registers never hold the sole live root.
            if (vm.allocated_since_gc > vm.gc_threshold) return finish(ins.resume, false, true);
        }
        switch (ins.op) {
        case RegionOp::Copy:
            *regs.cell[ins.out] = *regs.cell[ins.left];
            break;
        case RegionOp::Binary: {
            Value result;
            if (!calculate(vm, ins.math, *regs.cell[ins.left], *regs.cell[ins.right], result))
                return finish(ins.resume, false, true);
            *regs.cell[ins.out] = result;
            break;
        }
        case RegionOp::Modular: {
            Value result;
            if (!modular_sum(ins.math, *regs.cell[ins.left], *regs.cell[ins.right],
                             *regs.cell[ins.modulus], result)) return finish(ins.resume, false, true);
            *regs.cell[ins.out] = result;
            break;
        }
        case RegionOp::CallStore: {
            Value callee = *regs.cell[ins.left];
            if (callee.tag != Tag::Function) return finish(ins.resume, false, true);
            const auto& call = region.calls[ins.target];
            // A leaf only introduces private bindings. Bound caller cells
            // stay valid across its execution.
            auto& caller = vm.frames[vm.depth-1];
            const auto& unit = vm.module.units[caller.unit];
            Span span = vm.module.spans[unit.spans[call.call_pc]];
            std::array<Value, Region::temporaries> args;
            for (size_t i = 0; i < call.arguments.size(); ++i) args[i] = *regs.cell[call.arguments[i]];
            Value result;
            auto status = vm.call_leaf_region(callee.as<Function>(),
                std::span(args).first(call.arguments.size()), span, result);
            if (status == LeafStatus::Unavailable) return finish(ins.resume, false, true);
            if (status == LeafStatus::Materialized) return finish(call.store_pc, false, true);
            *regs.cell[ins.out] = result;
            break;
        }
        case RegionOp::Index: case RegionOp::SetIndex: {
            Value base = *regs.cell[ins.left];
            size_t at;
            if (!array_index(base, *regs.cell[ins.right], at)) return finish(ins.resume, false, true);
            auto& slot = base.as<Sequence>()->values[at];
            if (ins.op == RegionOp::Index) *regs.cell[ins.out] = slot;
            else {
                if (base.obj->tracking) return finish(ins.resume, false, true);
                slot = *regs.cell[ins.out];
            }
            break;
        }
        case RegionOp::BranchTrue: case RegionOp::BranchFalse: {
            Value value = *regs.cell[ins.left];
            bool take = small_int(value) ? value.i != 0 : plain_truth(value);
            if (take == (ins.op == RegionOp::BranchTrue)) ip = ins.target;
            break;
        }
        case RegionOp::Jump: ip = ins.target; break;
        case RegionOp::Enter: ++scopes; break;
        case RegionOp::Leave:
            if (!scopes) return finish(ins.resume, false, true);
            --scopes;
            break;
        case RegionOp::Iterate: {
            if (!iterator) return finish(ins.resume, false, true);
            auto& it = *iterator;
            Value value;
            if (it.range && !it.wide_range) {
                if (it.position == it.bound) {
                    if (regs.pending_induction) return finish(region.empty_loop_pc, false, false);
                    ip = ins.target;
                    break;
                }
                value = Value::integer(it.position);
                it.position += it.step;
            } else if (it.source.tag == Tag::String) {
                if (it.byte_position == it.source.as<String>()->text.size()) {
                    if (regs.pending_induction) return finish(region.empty_loop_pc, false, false);
                    ip = ins.target;
                    break;
                }
                if (!it.source.as<String>()->validated) return finish(ins.resume, false, true);
                value = vm.next_character(it);
            } else if (it.source.tag == Tag::Array) {
                const auto& items = it.source.as<Sequence>()->values;
                if (uint64_t(it.position) >= items.size()) {
                    if (regs.pending_induction) return finish(region.empty_loop_pc, false, false);
                    ip = ins.target;
                    break;
                }
                value = items[it.position++];
            } else return finish(ins.resume, false, true);
            if (regs.pending_induction) {
                regs.pending_induction->put(regs.induction_name, value);
                regs.pending_induction = nullptr;
            } else *regs.cell[ins.out] = value;
            break;
        }
        case RegionOp::Return: return finish(ins.resume, true, false, *regs.cell[ins.left]);
        case RegionOp::Exit: return finish(ins.resume, false, false);
        }
    }
}
}

bool VM::run_loop_region(Region& region, Frame& f) {
    if (region.cooldown) { --region.cooldown; return false; }
    Registers regs;
    if (!regs.bind(*this, region, f.scopes, {}, call_depth != 0)) {
        // The first ordinary iteration often establishes the loop's bindings.
        // Retry after that iteration, including after a previous type change.
        region.cooldown = 1;
        return false;
    }
    auto result = execute(*this, region, regs, f.iterators.empty() ? nullptr : &f.iterators.back());
    for (unsigned i = 0; i < result.scopes; ++i) f.scopes.push_back(acquire_scope());
    f.ip = result.pc;
    if (result.bailout) region.cooldown = 8;
    return true;
}

// A pure callback can reuse the binding map throughout this builtin invocation.
// The task roots the snapshot, accumulator and all completed output. A failed
// item is left at task.index for the ordinary callback and its diagnostics.
void VM::run_callback_batch(BuiltinTask& task) {
    task.skip_batch = true;
    bool map = task.name == "map", filter = task.name == "filter", reduce = task.name == "reduce";
    if ((!map && !filter && !reduce) || call_depth >= max_depth) return;
    auto* fn = task.callback.as<Function>();
    const auto& unit = module.units[fn->unit];
    if (unit.leaf_region < 0) return;
    const auto& region = unit.regions[unit.leaf_region];
    bool indexed = plain_truth(task.bound.get("indexed"));
    size_t arity = 1 + size_t(reduce) + size_t(indexed);
    if (!region.pure || unit.params.size() != arity) return;
    std::array<Value, 3> parameters;
    LeafLocals locals;
    Registers regs;
    if (!regs.bind(*this, region, fn->closure, parameters, true, &locals, false)) return;
    bool invert = filter && plain_truth(task.bound.get("invert"));
    for (; task.index < task.values.size(); ++task.index) {
        if ((task.index & 255) == 0) {
            poll_interrupt();
            if (allocated_since_gc > gc_threshold) collect();
        }
        Value item = task.values[task.index];
        if (reduce) parameters[0] = task.accumulator;
        parameters[size_t(reduce)] = item;
        if (indexed) parameters[arity-1] = Value::integer(int64_t(task.index));
        auto result = execute(*this, region, regs, nullptr);
        if (!result.returned) return;
        if (map) task.result.push_back(result.value);
        else if (filter) task.consume_filter(item, result.value, invert);
        else task.accumulator = result.value;
    }
}

LeafStatus VM::call_leaf_region(Function* fn, std::span<const Value> args, Span span, Value& value) {
    auto& unit = module.units[fn->unit];
    if (unit.leaf_region < 0 || args.size() != unit.params.size() || call_depth >= max_depth)
        return LeafStatus::Unavailable;
    const auto& region = unit.regions[unit.leaf_region];
    std::array<Value, Region::temporaries> parameters;
    std::ranges::copy(args, parameters.begin());
    LeafLocals locals;
    Registers regs;
    if (!regs.bind(*this, region, fn->closure, parameters, true, &locals)) return LeafStatus::Unavailable;
    auto result = execute(*this, region, regs, nullptr);
    if (result.returned) {
        value = result.value;
        return LeafStatus::Returned;
    }
    // The canonical frame resumes with the parameters and private bindings
    // from completed stores. Captured cells already hold committed writes.
    push_function(fn, std::span(parameters).first(args.size()), {}, span);
    auto& frame = frames[depth-1];
    locals.materialize(*frame.local);
    frame.ip = result.pc;
    return LeafStatus::Materialized;
}
}
