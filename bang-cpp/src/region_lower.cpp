#include "runtime.hpp"
#include "numeric.hpp"

namespace bang {
namespace {
constexpr uint32_t unmapped = UINT32_MAX;
constexpr size_t max_region_length = 256;
using Reg = uint8_t;

// Lower one bounded range of already verified bytecode. A checkpoint starts
// with an empty relative operand/place stack. Expressions between checkpoints
// have no language-visible effects and can be replayed on a failed guard.
class Lowering {
    const Module& module;
    const Unit& unit;
    const uint32_t begin, end;
    Region region;
    std::vector<uint32_t> entry;
    std::vector<Reg> stack;
    struct Place {
        enum { None, Binding, Index } kind = None;
        Reg base = 0, key = 0;
    } place;
    uint32_t checkpoint;
    bool rejected = false;

    enum class Access { Read, Write, Store };
    Reg input(uint32_t id, bool constant, Access access = Access::Read) {
        const bool written = access != Access::Read;
        auto& inputs = region.inputs;
        size_t i = 0;
        while (i < inputs.size() && (inputs[i].id != id || inputs[i].constant != constant)) ++i;
        if (i == inputs.size()) {
            if (Region::temporaries + i == Region::capacity) { rejected = true; return 0; }
            int parameter = -1;
            for (size_t n = 0; !constant && n < unit.params.size(); ++n)
                if (uint32_t(unit.params[n].first) == id) { parameter = int(n); break; }
            inputs.push_back({id, constant, written, region.leaf && access == Access::Store, parameter});
        } else if (written) inputs[i].written = true;
        return Reg(Region::temporaries + i);
    }
    bool clean() const { return stack.empty() && place.kind == Place::None; }
    Reg pop() {
        if (stack.empty()) { rejected = true; return 0; }
        auto value = stack.back();
        stack.pop_back();
        return value;
    }
    RegionInst& emit(RegionOp op) {
        region.code.push_back({.op = op, .resume = checkpoint});
        return region.code.back();
    }
    void store(Reg dst, Reg src) {
        if (src < Region::temporaries && !region.code.empty()) {
            auto& last = region.code.back();
            if ((last.op == RegionOp::Binary || last.op == RegionOp::Index || last.op == RegionOp::Modular) && last.out == src &&
                last.resume == checkpoint) {
                last.out = dst;
                return;
            }
        }
        auto& move = emit(RegionOp::Copy);
        move.out = dst;
        move.left = src;
    }
    bool lower(uint32_t& pc) {
        auto ins = unit.code[pc];
        switch (ins.op) {
        case Op::LOAD: case Op::CONST:
            stack.push_back(input(ins.arg, ins.op == Op::CONST));
            break;
        case Op::PLACE_NAME:
            if (place.kind != Place::None) return false;
            place = {Place::Binding, input(ins.arg, false, Access::Write), 0};
            break;
        case Op::PLACE_INDEX: {
            if (place.kind != Place::None || stack.size() != 3 || pc + 1 >= end ||
                unit.code[pc+1].op != Op::WRITE_PLACE) return false;
            Reg key = pop(), base = pop();
            place = {Place::Index, base, key};
            break;
        }
        case Op::READ_PLACE:
            if (ins.arg || place.kind != Place::Binding) return false;
            stack.push_back(place.base);
            break;
        case Op::BINARY: case Op::INDEX: {
            Reg rhs = pop(), lhs = pop(), result = Reg(stack.size());
            if (ins.op == Op::BINARY && BinaryOp(ins.reserved) == BinaryOp::Remainder &&
                lhs < Region::temporaries && !region.code.empty()) {
                auto& previous = region.code.back();
                if (previous.op == RegionOp::Binary && previous.resume == checkpoint &&
                    previous.out == lhs && (previous.math == BinaryOp::Add ||
                                            previous.math == BinaryOp::Subtract)) {
                    previous.op = RegionOp::Modular;
                    previous.modulus = rhs;
                    stack.push_back(result);
                    break;
                }
            }
            auto& calc = emit(ins.op == Op::BINARY ? RegionOp::Binary : RegionOp::Index);
            region.temp_count = std::max(region.temp_count, Reg(result+1));
            calc.math = BinaryOp(ins.reserved);
            calc.left = lhs;
            calc.right = rhs;
            calc.out = result;
            stack.push_back(result);
            break;
        }
        case Op::STORE: case Op::WRITE_PLACE: {
            auto value = pop();
            if (!stack.empty()) return false;
            if (ins.op == Op::STORE) {
                if (place.kind != Place::None) return false;
                store(input(ins.arg, false, Access::Store), value);
            } else if (place.kind == Place::Binding) store(place.base, value);
            else if (place.kind == Place::Index) {
                auto& write = emit(RegionOp::SetIndex);
                write.out = value;
                write.left = place.base;
                write.right = place.key;
            } else return false;
            place = {};
            break;
        }
        case Op::CALL: {
            if (region.leaf || place.kind != Place::None || pc + 1 >= end ||
                unit.code[pc+1].op != Op::STORE) return false;
            const auto& call = module.calls[ins.arg];
            if (!call.labels.empty() || size_t(call.count)+1 != stack.size()) return false;
            auto& action = emit(RegionOp::CallStore);
            action.left = stack.front();
            action.target = uint32_t(region.calls.size());
            region.calls.push_back({{stack.begin()+1, stack.end()}, pc, pc+1});
            action.out = input(unit.code[++pc].arg, false, Access::Write);
            stack.clear();
            break;
        }
        case Op::FALSE_JUMP: case Op::SHORT_AND: case Op::SHORT_OR: {
            auto test = pop();
            if (!clean()) return false;
            auto& branch = emit(ins.op == Op::SHORT_OR ? RegionOp::BranchTrue : RegionOp::BranchFalse);
            branch.left = test;
            branch.target = ins.arg;
            if (ins.op != Op::FALSE_JUMP) {
                // A condition consuming the short-circuit value has two empty-stack successors.
                auto consumer = unit.code[ins.arg];
                if (consumer.op != Op::FALSE_JUMP) return false;
                branch.target = ins.op == Op::SHORT_OR ? ins.arg + 1 : consumer.arg;
            }
            break;
        }
        case Op::JUMP:
            if (!clean()) return false;
            emit(RegionOp::Jump).target = ins.arg;
            break;
        case Op::ITER_NEXT: {
            if (region.leaf || !clean() || pc + 1 >= end || unit.code[pc+1].op != Op::STORE) return false;
            auto& next = emit(RegionOp::Iterate);
            next.target = ins.arg;
            if (pc == begin) region.empty_loop_pc = ins.arg;
            next.out = input(unit.code[++pc].arg, false, Access::Write);
            break;
        }
        case Op::ENTER: case Op::LEAVE:
            if (region.leaf || !clean()) return false;
            emit(ins.op == Op::ENTER ? RegionOp::Enter : RegionOp::Leave);
            break;
        case Op::RETURN_CHECK: if (!region.leaf || !clean()) return false; break;
        case Op::RETURN:
            if (!region.leaf) return false;
            {
                auto value = pop();
                if (!clean()) return false;
                emit(RegionOp::Return).left = value;
            }
            break;
        case Op::TICK: break;
        default: return false;
        }
        return !rejected && stack.size() <= Region::temporaries;
    }
public:
    Lowering(const Module& m, const Unit& u, uint32_t first, uint32_t last, bool leaf)
        : module(m), unit(u), begin(first), end(last), entry(last-first, unmapped), checkpoint(first) {
        region.start = first;
        region.leaf = leaf;
    }
    std::optional<Region> finish() {
        for (uint32_t pc = begin; pc < end; ++pc) {
            if (clean()) {
                checkpoint = pc;
                entry[pc-begin] = uint32_t(region.code.size());
            }
            if (!lower(pc)) return {};
        }
        if (!clean() || region.code.empty()) return {};
        auto exit_to = [&](uint32_t pc) {
            uint32_t index = uint32_t(region.code.size());
            region.code.push_back({.op = RegionOp::Exit, .resume = pc});
            return index;
        };
        const size_t count = region.code.size();
        bool straight_line = true;
        exit_to(end);
        for (size_t i = 0; i < count; ++i) {
            switch (region.code[i].op) {
            case RegionOp::Jump: case RegionOp::BranchTrue: case RegionOp::BranchFalse: case RegionOp::Iterate: {
                straight_line = false;
                uint32_t pc = region.code[i].target;
                uint32_t dest = pc < begin || pc >= end ? exit_to(pc) : entry[pc-begin];
                if (dest == unmapped) return {};
                region.code[i].target = dest;
                break;
            }
            default: break;
            }
        }
        // Shorten forward chains (e.g. the end of an if inside a loop).
        for (auto& ins : region.code) {
            if (ins.op != RegionOp::Jump && ins.op != RegionOp::BranchTrue &&
                ins.op != RegionOp::BranchFalse && ins.op != RegionOp::Iterate) continue;
            for (unsigned n = 0; n < 8 && region.code[ins.target].op == RegionOp::Jump; ++n)
                ins.target = region.code[ins.target].target;
        }
        // A branch could skip a store which appears before a load in bytecode.
        if (!straight_line)
            for (auto& input : region.inputs) input.initializes = false;
        region.pure = region.leaf &&
            std::ranges::none_of(region.inputs, [](const auto& input) {
                return input.written && input.parameter < 0 && !input.initializes;
            }) &&
            std::ranges::none_of(region.code, [](auto ins) { return ins.op == RegionOp::SetIndex; });
        return std::move(region);
    }
};
}

void lower_regions(const Module& module, Unit& unit) {
    const size_t size = unit.code.size();
    if (unit.declared && unit.integer_names.empty() && unit.variadic < 0 &&
        size <= max_region_length && unit.params.size() <= Region::temporaries &&
        std::ranges::none_of(unit.params, [](auto p) { return p.second; })) {
        if (auto leaf = Lowering(module, unit, 0, uint32_t(size), true).finish()) {
            unit.leaf_region = int(unit.regions.size());
            unit.regions.push_back(std::move(*leaf));
        }
    }
    // Multiple continue/back edges can share a header. Keep the full loop body.
    std::map<uint32_t, uint32_t> ends;
    for (uint32_t i = 0; i < size; ++i) {
        auto ins = unit.code[i];
        if (ins.op == Op::JUMP && ins.arg < i) ends[ins.arg] = i + 1;
    }
    size_t budget = size * 3;
    for (auto [start, end] : ends) {
        const size_t length = end - start;
        if (length > max_region_length || length > budget) continue;
        auto& head = unit.code[start];
        if (head.op == Op::ITER_NEXT && (head.flags & FusedOperands)) continue; // existing scalar reduction
        budget -= length;
        if (auto loop = Lowering(module, unit, start, end, false).finish()) {
            unit.loop_entries.emplace(start, unit.regions.size());
            unit.regions.push_back(std::move(*loop));
            head.flags |= RegionEntry;
        }
    }
}
}
