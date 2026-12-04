#pragma once
#include <cmath>
#include <climits>
#include <cstdint>
#include <limits>
#include <string>
#ifdef BANG_USE_GMP
#include <gmpxx.h>
#else
#include <boost/multiprecision/cpp_int.hpp>
#endif
namespace bang {
#ifdef BANG_USE_GMP
    using Big = mpz_class;
    inline Big big_parse(const std::string&s, int base = 10) {
        Big n;
        if (n.set_str(s, base))throw std::invalid_argument("invalid integer");
        return n;
    }
    inline std::string big_string(const Big& n) {
        return n.get_str();
    }
    inline unsigned big_bits(const Big& n) {
        return n == 0?0:unsigned(mpz_sizeinbase(n.get_mpz_t(), 2));
    }
#else
    using Big = boost::multiprecision::cpp_int;
    inline Big big_parse(const std::string&s, int base = 10) {
        Big n = 0;
        bool neg = false;
        size_t p = 0;
        if (s.size() && (s[0] == '-' || s[0] == '+'))neg = s[p++] == '-';
        for (; p<s.size(); ++p) {
            char c = s[p];
            int d = c >= '0' && c <= '9'?c-'0':c >= 'a' && c <= 'z'?c-'a'+10:c >= 'A' && c <= 'Z'?c-'A'+10:-1;
            if (d<0 || d >= base)throw std::invalid_argument("invalid integer");
            n *= base;
            n += d;
        }
        return neg?-n:n;
    }
    inline std::string big_string(const Big& n) {
        return n.convert_to<std::string>();
    }
    inline unsigned big_bits(const Big& n) {
        return n == 0?0:boost::multiprecision::msb(n<0?Big(-n):n)+1;
    }
#endif
    inline Big big_i64(int64_t n) {
#if defined(BANG_USE_GMP) && LONG_MAX < INT64_MAX
        return big_parse(std::to_string(n));
#else
        return Big(n);
#endif
    }
    inline bool big_fits(const Big& n) {
        static const Big lo = big_parse("-9223372036854775808"), hi = big_parse("9223372036854775807");
        return n >= lo && n <= hi;
    }
    inline int64_t big_int64(const Big& n) {
#ifdef BANG_USE_GMP
#if LONG_MAX >= INT64_MAX
        return int64_t(n.get_si());
#else
        return std::stoll(big_string(n));
#endif
#else
        return n.convert_to<int64_t>();
#endif
    }
    inline Big big_from_double(double d) {
        if (d == 0)return Big(0);
        int exponent;
        double mantissa = std::frexp(std::fabs(d), &exponent);
        Big n = big_i64(int64_t(std::ldexp(mantissa, 53)));
        if (exponent >= 53)n<<=exponent-53;
        else n>>=53-exponent;
        return d<0?Big(-n):n;
    }
    inline double big_double(const Big& value) {
        if (value == 0)return 0.0;
        bool negative = value<0;
        Big n = negative?Big(-value):value;
        unsigned bits = big_bits(n);
        if (bits>1024)return negative?-std::numeric_limits<double>::infinity():std::numeric_limits<double>::infinity();
        if (bits <= 53) {
            double result = double(big_int64(n));
            return negative?-result:result;
        }
        unsigned shift = bits-53;
        Big top = n>>shift, remainder = n-(top<<shift), half = Big(1)<<(shift-1);
        if (remainder>half || (remainder == half && (top%2) != 0))++top;
        double result = std::ldexp(double(big_int64(top)), int(shift));
        return negative?-result:result;
    }
    inline double big_ratio(Big numerator, Big denominator) {
        bool negative = (numerator<0) != (denominator<0);
        if (numerator<0)numerator = -numerator;
        if (denominator<0)denominator = -denominator;
        if (numerator == 0)return negative?-0.0:0.0;
        int64_t exponent = int64_t(big_bits(numerator))-int64_t(big_bits(denominator));
        if (exponent >= 0) {
            if (numerator<(denominator<<unsigned(exponent)))--exponent;
        }
        else if ((numerator<<unsigned(-exponent))<denominator)--exponent;
        if (exponent>1023)throw std::overflow_error("integer division result too large for a float");
        if (exponent< -1075)return negative?-0.0:0.0;
        int shift = exponent< -1022?-1074:int(exponent)-52;
        if (shift<0)numerator<<=unsigned(-shift);
        else denominator<<=unsigned(shift);
        Big q = numerator/denominator, remainder = numerator%denominator;
        Big twice = remainder*2;
        if (twice>denominator || (twice == denominator && (q%2) != 0))++q;
        double result = std::ldexp(double(big_int64(q)), shift);
        if (!std::isfinite(result))throw std::overflow_error("integer division result too large for a float");
        return negative?-result:result;
    }
}

