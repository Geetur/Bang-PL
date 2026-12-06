#pragma once
#include <cstdint>
#include <vector>

namespace bang {
enum class BinaryOp : uint8_t;
struct Unit;

// Operands address either an invocation's binding, an immutable module constant,
// or a temporary register. Pointers to runtime objects never enter this program.
enum class RegionOp : uint8_t {
    Copy, Binary, Modular, Index, SetIndex, CallStore, BranchFalse, BranchTrue, Jump,
    Enter, Leave, Iterate, Return, Exit
};
struct RegionInst {
    RegionOp op;
    BinaryOp math{};
    uint8_t out = 0, left = 0, right = 0, modulus = 0;
    uint32_t target = 0;
    // Before this expression the canonical value and place stacks are unchanged.
    uint32_t resume = 0;
};
struct RegionInput {
    uint32_t id;
    bool constant, written;
    bool initializes; // first access is a store on a straight-line leaf
    int parameter; // -1 for captured, global or block bindings
};
struct RegionCall {
    std::vector<uint8_t> arguments;
    uint32_t call_pc, store_pc;
};
enum class LeafStatus { Unavailable, Returned, Materialized };
struct Region {
    static constexpr unsigned temporaries = 16, capacity = 96;
    std::vector<RegionInput> inputs;
    std::vector<RegionInst> code;
    std::vector<RegionCall> calls;
    uint32_t start = 0, empty_loop_pc = 0;
    uint8_t temp_count = 0;
    bool leaf = false, pure = false;
    uint8_t cooldown = 0;
};

struct Module;
void lower_regions(const Module&, Unit&);
}
