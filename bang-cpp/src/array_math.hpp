#pragma once
#include "numeric.hpp"

namespace bang {

// Select arithmetic once per array. Keeping the overflow checks inside each
// kernel lets the normal numeric path handle promotion for individual programs.
template<class Kernel>
bool dispatch_ring_op(BinaryOp op, Kernel kernel) {
    switch (op) {
    case BinaryOp::Add: return kernel.template operator()<BinaryOp::Add>();
    case BinaryOp::Subtract: return kernel.template operator()<BinaryOp::Subtract>();
    case BinaryOp::Multiply: return kernel.template operator()<BinaryOp::Multiply>();
    default: return false;
    }
}

inline bool integer_array_binary(BinaryOp op, std::span<const Value> items, Value scalar,
                                 bool array_first, std::vector<Value>& out) {
    if (!small_int(scalar) || (!items.empty() && !small_int(items.front()))) return false;
    out.reserve(items.size());
    auto transform = [&]<BinaryOp code>() {
        for (Value item : items) {
            Value result;
            if (!small_int(item) || !inline_integer(code, array_first ? item.i : scalar.i,
                    array_first ? scalar.i : item.i, result)) return false;
            out.push_back(result);
        }
        return true;
    };
    switch (op) {
    case BinaryOp::Remainder: return transform.template operator()<BinaryOp::Remainder>();
    case BinaryOp::FloorDivide: return transform.template operator()<BinaryOp::FloorDivide>();
    case BinaryOp::Divide: return transform.template operator()<BinaryOp::Divide>();
    default: return dispatch_ring_op(op, transform);
    }
}

// Both scalar operations must succeed for every element before any result is
// published. A failed guard replays the original operations in source order.
inline bool integer_array_pair(BinaryOp first, BinaryOp second, Value lhs, Value rhs, Value tail,
                               std::vector<Value>& out) {
    const bool array_first = lhs.tag == Tag::Array;
    Value array = array_first ? lhs : rhs, scalar = array_first ? rhs : lhs;
    if (array.tag != Tag::Array || !small_int(scalar) || !small_int(tail)) return false;
    const auto& items = array.as<Sequence>()->values;
    if (!items.empty() && !small_int(items.front())) return false;
    out.reserve(items.size());
    return dispatch_ring_op(first, [&]<BinaryOp left_op>() {
        return dispatch_ring_op(second, [&]<BinaryOp right_op>() {
            for (Value item : items) {
                Value middle, result;
                if (!small_int(item) || !inline_integer(left_op, array_first ? item.i : scalar.i,
                        array_first ? scalar.i : item.i, middle) ||
                    !inline_integer(right_op, middle.i, tail.i, result)) return false;
                out.push_back(result);
            }
            return true;
        });
    });
}
} // namespace bang
