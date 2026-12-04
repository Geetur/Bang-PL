#include "edits.hpp"
#include "numeric.hpp"

namespace bang {

void VM::lower_integer_function(Unit& function) {
    if (!function.declared || function.variadic >= 0 ||
        function.params.size() != 1 || function.params[0].second ||
        function.max_stack > 16 || function.code.size() > 256) return;

    const auto parameter = uint32_t(function.params[0].first);
    const auto& code = function.code;
    std::vector<bool> labels(code.size());
    std::vector<int> names;
    auto branch = [](Op op) {
        return op == Op::JUMP || op == Op::FALSE_JUMP || op == Op::SHORT_AND || op == Op::SHORT_OR;
    };
    for (auto instruction : code) {
        const auto op = instruction.op;
        if (branch(op)) labels[instruction.arg] = true;
        else if (op == Op::LOAD && instruction.arg != parameter) {
            if (std::find(names.begin(),names.end(),int(instruction.arg)) == names.end())
                names.push_back(int(instruction.arg));
        } else if (op == Op::CONST) {
            auto value = module.constants[instruction.arg];
            if (!small_int(value) && value.tag != Tag::None) return;
        } else if (op == Op::CALL) {
            const auto& site = module.calls[instruction.arg];
            if (site.count != 1 || !site.labels.empty()) return;
        } else if (op == Op::BINARY) {
            auto kind = BinaryOp(instruction.reserved);
            if (kind == BinaryOp::Other || kind == BinaryOp::Divide || kind == BinaryOp::Power) return;
        } else if (op != Op::LOAD && op != Op::RETURN && op != Op::RETURN_CHECK &&
                   op != Op::ENTER && op != Op::LEAVE && op != Op::POP && op != Op::TICK) return;
    }

    auto straight = [&](size_t begin, size_t last) {
        if (last >= code.size()) return false;
        for (size_t p = begin + 1; p <= last; ++p) if (labels[p]) return false;
        return true;
    };
    auto parameter_load = [&](size_t p) { return code[p].op == Op::LOAD && code[p].arg == parameter; };
    std::vector<IntegerInstruction> lowered;
    std::vector<uint32_t> location(code.size());
    for (size_t p = 0; p < code.size(); ++p) {
        location[p] = uint32_t(lowered.size());
        const auto ins = code[p];
        auto emit = [&](IntegerOp op, uint32_t dest = 0, uint8_t arith = 0, Value constant = {}) {
            lowered.push_back({op, arith, dest, constant});
        };
        if (ins.op == Op::LOAD && ins.arg != parameter && straight(p,p+4) &&
            parameter_load(p+1) && code[p+2].op == Op::CONST && code[p+3].op == Op::BINARY &&
            code[p+4].op == Op::CALL && small_int(module.constants[code[p+2].arg])) {
            auto op = BinaryOp(code[p+3].reserved);
            auto constant = module.constants[code[p+2].arg];
            if (op == BinaryOp::Add || (op == BinaryOp::Subtract && constant.i != INT64_MIN)) {
                emit(IntegerOp::CallAdjust, 0, 0, Value::integer(op == BinaryOp::Add ? constant.i : -constant.i));
            } else emit(IntegerOp::CallWithOffset, 0, uint8_t(op), constant);
            p += 4;
            continue;
        }
        if (parameter_load(p) && straight(p,p+1) && code[p+1].op == Op::RETURN) {
            emit(IntegerOp::ParameterReturn);
            ++p;
            continue;
        }
        if (parameter_load(p) && straight(p,p+2) && code[p+1].op == Op::CONST &&
            code[p+2].op == Op::BINARY && small_int(module.constants[code[p+1].arg])) {
            auto math = uint8_t(code[p+2].reserved);
            auto constant = module.constants[code[p+1].arg];
            if (straight(p,p+3) && code[p+3].op == Op::FALSE_JUMP) {
                auto branch_op = BinaryOp(math) == BinaryOp::Less ? IntegerOp::BranchLess :
                    BinaryOp(math) == BinaryOp::LessEqual ? IntegerOp::BranchLessEqual : IntegerOp::ParameterBranch;
                emit(branch_op, code[p+3].arg, math, constant);
                p += 3;
            } else {
                emit(IntegerOp::ParameterMath,0,math,constant);
                p += 2;
            }
            continue;
        }
        if (ins.op == Op::BINARY && straight(p, p+1) && code[p+1].op == Op::RETURN) {
            emit(BinaryOp(ins.reserved) == BinaryOp::Add ? IntegerOp::AddReturn : IntegerOp::MathReturn,
                 0, uint8_t(ins.reserved));
            ++p;
            continue;
        }
        switch (ins.op) {
        case Op::CONST: emit(IntegerOp::Constant,0,0,module.constants[ins.arg]); break;
        case Op::LOAD: emit(ins.arg == parameter ? IntegerOp::Parameter : IntegerOp::Self); break;
        case Op::POP: emit(IntegerOp::Drop); break;
        case Op::BINARY: emit(IntegerOp::Math,0,uint8_t(ins.reserved)); break;
        case Op::JUMP: emit(IntegerOp::Jump,ins.arg); break;
        case Op::FALSE_JUMP: emit(IntegerOp::FalseBranch,ins.arg); break;
        case Op::SHORT_AND: emit(IntegerOp::And,ins.arg); break;
        case Op::SHORT_OR: emit(IntegerOp::Or,ins.arg); break;
        case Op::CALL: emit(IntegerOp::Call); break;
        case Op::RETURN: emit(IntegerOp::Return); break;
        default: break;
        }
    }
    for (auto& instruction : lowered) {
        switch (instruction.op) {
        case IntegerOp::Jump:
        case IntegerOp::FalseBranch:
        case IntegerOp::And:
        case IntegerOp::Or:
        case IntegerOp::ParameterBranch:
        case IntegerOp::BranchLess:
        case IntegerOp::BranchLessEqual:
            instruction.destination = location[instruction.destination];
            if (instruction.destination >= lowered.size()) return;
            break;
        default: break;
        }
    }
    function.integer_code = std::move(lowered);
    function.integer_names = std::move(names);
}

// This tier covers side-effect-free one-parameter functions. Any unsupported
// value, overflow, or guard failure lets the ordinary call produce the exact
// language outcome and diagnostic. No bindings or heap objects change here.
std::optional<Value> VM::run_integer_function(Function* fn, Value argument) {
    const auto& unit = module.units[fn->unit];
    const auto& code = unit.integer_code;
    if (call_depth >= max_depth) return {};
    Value self = Value::object(fn);
    for (int name : unit.integer_names) {
        Value actual;
        for (auto scope = fn->closure.rbegin(); scope != fn->closure.rend(); ++scope) {
            if (!(*scope)->present[name]) continue;
            actual = (*scope)->slots[name];
            break;
        }
        if (actual.tag != Tag::Function || actual.obj != fn) return {};
    }
    auto limit = static_cast<size_t>(std::min(64,max_depth-call_depth));
    if (integer_frames.size() < limit) integer_frames.resize(limit);
    // A single contiguous operand stack spans calls. Each frame saves the
    // base cursor so a return can discard all callee temporaries in O(1).
    const size_t capacity = limit * std::max<size_t>(unit.max_stack, 1);
    if (integer_stack.size() < capacity) integer_stack.resize(capacity);
    auto* top = integer_stack.data();
    auto* first = integer_frames.data();
    auto* frame = first;
    *frame = {argument, top, 0};
    uint64_t executed = 0;
    while (true) {
        if ((++executed & 4095) == 0) poll_interrupt();
        const auto& instruction = code[frame->ip++];
        Value result;
        switch (instruction.op) {
        case IntegerOp::Constant: *top++ = instruction.constant; continue;
        case IntegerOp::Parameter: *top++ = frame->parameter; continue;
        case IntegerOp::Self: *top++ = self; continue;
        case IntegerOp::Drop: --top; continue;
        case IntegerOp::AddReturn: {
            auto rhs = *--top, lhs = top[-1];
            int64_t sum;
            if (!small_int(lhs) || !small_int(rhs) || !add_i64(lhs.i, rhs.i, sum)) return {};
            result = Value::integer(sum);
            break;
        }
        case IntegerOp::Math:
        case IntegerOp::MathReturn: {
            auto rhs = *--top;
            auto& lhs = top[-1];
            if (!small_int(lhs) || !small_int(rhs) ||
                !inline_integer(BinaryOp(instruction.arithmetic),lhs.i,rhs.i,result)) return {};
            if (instruction.op == IntegerOp::MathReturn) break;
            lhs = result;
            continue;
        }
        case IntegerOp::BranchLess:
            if (frame->parameter.i >= instruction.constant.i) frame->ip = instruction.destination;
            continue;
        case IntegerOp::BranchLessEqual:
            if (frame->parameter.i > instruction.constant.i) frame->ip = instruction.destination;
            continue;
        case IntegerOp::CallAdjust:
        case IntegerOp::ParameterMath:
        case IntegerOp::ParameterBranch:
        case IntegerOp::CallWithOffset:
            if (instruction.op == IntegerOp::CallAdjust) {
                int64_t next;
                if (!add_i64(frame->parameter.i, instruction.constant.i, next)) return {};
                result = Value::integer(next);
            } else if (!inline_integer(BinaryOp(instruction.arithmetic),frame->parameter.i,instruction.constant.i,result)) return {};
            if (instruction.op == IntegerOp::ParameterBranch) {
                if (!result.i) frame->ip = instruction.destination;
                continue;
            }
            if (instruction.op == IntegerOp::ParameterMath) {
                *top++ = result;
                continue;
            }
            [[fallthrough]];
        case IntegerOp::Call:
            if (instruction.op == IntegerOp::Call) {
                result = *--top;
                auto callee = *--top;
                if (callee.tag != Tag::Function || callee.obj != fn || !small_int(result)) return {};
            }
            if (frame + 1 == first + limit) return {};
            ++frame;
            *frame = {result, top, 0};
            continue;
        case IntegerOp::Jump: frame->ip = instruction.destination; continue;
        case IntegerOp::FalseBranch:
            if (!plain_truth(*--top)) frame->ip = instruction.destination;
            continue;
        case IntegerOp::And:
        case IntegerOp::Or:
            if (plain_truth(top[-1]) == (instruction.op == IntegerOp::Or))
                frame->ip = instruction.destination;
            else --top;
            continue;
        case IntegerOp::ParameterReturn:
        case IntegerOp::Return:
            result = instruction.op == IntegerOp::ParameterReturn ? frame->parameter : *--top;
            break;
        }
        if (frame == first) {
            instructions += executed;
            return result;
        }
        top = frame->base;
        --frame;
        *top++ = result;
    }
}
}
