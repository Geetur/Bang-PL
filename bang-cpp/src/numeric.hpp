#pragma once
#include "runtime.hpp"

namespace bang {

enum class BinaryOp : uint8_t {
    Other, Add, Subtract, Multiply, Divide, FloorDivide, Remainder, Power,
    Equal, NotEqual, Less, LessEqual, Greater, GreaterEqual
};

inline BinaryOp binary_opcode(std::string_view op) {
    constexpr std::string_view names[]{"", "+", "-", "*", "/", "//", "%", "**",
                                      "==", "!=", "<", "<=", ">", ">="};
    for (size_t i = 1; i < std::size(names); ++i)
        if (op == names[i]) return static_cast<BinaryOp>(i);
    return BinaryOp::Other;
}

inline bool small_int(Value v) { return v.tag == Tag::Int || v.tag == Tag::Bool; }

inline bool add_i64(int64_t x, int64_t y, int64_t& out) {
#if defined(__GNUC__) || defined(__clang__)
    return !__builtin_add_overflow(x, y, &out);
#else
    if ((y > 0 && x > INT64_MAX - y) || (y < 0 && x < INT64_MIN - y)) return false;
    out = x + y;
    return true;
#endif
}

inline bool sub_i64(int64_t x, int64_t y, int64_t& out) {
#if defined(__GNUC__) || defined(__clang__)
    return !__builtin_sub_overflow(x, y, &out);
#else
    if ((y > 0 && x < INT64_MIN + y) || (y < 0 && x > INT64_MAX + y)) return false;
    out = x - y;
    return true;
#endif
}

inline bool mul_i64(int64_t x, int64_t y, int64_t& out) {
#if defined(__GNUC__) || defined(__clang__)
    return !__builtin_mul_overflow(x, y, &out);
#else
    if (!x || !y) { out = 0; return true; }
    if ((x == -1 && y == INT64_MIN) || (y == -1 && x == INT64_MIN)) return false;
    if (x > 0 ? (y > 0 ? x > INT64_MAX / y : y < INT64_MIN / x)
              : (y > 0 ? x < INT64_MIN / y : x < INT64_MAX / y)) return false;
    out = x * y;
    return true;
#endif
}

inline bool inline_integer(BinaryOp op, int64_t x, int64_t y, Value& result) {
    int64_t out = 0;
    switch (op) {
    case BinaryOp::Add: if (!add_i64(x, y, out)) return false; break;
    case BinaryOp::Subtract: if (!sub_i64(x, y, out)) return false; break;
    case BinaryOp::Multiply: if (!mul_i64(x, y, out)) return false; break;
    case BinaryOp::Divide:
        if (!y || x < -9007199254740992ll || x > 9007199254740992ll ||
            y < -9007199254740992ll || y > 9007199254740992ll) return false;
        result = Value::real(double(x) / double(y));
        return true;
    case BinaryOp::FloorDivide:
    case BinaryOp::Remainder: {
        if (!y || (x == INT64_MIN && y == -1)) return false;
        int64_t q = x / y, r = x % y;
        if (r && ((r < 0) != (y < 0))) { --q; r += y; }
        out = op == BinaryOp::FloorDivide ? q : r;
        break;
    }
    case BinaryOp::Equal: result = Value::boolean(x == y); return true;
    case BinaryOp::NotEqual: result = Value::boolean(x != y); return true;
    case BinaryOp::Less: result = Value::boolean(x < y); return true;
    case BinaryOp::LessEqual: result = Value::boolean(x <= y); return true;
    case BinaryOp::Greater: result = Value::boolean(x > y); return true;
    case BinaryOp::GreaterEqual: result = Value::boolean(x >= y); return true;
    default: return false;
    }
    result = Value::integer(out);
    return true;
}
inline uint64_t magnitude_i64(int64_t x) {
    return x < 0 ? uint64_t(0) - uint64_t(x) : uint64_t(x);
}

// 1 <= modulus <= 2^63. Always produce a residue in [0, modulus).
inline uint64_t positive_residue(Value x, uint64_t modulus) {
    if (small_int(x)) {
        uint64_t r = magnitude_i64(x.i);
        if (r >= modulus) r %= modulus;
        return x.i < 0 && r ? modulus-r : r;
    }
    auto* n = x.as<BigInteger>();
    if (n->last_modulus != modulus) {
#ifdef BANG_USE_GMP
        if (modulus <= ULONG_MAX)
            n->last_residue = mpz_fdiv_ui(n->value.get_mpz_t(), static_cast<unsigned long>(modulus));
        else {
            Big m = modulus > uint64_t(INT64_MAX) ? Big(Big(1) << 63) : big_i64(int64_t(modulus));
            Big r;
            mpz_mod(r.get_mpz_t(), n->value.get_mpz_t(), m.get_mpz_t());
            n->last_residue = uint64_t(big_int64(r));
        }
#else
        Big r = n->value % modulus;
        if (r < 0) r += modulus;
        n->last_residue = r.convert_to<uint64_t>();
#endif
        n->last_modulus = modulus;
    }
    return n->last_residue;
}
inline Value signed_remainder(uint64_t r, uint64_t modulus, bool negative_divisor) {
    return Value::integer(negative_divisor && r ? -int64_t(modulus-r) : int64_t(r));
}

// In modular arithmetic, adding or subtracting reduced operands gives the
// exact same result as constructing an arbitrarily large intermediate first.
inline bool modular_sum(BinaryOp op, Value a, Value b, Value divisor, Value& out) {
    if (!small_int(divisor) || !divisor.i || !a.integral() || !b.integral()) return false;
    uint64_t modulus = magnitude_i64(divisor.i);
    uint64_t x = positive_residue(a, modulus), y = positive_residue(b, modulus);
    uint64_t r = op == BinaryOp::Add ? x+y : x+modulus-y;
    if (r >= modulus) r -= modulus;
    out = signed_remainder(r, modulus, divisor.i < 0);
    return true;
}

// A BigInteger is canonical: it is outside int64. Use the backend directly
// for a mixed-width operation, without converting both operands or reparsing
// the operator. Floor remainder has the sign of the divisor in Bang.
inline bool mixed_integer(VM& vm, BinaryOp op, Value a, Value b, Value& out) {
    if (small_int(a) && b.tag == Tag::BigInt && (op == BinaryOp::Add || op == BinaryOp::Multiply))
        std::swap(a, b);
    if (a.tag != Tag::BigInt || !small_int(b)) return false;
    const Big& lhs = a.as<BigInteger>()->value;
    if (op != BinaryOp::Add && op != BinaryOp::Subtract && op != BinaryOp::Multiply &&
        op != BinaryOp::Remainder) return false;
    if (op == BinaryOp::Remainder) {
        if (!b.i) return false;
        uint64_t m = magnitude_i64(b.i);
        out = signed_remainder(positive_residue(a, m), m, b.i < 0);
        return true;
    }
#ifdef BANG_USE_GMP
    uint64_t magnitude = magnitude_i64(b.i);
    if (magnitude > ULONG_MAX) return false;
    auto limb = static_cast<unsigned long>(magnitude);
    Big n;
    if (op == BinaryOp::Multiply) {
        mpz_mul_ui(n.get_mpz_t(), lhs.get_mpz_t(), limb);
        if (b.i < 0) mpz_neg(n.get_mpz_t(), n.get_mpz_t());
    } else if ((op == BinaryOp::Add) == (b.i >= 0)) mpz_add_ui(n.get_mpz_t(), lhs.get_mpz_t(), limb);
    else mpz_sub_ui(n.get_mpz_t(), lhs.get_mpz_t(), limb);
    out = vm.integer(std::move(n));
#else
    if (op == BinaryOp::Add) out = vm.integer(Big(lhs + b.i));
    else if (op == BinaryOp::Subtract) out = vm.integer(Big(lhs - b.i));
    else out = vm.integer(Big(lhs * b.i));
#endif
    return true;
}
}
