#include "edits.hpp"
#include "unicode.hpp"
#include <bit>
#include <cstdio>
#include <limits>

namespace bang {
    Obj::Obj(Tag k, uint64_t id):kind(k), uid(id){}
    Obj::~Obj() = default;
    // Validate at external input boundaries. Random access also builds an
    // offset table, while sequential readers only need the byte cursor.
    template<class Visit> static void scan_utf8(std::string_view s, Visit visit) {
        for (size_t i = 0; i < s.size();) {
            visit(i);
            auto c = static_cast<unsigned char>(s[i]);
            if (c < 128) { ++i; continue; }
            unsigned n = c >= 0xc2 && c <= 0xdf ? 2 : c >= 0xe0 && c <= 0xef ? 3 :
                         c >= 0xf0 && c <= 0xf4 ? 4 : 0;
            if (!n || n > s.size()-i) throw std::invalid_argument("input cannot be decoded using the expected encoding");
            uint32_t cp = c & ((1u << (7-n))-1);
            for (unsigned j = 1; j < n; ++j) {
                auto next = static_cast<unsigned char>(s[i+j]);
                if ((next & 192) != 128) throw std::invalid_argument("input cannot be decoded using the expected encoding");
                cp = (cp << 6) | (next & 63);
            }
            if ((n == 3 && cp < 2048) || (n == 4 && cp < 65536) || cp > 0x10ffff ||
                (cp >= 0xd800 && cp <= 0xdfff)) throw std::invalid_argument("input cannot be decoded using the expected encoding");
            i += n;
        }
    }
    void validate_utf8(std::string_view s) { scan_utf8(s, [](size_t) {}); }
    std::vector<size_t> utf8_offsets(std::string_view s) {
        std::vector<size_t> offsets;
        scan_utf8(s, [&](size_t p) { offsets.push_back(p); });
        offsets.push_back(s.size());
        return offsets;
    }
    void String::validate() const {
        if (!validated) { validate_utf8(text); validated = true; }
    }
    const std::vector<size_t>& String::chars() const {
        if (offsets.empty()) { offsets = utf8_offsets(text); validated = true; }
        return offsets;
    }
    std::string type_name(Value v) {
        switch (v.tag) {
            case Tag::None:return "none";
            case Tag::Bool:return "boolean";
            case Tag::Int:case Tag::BigInt:case Tag::Float:return "number";
            case Tag::String:return "string";
            case Tag::Array:return "array";
            case Tag::Dict:return "dictionary";
            case Tag::Set:return "set";
            case Tag::Frozen:return "frozen set";
            case Tag::Schema:return "record constructor";
            case Tag::Record:return "record";
            case Tag::Function:return "function";
            case Tag::Builtin:return "builtin function";
            case Tag::Slice:return "slice";
            case Tag::Error:return "error";
            case Tag::Edit:return "edit";
            case Tag::Receipt:return "edit receipt";
            case Tag::Result:return "edit result";
            case Tag::Heap:return "heap";
            case Tag::Deque:return "deque";
            default:return "value";
        }
    }
    Big as_big(Value v) {
        if (v.tag == Tag::BigInt)return v.as<BigInteger>()->value;
        if (v.tag == Tag::Float)return big_from_double(v.d);
        return big_i64(v.i);
    }
    double as_double(Value v) {
        return v.tag == Tag::Float?v.d:v.tag == Tag::BigInt?big_double(v.as<BigInteger>()->value):double(v.i);
    }
    bool callable(Value v) {
        return v.tag == Tag::Function || v.tag == Tag::Builtin || v.tag == Tag::Schema || (v.tag == Tag::Error && v.as<Error>()->constructor);
    }
    bool plain_truth(Value v) {
        switch (v.tag) {
            case Tag::None:case Tag::Unbound:case Tag::Absent:return false;
            case Tag::Int:case Tag::Bool:return v.i != 0;
            case Tag::Float:return v.d != 0;
            case Tag::BigInt:return v.as<BigInteger>()->value != 0;
            case Tag::String:return !v.as<String>()->text.empty();
            case Tag::Array:case Tag::Set:case Tag::Frozen:return !v.as<Sequence>()->values.empty();
            case Tag::Dict:return !v.as<Mapping>()->entries.empty();
            case Tag::Edit:return !v.as<Plan>()->error;
            case Tag::Result:return v.as<Result>()->ok;
            default:return true;
        }
    }
    bool hashable(Value v) {
        if (v.tag == Tag::Array || v.tag == Tag::Dict || v.tag == Tag::Set || v.tag == Tag::Edit || v.tag == Tag::Slice)return false;
        return true;
    }
    static int numeric_compare(Value a, Value b) {
        if (a.tag != Tag::Float && b.tag != Tag::Float) {
            if (a.tag != Tag::BigInt && b.tag != Tag::BigInt)return (a.i>b.i)-(a.i<b.i);
            Big x = as_big(a), y = as_big(b);
            return (x>y)-(x<y);
        }
        if (a.tag == Tag::Float && b.tag == Tag::Float)return (a.d>b.d)-(a.d<b.d);
        Value i = a.tag == Tag::Float?b:a;
        double d = a.tag == Tag::Float?a.d:b.d;
        Big x = as_big(i), trunc = big_from_double(d);
        int result = (x>trunc)-(x<trunc);
        if (!result && d != std::trunc(d))result = d>0?-1:1;
        return a.tag == Tag::Float?-result:result;
    }
    bool equal(Value a, Value b) {
        if (a.number() && b.number())return numeric_compare(a, b) == 0;
        if (a.tag == b.tag) {
            if (!a.heap() || a.obj == b.obj)return true;
            if (a.tag == Tag::String)return a.as<String>()->text == b.as<String>()->text;
            if (a.tag == Tag::Error)return true;
            if (a.tag == Tag::Function || a.tag == Tag::Builtin || a.tag == Tag::Record || a.tag == Tag::Schema || a.tag == Tag::Receipt || a.tag == Tag::Result)return false;
        }
        struct Work {
            Value a, b;
            bool leave = false;
        };
        std::vector<Work>todo{{a, b, false}};
        std::set<std::pair<Obj*, Obj*>>active;
        while (!todo.empty()) {
            auto work = todo.back();
            todo.pop_back();
            auto x = work.a, y = work.b;
            if (work.leave) {
                active.erase({x.obj, y.obj});
                continue;
            }
            if (x.number() && y.number()) {
                if (numeric_compare(x, y))return false;
                continue;
            }
            if ((x.tag == Tag::Set || x.tag == Tag::Frozen) && (y.tag == Tag::Set || y.tag == Tag::Frozen)) {
                const auto&u = x.as<Sequence>()->values;
                const auto&v = y.as<Sequence>()->values;
                if (u.size() != v.size())return false;
                for (auto k:u)if (!y.as<Sequence>()->contains(k))return false;
                continue;
            }
            if (x.tag != y.tag)return false;
            if (!x.heap() || x.obj == y.obj)continue;
            if (x.tag == Tag::String) {
                if (x.as<String>()->text != y.as<String>()->text)return false;
            }
            else if (x.tag == Tag::Error)continue;
            else if (x.tag == Tag::Edit) {
                if (!plans_equal(*x.as<Plan>(), *y.as<Plan>()))return false;
            }
            else if (x.tag == Tag::Array) {
                if (!active.emplace(x.obj, y.obj).second)throw std::invalid_argument("maximum recursion depth exceeded in comparison");
                auto&u = x.as<Sequence>()->values;
                auto&v = y.as<Sequence>()->values;
                if (u.size() != v.size())return false;
                todo.push_back({x, y, true});
                for (size_t j = u.size(); j-->0; )todo.push_back({u[j], v[j], false});
            } else if (x.tag == Tag::Dict) {
                if (!active.emplace(x.obj, y.obj).second)throw std::invalid_argument("maximum recursion depth exceeded in comparison");
                auto*u = x.as<Mapping>();
                auto*v = y.as<Mapping>();
                if (u->entries.size() != v->entries.size())return false;
                todo.push_back({x, y, true});
                for (auto[k, val]:u->entries) {
                    auto got = v->get(k);
                    if (!got)return false;
                    todo.push_back({val, *got, false});
                }
            } else return false;
        }
        return true;
    }
    bool state_same(Value a, Value b) {
        if (a.tag != b.tag)return false;
        if (a.tag == Tag::Int || a.tag == Tag::Bool)return a.i == b.i;
        if (a.tag == Tag::Float)return a.d == b.d;
        if (a.tag == Tag::None || a.tag == Tag::Absent || a.tag == Tag::Unbound)return true;
        if (a.obj == b.obj)return true;
        if (a.tag == Tag::String)return a.as<String>()->text == b.as<String>()->text;
        if (a.tag == Tag::BigInt)return a.as<BigInteger>()->value == b.as<BigInteger>()->value;
        if (a.tag == Tag::Frozen)return equal(a, b);
        return false;
    }
    size_t hash_value(Value v) {
        if (!hashable(v))throw std::invalid_argument("unhashable "+type_name(v));
        if (v.number()) {
            constexpr uint64_t modulus = (uint64_t(1)<<61)-1;
            if (v.tag == Tag::Float && std::trunc(v.d) != v.d) {
                int exponent = 0;
                double m = std::frexp(v.d, &exponent);
                bool negative = m<0;
                if (negative)m = -m;
                uint64_t x = 0;
                while (m) {
                    x = ((x<<28)&modulus)|(x>>(61-28));
                    m *= 268435456.0;
                    exponent -= 28;
                    auto y = uint64_t(m);
                    m -= double(y);
                    x += y;
                    if (x >= modulus)x -= modulus;
                }
                exponent = exponent >= 0?exponent%61:60-((-1-exponent)%61);
                x = ((x<<exponent)&modulus)|(x>>(61-exponent));
                if (negative)x = 0-x;
                return size_t(x == UINT64_MAX?UINT64_MAX-1:x);
            }
            uint64_t magnitude;
            bool negative;
            if (v.tag != Tag::BigInt && v.tag != Tag::Float) {
                negative = v.i<0;
                magnitude = negative?uint64_t(0)-uint64_t(v.i):uint64_t(v.i);
                magnitude%=modulus;
            }
            else {
                Big n = as_big(v);
                negative = n<0;
                if (negative)n = -n;
                Big remainder = n%big_i64(int64_t(modulus));
                magnitude = uint64_t(big_int64(remainder));
            }
            uint64_t result = negative?uint64_t(0)-magnitude:magnitude;
            return size_t(result == UINT64_MAX?UINT64_MAX-1:result);
        }
        if (v.tag == Tag::String)return std::hash<std::string>{}(v.as<String>()->text)^0x5f356495;
        if (v.tag == Tag::Error)return 0xe220;
        if (v.tag == Tag::None)return 0x4e6f6e65;
        if (v.tag == Tag::Frozen) {
            auto*s = v.as<Sequence>();
            if (s->frozen_hash)return *s->frozen_hash;
            uint64_t h = 0;
            for (auto x:v.as<Sequence>()->values) {
                uint64_t k = hash_value(x);
                h ^= ((k^89869747ull)^(k<<16))*3644798167ull;
            }
            h ^= (v.as<Sequence>()->values.size()+1)*1927868237ull;
            h ^= (h>>11)^(h>>25);
            h = h*69069ull+907133923ull;
            s->frozen_hash = size_t(h == UINT64_MAX?590923713ull:h);
            return *s->frozen_hash;
        }
        return size_t(v.obj->uid*11400714819323198485ull);
    }
    bool Sequence::contains(Value v)const{if (!members)members.emplace(values.begin(), values.end()); return members->contains(v); }
    void normalize_set(Sequence*set) {
        set->invalidate();
        if (set->kind != Tag::Set && set->kind != Tag::Frozen)return;
        std::vector<int64_t> table(8, -1);
        auto insert = [&](size_t value_index) {
            uint64_t hash = hash_value(set->values[value_index]), perturb = hash;
            size_t mask = table.size()-1, index = size_t(hash)&mask;
            for (; ; ) {
                size_t probes = index+9 <= mask?9:0;
                for (size_t p = 0; p <= probes; ++p)if (table[index+p]<0) {
                    table[index+p] = int64_t(value_index);
                    return;
                }
                perturb>>=5;
                index = (index*5+1+size_t(perturb))&mask;
            }
        };
        size_t used = 0;
        for (size_t i = 0; i<set->values.size(); ++i) {
            insert(i);
            ++used;
            if (used*5 >= (table.size()-1)*3) {
                size_t minimum = used*(used>50000?2:4), size = 8;
                while (size <= minimum)size *= 2;
                auto old = std::move(table);
                table.assign(size, -1);
                for (auto entry:old)if (entry >= 0)insert(size_t(entry));
            }
        }
        std::vector<Value>ordered;
        ordered.reserve(used);
        for (auto index:table)if (index >= 0)ordered.push_back(set->values[size_t(index)]);
        set->values = std::move(ordered);
    }
    void Mapping::rebuild() {
        lookup.clear();
        lookup.reserve(entries.size());
        for (size_t i = 0; i<entries.size(); ++i)lookup.emplace(entries[i].first, i);
    }
    Value& Mapping::entry(Value key, Value initial) {
        auto [it, inserted] = lookup.try_emplace(key, entries.size());
        if (inserted) {
            try { entries.emplace_back(key, initial); }
            catch (...) { lookup.erase(it); throw; }
            ++mutation;
        }
        return entries[it->second].second;
    }
    std::optional<Value> Mapping::get(Value k)const{auto found = lookup.find(k); if (found == lookup.end())return std::nullopt; return entries[found->second].second; }
    std::string python_type(Value v) {
        switch (v.tag) {
            case Tag::Int:case Tag::BigInt:return "int";
            case Tag::Bool:return "bool";
            case Tag::Float:return "float";
            case Tag::Array:return "list";
            case Tag::Dict:return "dict";
            case Tag::String:return "str";
            case Tag::Set:return "set";
            case Tag::Frozen:return "frozenset";
            case Tag::None:return "NoneType";
            case Tag::Function:return "runtime_function";
            case Tag::Record:return "runtime_instance";
            default:return type_name(v);
        }
    }
    int compare(Value a, Value b) {
        if (a.number() && b.number())return numeric_compare(a, b);
        if (a.tag == Tag::String && b.tag == Tag::String) {
            const auto& x = a.as<String>()->text;
            const auto& y = b.as<String>()->text;
            return (x>y)-(x<y);
        }
        throw std::invalid_argument("values do not support ordering");
    }
    bool ordered(Value a, Value b, std::string_view op) {
        auto relation = [&](int c) {
            return op == "<"?c<0:op == "<="?c <= 0:op == ">"?c>0:c >= 0;
        };
        while (a.tag == Tag::Array && b.tag == Tag::Array) {
            const auto& x = a.as<Sequence>()->values;
            const auto& y = b.as<Sequence>()->values;
            size_t length = std::min(x.size(), y.size());
            size_t i = 0;
            while (i<length && equal(x[i], y[i]))++i;
            if (i == length)return relation((x.size()>y.size())-(x.size()<y.size()));
            a = x[i];
            b = y[i];
        }
        if ((a.number() && b.number()) || (a.tag == Tag::String && b.tag == Tag::String))return relation(compare(a, b));
        if ((a.tag == Tag::Set || a.tag == Tag::Frozen) && (b.tag == Tag::Set || b.tag == Tag::Frozen)) {
            if (op == ">" || op == ">=")std::swap(a, b);
            auto* left = a.as<Sequence>();
            auto* right = b.as<Sequence>();
            if (left->values.size()>right->values.size() || ((op == "<" || op == ">") && left->values.size() == right->values.size()))return false;
            for (auto item:left->values)if (!right->contains(item))return false;
            return true;
        }
        throw std::invalid_argument("'"+std::string(op)+"' not supported between instances of '"+ python_type(a)+"' and '"+python_type(b)+"'");
    }
    uint32_t decode_codepoint(std::string_view text, size_t start, size_t end) {
        unsigned n = unsigned(end-start), first = uint8_t(text[start]);
        uint32_t result = n == 1?first:first&((1u<<(7-n))-1);
        for (size_t i = start+1; i<end; ++i)result = (result<<6)|(uint8_t(text[i])&63);
        return result;
    }
    std::string strip_unicode(std::string_view text, bool trailing_only) {
        auto offsets = utf8_offsets(text);
        size_t start = 0, end = offsets.size()-1;
        auto space = [&](size_t pos) {
            return unicode_space(decode_codepoint(text, offsets[pos], offsets[pos+1]));
        };
        if (!trailing_only)while (start<end && space(start))++start;
        while (start<end && space(end-1))--end;
        return std::string(text.substr(offsets[start], offsets[end]-offsets[start]));
    }
    std::string py_quote(std::string_view text) {
        char quote = text.find('\'') != text.npos && text.find('"') == text.npos?'"':'\'';
        std::string out(1, quote);
        constexpr char hex[] = "0123456789abcdef";
        auto offsets = utf8_offsets(text);
        for (size_t i = 1; i<offsets.size(); ++i) {
            size_t start = offsets[i-1], end = offsets[i];
            uint32_t cp = decode_codepoint(text, start, end);
            if (cp == uint32_t(quote) || cp == '\\') {
                out += '\\';
                out += char(cp);
            }
            else if (cp == '\n')out += "\\n";
            else if (cp == '\r')out += "\\r";
            else if (cp == '\t')out += "\\t";
            else if (!unicode_printable(cp)) {
                int width = cp <= 255?2:cp <= 65535?4:8;
                out += '\\';
                out += width == 2?'x':width == 4?'u':'U';
                for (int j = width-1; j >= 0; --j)out += hex[(cp>>(j*4))&15];
            } else out.append(text.substr(start, end-start));
        }
        return out+quote;
    }
    static std::string float_string(double d) {
        char buffer[128];
        auto r = std::to_chars(buffer, buffer+128, d, std::chars_format::general);
        std::string s(buffer, r.ptr);
        size_t e = s.find('e');
        if (e != s.npos) {
            int exp = std::stoi(s.substr(e+1));
            std::string mantissa = s.substr(0, e);
            if (exp >= -4 && exp<16) {
                bool neg = mantissa[0] == '-';
                if (neg)mantissa.erase(0, 1);
                size_t dot = mantissa.find('.');
                if (dot != mantissa.npos)mantissa.erase(dot, 1);
                int point = exp+1;
                if (point <= 0)s = "0."+std::string(-point, '0')+mantissa;
                else if (size_t(point) >= mantissa.size())s = mantissa+std::string(size_t(point)-mantissa.size(), '0')+".0";
                else {
                    s = mantissa;
                    s.insert(size_t(point), ".");
                }
                if (neg)s = '-'+s;
            } else {
                s = mantissa+'e'+(exp<0?'-':'+');
                int n = std::abs(exp);
                if (n<10)s += '0';
                s += std::to_string(n);
            }
        }
        if (s.find_first_of(".e") == s.npos)s += ".0";
        return s;
    }
    std::string format(Value root, bool quoted) {
        struct Task {
            Value v;
            std::string text;
            bool quote = false, leave = false;
        };
        std::vector<Task>tasks{{root,{}, quoted, false}};
        std::unordered_set<Obj*>active;
        std::string out;
        auto text = [&](std::string s) {
            tasks.push_back({{}, std::move(s), false, false});
        };
        while (!tasks.empty()) {
            auto task = std::move(tasks.back());
            tasks.pop_back();
            if (task.leave) {
                active.erase(task.v.obj);
                continue;
            }
            if (!task.text.empty()) {
                out += task.text;
                continue;
            }
            Value v = task.v;
            switch (v.tag) {
                case Tag::None:out += "none";
                break;
                case Tag::Absent:out += "<absent>";
                break;
                case Tag::Unbound:out += "<object>";
                break;
                case Tag::Int:case Tag::Bool:out += std::to_string(v.i);
                break;
                case Tag::Float:out += float_string(v.d);
                break;
                case Tag::BigInt: {
                    auto s = big_string(v.as<BigInteger>()->value);
                    if (s.size()-(s[0] == '-')>4300)throw std::invalid_argument("Exceeds the limit (4300 digits) for integer string conversion; use sys.set_int_max_str_digits() to increase the limit");
                    out += s;
                    break;
                }
                case Tag::String:out += task.quote?py_quote(v.as<String>()->text):v.as<String>()->text;
                break;
                case Tag::Function: {
                    auto*f = v.as<Function>();
                    out += f->name.empty()?"<anonymous fn at line "+std::to_string(f->line)+">":"<fn "+f->name+">";
                    break;
                }
                case Tag::Builtin:out += "<builtin "+v.as<Builtin>()->name+">";
                break;
                case Tag::Heap:out += "<Heap>";
                break;
                case Tag::Deque:out += "<Deque>";
                break;
                case Tag::Schema: {
                    auto*s = v.as<Schema>();
                    out += "<data "+s->name+" [";
                    for (size_t i = 0; i<s->fields.size(); ++i) {
                        if (i)out += ", ";
                        out += s->fields[i];
                    }
                    out += "]>";
                    break;
                }
                case Tag::Error: {
                    auto*e = v.as<Error>();
                    out += e->constructor?"error":"error{"+py_quote(e->message)+"}";
                    break;
                }
                case Tag::Edit:case Tag::Receipt:case Tag::Result:out += format_edit(v);
                if (v.tag == Tag::Edit && !v.as<Plan>()->error && !task.quote && !v.as<Plan>()->writes.empty())tasks.push_back({change_values(*v.as<Plan>()->owner, *v.as<Plan>()),{}, true, false});
                break;
                case Tag::Array:case Tag::Dict:case Tag::Set:case Tag::Frozen:case Tag::Record: {
                    std::string open = v.tag == Tag::Array?"[":v.tag == Tag::Frozen?"frozen{":v.tag == Tag::Record?v.as<Record>()->schema->name+"{":"{";
                    std::string close = v.tag == Tag::Array?"]":"}";
                    if (active.contains(v.obj)) {
                        out += open+"..."+close;
                        break;
                    }
                    if (v.tag == Tag::Set && v.as<Sequence>()->values.empty()) {
                        out += "set()";
                        break;
                    }
                    active.insert(v.obj);
                    out += open;
                    tasks.push_back({v,{}, false, true});
                    text(close);
                    if (v.tag == Tag::Dict) {
                        auto&items = v.as<Mapping>()->entries;
                        for (size_t i = items.size(); i-->0; ) {
                            tasks.push_back({items[i].second,{}, true, false});
                            text(": ");
                            tasks.push_back({items[i].first,{}, true, false});
                            if (i)text(", ");
                        }
                    }
                    else if (v.tag == Tag::Record) {
                        auto*r = v.as<Record>();
                        for (size_t i = r->fields.size(); i-->0; ) {
                            tasks.push_back({r->fields[i],{}, true, false});
                            text(r->schema->fields[i]+"=");
                            if (i)text(", ");
                        }
                    }
                    else {
                        auto&items = v.as<Sequence>()->values;
                        for (size_t i = items.size(); i-->0; ) {
                            tasks.push_back({items[i],{}, true, false});
                            if (i)text(", ");
                        }
                    }
                    break;
                }
                default:out += "<value>";
            }
        }
        return out;
    }
    std::string diagnostic(Value v) {
        if (v.tag == Tag::String) {
            auto*p = v.as<String>();
            auto&ch = p->chars();
            size_t n = std::min<size_t>(60, ch.size()-1);
            return py_quote(p->text.substr(0, ch[n]))+(ch.size()>61?"...":"");
        }
        if (v.number()) {
            if (v.tag == Tag::BigInt && big_bits(v.as<BigInteger>()->value)>256)return "<large integer>";
            return format(v);
        }
        return '<'+type_name(v)+'>';
    }
    std::array<int64_t, 3> slice_indices(const Slice*s, size_t length) {
        auto clamp_integer = [](Value v) {
            Big b = as_big(v);
            if (b>big_i64(INT64_MAX))return INT64_MAX;
            if (b<big_i64(INT64_MIN))return INT64_MIN;
            return big_int64(b);
        };
        int64_t n = int64_t(length), step = (s->mask&4)?clamp_integer(s->bounds[2]):1;
        if (step == 0)throw std::invalid_argument("slice step cannot be zero");
        int64_t lo = step<0?-1:0, hi = step<0?n-1:n;
        auto bound = [&](int part, int64_t fallback) {
            if (!(s->mask&(1<<part)))return fallback;
            int64_t x = clamp_integer(s->bounds[part]);
            if (x<0)x = x< -n?lo:x+n;
            return std::clamp(x, lo, hi);
        };
        return {bound(0, step<0?n-1:0), bound(1, step<0?-1:n), step};
    }
}

