#include "edits.hpp"
#include "numeric.hpp"
#include "builtin_catalog.hpp"
#include "stdlib.hpp"
#include <cerrno>
#include <cstdlib>
#include <numeric>

namespace bang {
    static bool is_iterable(Value v) {
        return v.tag == Tag::Array || v.tag == Tag::Dict || v.tag == Tag::Set || v.tag == Tag::Frozen || v.tag == Tag::String;
    }
    Bound VM::bind_builtin(const Builtin& builtin, const std::vector<Value>&args, const std::vector<int>&labels, Span span) {
        const auto& name = builtin.name;
        const auto& spec = builtin.signature;
        std::span<const std::string> parameters = spec.parameters;
        const auto& options = spec.options;
        std::vector<Value>pos;
        Bound out;
        bool named = false;
        for (size_t i = 0; i<args.size(); ++i) {
            int label = labels.empty()?-1:labels[i];
            if (label<0) {
                if (named)fail("positional arguments must precede named arguments", span);
                pos.push_back(args[i]);
                continue;
            }
            named = true;
            std::string original = module.names[label], key = original;
            for (const auto& [from, to] : spec.aliases) if (from == key) {
                key = to;
                break;
            }
            if (std::find(parameters.begin(), parameters.end(), key) == parameters.end() && std::find(options.begin(), options.end(), key) == options.end()) {
                std::string allowed;
                for (auto&v:parameters) {
                    if (!allowed.empty())allowed += ", ";
                    allowed += v;
                }
                for (auto&v:options) {
                    if (!allowed.empty())allowed += ", ";
                    allowed += v;
                }
                fail(name+" has no option '"+original+"'; allowed parameters: "+allowed, span);
            }
            if (out.has(key))fail(name+" received multiple values for '"+key+"'", span);
            out.values.emplace(key, args[i]);
        }
        if ((name == "map" || name == "filter" || name == "reduce") && pos.size() >= 2 && !out.has("input") && callable(pos[0]) && is_iterable(pos[1]))std::swap(pos[0], pos[1]);
        if (spec.variadic) {
            if (!pos.empty() && out.has("input"))fail(name+" received multiple values for 'input'", span);
            out.items = pos.empty()?(out.has("input")?std::vector<Value>{out.get("input")}:std::vector<Value>{}):pos;
            if (pos.size() == 1)out.values["input"] = pos[0];
        } else {
            static const std::array<std::string, 3> range_parameters{"start", "input", "step"};
            if (name == "range" && pos.size()>1) parameters = range_parameters;
            if (pos.size()>parameters.size()) {
                if (name == "sum" || name == "set")fail(name+" expects one iterable input; put the values in an array", span);
                fail(name+" received too many positional arguments (expected at most "+std::to_string(parameters.size())+", got "+std::to_string(pos.size())+")", span);
            }
            for (size_t i = 0; i<pos.size(); ++i) {
                if (out.has(parameters[i]))fail(name+" received multiple values for '"+parameters[i]+"'", span);
                out.values[parameters[i]] = pos[i];
            }
        }
        for (const auto& key : spec.required) {
            if (!out.has(key) && !(key == "input" && spec.variadic && !out.items.empty()))fail(name+" is missing required argument '"+key+"'", span);
        }
        return out;
    }
    std::vector<Value> VM::iterable(const std::string&name, Value input, Span span) {
        if (input.tag == Tag::Array || input.tag == Tag::Set || input.tag == Tag::Frozen)return input.as<Sequence>()->values;
        if (input.tag == Tag::Dict) {
            std::vector<Value>out;
            out.reserve(input.as<Mapping>()->entries.size());
            for (auto[k, _]:input.as<Mapping>()->entries)out.push_back(k);
            return out;
        }
        if (input.tag == Tag::String) {
            auto*s = input.as<String>();
            auto&ch = s->chars();
            std::vector<Value>out;
            out.reserve(ch.size()-1);
            for (size_t i = 1; i<ch.size(); ++i)out.push_back(character(std::string_view(s->text).substr(ch[i-1], ch[i]-ch[i-1])));
            return out;
        }
        fail(name+" expects an iterable input (got "+type_name(input)+")", span);
    }
    std::vector<Value> VM::aggregate(const std::string&name, const Bound&bound, Span span) {
        if (bound.items.size()>1)return bound.items;
        Value v = bound.items.at(0);
        return is_iterable(v)?iterable(name, v, span):std::vector<Value>{v};
    }
    static bool decimal_float(std::string_view text) {
        size_t pos = 0;
        if (!text.empty() && (text.front() == '-' || text.front() == '+'))++pos;
        auto digit = [&]() {
            return pos<text.size() && text[pos] >= '0' && text[pos] <= '9';
        };
        size_t digits = 0;
        while (digit()) {
            ++pos;
            ++digits;
        }
        if (pos<text.size() && text[pos] == '.') {
            ++pos;
            while (digit()) {
                ++pos;
                ++digits;
            }
        }
        if (!digits)return false;
        if (pos<text.size() && (text[pos] == 'e' || text[pos] == 'E')) {
            ++pos;
            if (pos<text.size() && (text[pos] == '+' || text[pos] == '-'))++pos;
            if (!digit())return false;
            while (digit())++pos;
        }
        return pos == text.size();
    }
    static std::string io_message(int code) {
        switch (code) {
            case ENOENT:return "file or parent directory does not exist";
            case EACCES:case EPERM:return "permission denied";
            case EISDIR:return "path refers to a directory, not a file";
            case ENOTDIR:return "a parent path component is not a directory";
            case ENAMETOOLONG:return "path is too long";
            case ENOSPC:return "no space left on the device";
            case EROFS:return "filesystem is read-only";
            case EMFILE:case ENFILE:return "too many open files";
            case ELOOP:return "too many symbolic links";
            case EINVAL:return "invalid path or stream operation";
            default:return "I/O operation failed";
        }
    }
    static std::string normalized_lines(std::string_view in) {
        std::string out;
        out.reserve(in.size());
        for (size_t i = 0; i<in.size(); ++i) {
            if (in[i] == '\r') {
                out += '\n';
                if (i+1<in.size() && in[i+1] == '\n')++i;
            } else out += in[i];
        }
        return out;
    }
    std::optional<Value> VM::start_builtin(const Builtin& builtin, Bound bound, Span span) {
        const auto& name = builtin.name;
        const auto& spec = builtin.signature;
        if (context) {
            if (spec.outside_edits)fail(name+" is not allowed while staging an edit", span);
            if (name == "conflicts" && !bound.has("other"))fail("current-state conflict queries must run outside edit staging", span);
        }
        for (const auto& flag : spec.booleans)if (bound.has(flag)) {
            Value v = bound.get(flag);
            if (!v.integral() || !equal(v, Value::integer(0)) && !equal(v, Value::integer(1)))fail(name+" option '"+flag+"' must be true or false (1 or 0)", span);
        }
        for (const auto& flag : spec.callbacks)if (bound.has(flag) && !callable(bound.get(flag)))fail(name+" option '"+flag+"' must be callable", span);
        if (spec.standard) return standard_builtin({*this, name, bound, span});
        Value input = bound.get("input");
        auto flag = [&](const std::string&n, bool d = false) {
            return bound.has(n)?plain_truth(bound.get(n)):d;
        };
        if (name == "print") {
            Value sep = bound.get("sep", string(" ")), ending = bound.get("end", string("\n"));
            if (sep.tag != Tag::String || ending.tag != Tag::String)fail("print options 'sep' and 'end' must be strings", span);
            auto values = bound.items;
            if (flag("spread") && !values.empty()) {
                if (values.size() != 1)fail("print with spread=true needs one iterable input", span);
                values = iterable("print", values[0], span);
            }
            std::string output;
            for (size_t i = 0; i<values.size(); ++i) {
                if (i)output += sep.as<String>()->text;
                output += format(values[i]);
            }
            std::cout<<output<<ending.as<String>()->text;
            if (flag("flush"))std::cout.flush();
            return Value();
        }
        if (name == "len" && !bound.has("where")) {
            if (input.tag == Tag::Heap || input.tag == Tag::Deque) {
                if (context)fail("len on a heap or deque is not allowed while staging an edit", span);
                return Value::integer(int64_t(input.tag == Tag::Heap ? input.as<HeapObject>()->entries.size()
                    : input.as<DequeObject>()->items.size()));
            }
            if (input.tag == Tag::Edit)return Value::integer(int64_t(input.as<Plan>()->writes.size()));
            if (input.tag == Tag::Receipt)return Value::integer(int64_t(input.as<Receipt>()->plan->writes.size()));
            if (!is_iterable(input))fail("len expects an iterable input (got "+type_name(input)+")", span);
            return Value::integer(int64_t(input.tag == Tag::String?input.as<String>()->chars().size()-1:input.tag == Tag::Dict?input.as<Mapping>()->entries.size():input.as<Sequence>()->values.size()));
        }
        if (name == "int") {
            Value base = bound.get("base", Value::integer(10));
            if (!base.integral() || !(equal(base, Value::integer(0)) || (as_big(base) >= 2 && as_big(base) <= 36)))fail("int base must be 0 or an integer from 2 through 36", span);
            int radix = int(big_int64(as_big(base)));
            if (input.number()) {
                if (radix != 10)fail("int bases other than 10 require a string input", span);
                return input.tag == Tag::Float?integer(big_from_double(input.d)):integer(as_big(input));
            }
            if (input.tag != Tag::String)fail("int expects a number or integer string (got "+type_name(input)+")", span);
            std::string text = strip_unicode(input.as<String>()->text);
            size_t pos = (!text.empty() && (text[0] == '-' || text[0] == '+'))?1:0;
            bool negative = pos && text[0] == '-';
            int prefix = 0;
            if (text.size() >= pos+2 && text[pos] == '0') {
                char c = text[pos+1];
                prefix = (c == 'x' || c == 'X')?16:(c == 'o' || c == 'O')?8:(c == 'b' || c == 'B')?2:0;
            }
            size_t start = pos;
            if (prefix && (radix == 0 || radix == prefix))start += 2;
            if (start == text.size() || text.find('_') != text.npos || std::any_of(text.begin(), text.end(), [](unsigned char c) {
                return c >= 128;
            }))fail("int expects an ASCII integer string in the requested base", span);
            if (text.size()-start>4300)fail("int string exceeds the limit of 4300 digits", span);
            int actual = radix?radix:prefix?prefix:10;
            bool valid = true;
            Big result = 0;
            for (size_t i = start; i<text.size(); ++i) {
                char c = text[i];
                int d = c >= '0' && c <= '9'?c-'0':c >= 'a' && c <= 'z'?c-'a'+10:c >= 'A' && c <= 'Z'?c-'A'+10:-1;
                if (d<0 || d >= actual) {
                    valid = false;
                    break;
                }
                result *= actual;
                result += d;
            }
            if (!radix && !prefix && text.size()>pos+1 && text[pos] == '0' && result != 0)valid = false;
            if (!valid)fail("int input is not a valid base-"+std::to_string(radix)+" integer string", span);
            return integer(negative?Big(-result):result);
        }
        if (name == "input") {
            Value prompt = bound.get("input", string(""));
            if (prompt.tag != Tag::String)fail("input prompt must be a string (got "+type_name(prompt)+")", span);
            std::cout<<prompt.as<String>()->text;
            std::cout.flush();
            std::string line;
            bool got = false;
            for (; ; ) {
                int c = std::cin.get();
                if (c == EOF)break;
                got = true;
                if (c == '\n')break;
                line += char(c);
            }
            if (!got) {
                if (bound.has("eof"))return bound.get("eof");
                fail("input reached end of input", span);
            }
            return string(flag("strip")?strip_unicode(line):line);
        }
        if (name == "dict") {
            Value raw = bound.items.empty()?array():bound.items.size() == 1?bound.items[0]:array(bound.items);
            std::vector<std::pair<Value, Value>>pairs;
            if (bound.has("values")) {
                auto keys = iterable("dict keys", raw, span), values = iterable("dict values", bound.get("values"), span);
                if (keys.size() != values.size())fail("dict keys/values length mismatch ("+std::to_string(keys.size())+" and "+std::to_string(values.size())+")", span);
                for (size_t i = 0; i<keys.size(); ++i)pairs.emplace_back(keys[i], values[i]);
            }
            else if (raw.tag == Tag::Dict)pairs = raw.as<Mapping>()->entries;
            else {
                if (raw.tag != Tag::Array && raw.tag != Tag::Set && raw.tag != Tag::Frozen)fail("dict needs key/value pairs, a mapping, or an array of pairs", span);
                auto items = raw.as<Sequence>()->values;
                bool nested = !items.empty() && std::all_of(items.begin(), items.end(), [](Value v) {
                    return v.tag == Tag::Array;
                });
                if (nested) {
                    for (size_t i = 0; i<items.size(); ++i) {
                        auto&v = items[i].as<Sequence>()->values;
                        if (v.size() != 2)fail("dict pair "+std::to_string(i+1)+" must contain exactly two values", span);
                        pairs.emplace_back(v[0], v[1]);
                    }
                } else {
                    if (items.size()%2)fail("dict requires a value for every key", span);
                    for (size_t i = 0; i<items.size(); i += 2)pairs.emplace_back(items[i], items[i+1]);
                }
            }
            auto*out = make<Mapping>();
            for (size_t i = 0; i<pairs.size(); ++i) {
                auto[k, v] = pairs[i];
                if (!hashable(k))fail("dict key "+std::to_string(i+1)+" must be hashable (got "+type_name(k)+")", span);
                if (flag("strict") && out->get(k))fail("dict received a duplicate key at pair "+std::to_string(i+1), span);
                out->put(k, v);
            }
            return Value::object(out);
        }
        if (name == "range") {
            Value stop = bound.get("input", Value::integer(0));
            if (stop.tag == Tag::Array) {
                auto&v = stop.as<Sequence>()->values;
                if (v.size()>3)fail("range input array accepts at most three values", span);
                if (v.size()>1) {
                    if (bound.has("start"))fail("range received multiple values for 'start'", span);
                    bound.values["start"] = v[0];
                }
                if (v.size()>2) {
                    if (bound.has("step"))fail("range received multiple values for 'step'", span);
                    bound.values["step"] = v[2];
                }
                stop = v.size()>1?v[1]:v.empty()?Value::integer(0):v[0];
            }
            Value start = bound.get("start", Value::integer(0)), step = bound.get("step", Value::integer(1));
            if (!start.integral() || !stop.integral() || !step.integral())fail("range start, stop, and step must be integers", span);
            bool inclusive = flag("inclusive");
            std::vector<Value> values;
            if (small_int(start) && small_int(stop) && small_int(step)) {
                auto from = start.i, to = stop.i, stride = step.i;
                if (!stride)fail("range step cannot be zero", span);
                if ((stride>0 && from>to) || (stride<0 && from<to) || (!inclusive && from == to))return array();
                uint64_t distance = stride>0?uint64_t(to)-uint64_t(from):uint64_t(from)-uint64_t(to);
                uint64_t magnitude = stride>0?uint64_t(stride):uint64_t(0)-uint64_t(stride);
                uint64_t last = (inclusive?distance:distance-1)/magnitude;
                if (last >= uint64_t(INT64_MAX))fail("invalid range operation: Python int too large to convert to C ssize_t", span);
                values.reserve(size_t(last+1));
                for (uint64_t i = 0;; ++i) {
                    values.push_back(Value::integer(from));
                    if (i == last) break;
                    from += stride;
                }
                return array(std::move(values));
            }
            Big x = as_big(start), end = as_big(stop), stride = as_big(step);
            if (stride == 0)fail("range step cannot be zero", span);
            if (inclusive)end += stride>0?1:-1;
            Big distance = stride>0?Big(end-x):Big(x-end);
            if (distance <= 0)return array();
            Big magnitude = stride>0?stride:Big(-stride);
            Big count = (distance-1)/magnitude+1;
            if (!big_fits(count))fail("invalid range operation: Python int too large to convert to C ssize_t", span);
            values.reserve(size_t(big_int64(count)));
            for (; stride>0?x<end:x>end; x += stride)values.push_back(integer(x));
            return array(std::move(values));
        }
        if (name == "enumerate") {
            Value start = bound.get("start", Value::integer(0));
            if (!start.integral())fail("enumerate start must be an integer", span);
            auto values = iterable(name, input, span);
            std::vector<Value>out;
            Big index = as_big(start);
            for (auto v:values) {
                out.push_back(array({integer(index), v}));
                ++index;
            }
            return array(std::move(out));
        }
        if (name == "zip") {
            if (input.tag != Tag::Array)fail("zip expects an array of iterable inputs", span);
            std::vector<std::vector<Value>>columns;
            size_t length = SIZE_MAX, first = SIZE_MAX;
            for (size_t i = 0; i<input.as<Sequence>()->values.size(); ++i) {
                columns.push_back(iterable("zip input "+std::to_string(i+1), input.as<Sequence>()->values[i], span));
                size_t n = columns.back().size();
                if (first == SIZE_MAX)first = n;
                else if (flag("strict", true) && first != n)fail("zip inputs must have equal lengths when strict=true", span);
                length = std::min(length, n);
            }
            std::vector<Value>out;
            if (!columns.empty())for (size_t i = 0; i<length; ++i) {
                std::vector<Value>row;
                for (auto&c:columns)row.push_back(c[i]);
                out.push_back(array(std::move(row)));
            }
            return array(std::move(out));
        }
        if (name == "items" || name == "get") {
            if (input.tag != Tag::Dict)fail(name+" expects a dictionary input (got "+type_name(input)+")", span);
            auto*m = input.as<Mapping>();
            if (name == "items") {
                std::vector<Value>out;
                for (auto[k, v]:m->entries)out.push_back(array({k, v}));
                return array(std::move(out));
            }
            Value key = bound.get("key");
            if (!hashable(key))fail("get key must be hashable (got "+type_name(key)+")", span);
            auto v = m->get(key);
            return v?*v:bound.get("default");
        }
        if (name == "array")return array(iterable("array", bound.get("input", array()), span));
        if (name == "abs") {
            if (!input.number())fail("abs expects a number (got "+type_name(input)+")", span);
            if (input.tag == Tag::Float)return Value::real(std::fabs(input.d));
            Big n = as_big(input);
            return integer(n<0?Big(-n):n);
        }
        if (name == "append" || name == "extend" || name == "pop") {
            if (input.tag != Tag::Array)fail(name+" expects an array input (got "+type_name(input)+")", span);
            auto*a = input.as<Sequence>();
            Value returned = input;
            int64_t start = int64_t(a->values.size()), stop = start;
            std::vector<Value>replacement;
            if (name == "append")replacement.push_back(bound.get("value"));
            else if (name == "extend")replacement = iterable(name, bound.get("values"), span);
            else {
                Value v = bound.get("index", Value::integer(-1));
                if (!v.integral())fail("pop index must be an integer", span);
                Big i = as_big(v);
                if (i<0)i += big_i64(int64_t(a->values.size()));
                if (i<0 || i >= big_i64(int64_t(a->values.size())))fail("pop index is out of range", span);
                start = big_int64(i);
                stop = start+1;
                returned = a->values[size_t(start)];
            }
            Value slice = Value::object(make<Slice>(std::array<Value, 3>{Value::integer(start), Value::integer(stop),{}}, 3));
            permit(a, slice, span);
            a->values.erase(a->values.begin()+start, a->values.begin()+stop);
            a->values.insert(a->values.begin()+start, replacement.begin(), replacement.end());
            ++a->mutation;
            wrote(a, slice, true, span);
            return returned;
        }
        if (name == "str")return string(format(input));
        if (name == "float") {
            if (!input.number() && input.tag != Tag::String)fail("float expects a number or numeric string (got "+type_name(input)+")", span);
            double d;
            if (input.tag == Tag::String) {
                auto text = strip_unicode(input.as<String>()->text);
                if (text.empty() || text.find('_') != text.npos || std::any_of(text.begin(), text.end(), [](unsigned char c) {
                    return c >= 128;
                }))fail("float expects an ASCII numeric string without underscores", span);
                size_t digits = std::count_if(text.begin(), text.end(), [](char c) {
                    return c >= '0' && c <= '9';
                });
                if (digits>4300)fail("float string exceeds the limit of 4300 digits", span);
                std::string lower = text;
                for (char& c:lower)if (c >= 'A' && c <= 'Z')c = char(c-'A'+'a');
                auto word = std::string_view(lower);
                if (word.starts_with('+') || word.starts_with('-'))word.remove_prefix(1);
                if (!decimal_float(text) && word != "inf" && word != "infinity" && word != "nan")
                fail("float expects a finite numeric value: could not convert string to float: "+py_quote(text), span);
                d = std::strtod(text.c_str(), nullptr);
            } else {
                d = as_double(input);
                if (input.tag == Tag::BigInt && !std::isfinite(d))
                fail("float expects a finite numeric value: int too large to convert to float", span);
            }
            if (!std::isfinite(d))fail("float expects a finite numeric value: numeric result is outside the supported real-number range", span);
            return Value::real(d);
        }
        if (name == "join") {
            Value separator = bound.get("sep", string(""));
            if (separator.tag != Tag::String)fail("join option 'sep' must be a string", span);
            auto values = iterable(name, input, span);
            std::string result;
            for (size_t i = 0; i<values.size(); ++i) {
                if (values[i].tag != Tag::String)fail("join item "+std::to_string(i+1)+" must be a string (got "+type_name(values[i])+")", span);
                if (i)result += separator.as<String>()->text;
                result += values[i].as<String>()->text;
            }
            return string(std::move(result));
        }
        if (name == "assert") {
            Value message = bound.get("message", string("assertion failed"));
            if (message.tag != Tag::String)fail("assert option 'message' must be a string", span);
            if (!plain_truth(input))fail("assertion failed"+(bound.has("message")?": "+message.as<String>()->text:""), span);
            return Value();
        }
        if (name == "read" || name == "write") {
            if (name == "write") {
                Value path = bound.get("path");
                if (input.tag != Tag::String || path.tag != Tag::String)fail("write input and path must be strings", span);
                if (!allow_fs)fail("filesystem access is disabled (--no-fs)", span);
                auto&p = path.as<String>()->text;
                if (p.find('\0') != p.npos)fail("write could not write UTF-8 file "+py_quote(p)+": invalid path or closed stream", span);
                errno = 0;
                std::ofstream stream(std::filesystem::u8path(p), std::ios::binary|(flag("append")?std::ios::app:std::ios::trunc));
                if (!stream)fail("write could not write UTF-8 file "+py_quote(p)+": "+io_message(errno), span);
                auto&text = input.as<String>()->text;
                stream.write(text.data(), std::streamsize(text.size()));
                stream.close();
                if (!stream)fail("write could not write UTF-8 file "+py_quote(p)+": "+io_message(errno), span);
                return Value::integer(int64_t(text.size()));
            }
            std::string text;
            if (!bound.has("input")) {
                std::ostringstream out;
                out<<std::cin.rdbuf();
                text = out.str();
            }
            else {
                if (input.tag != Tag::String)fail("read path must be a string", span);
                if (!allow_fs)fail("filesystem access is disabled (--no-fs)", span);
                auto&p = input.as<String>()->text;
                if (p.find('\0') != p.npos)fail("read could not read UTF-8 file "+py_quote(p)+": invalid path or closed stream", span);
                errno = 0;
                std::error_code ec;
                if (std::filesystem::is_directory(std::filesystem::u8path(p), ec))fail("read could not read UTF-8 file "+py_quote(p)+": path refers to a directory, not a file", span);
                std::ifstream stream(std::filesystem::u8path(p), std::ios::binary);
                if (!stream)fail("read could not read UTF-8 file "+py_quote(p)+": "+io_message(errno), span);
                std::ostringstream out;
                out<<stream.rdbuf();
                text = out.str();
                try {
                    validate_utf8(text);
                } catch (const std::invalid_argument&) {
                    fail("read could not read UTF-8 file "+py_quote(p)+": input cannot be decoded using the expected encoding", span);
                }
            }
            if (!flag("lines"))return string(std::move(text));
            text = normalized_lines(text);
            std::vector<Value>lines;
            size_t start = 0, p;
            while ((p = text.find('\n', start)) != std::string::npos) {
                lines.push_back(string(text.substr(start, p-start)));
                start = p+1;
            }
            if (start<text.size())lines.push_back(string(text.substr(start)));
            return array(std::move(lines));
        }
        if (name == "apply" || name == "undo" || name == "preview" || name == "changes" || name == "inverse" || name == "compose" || name == "conflicts")return edit_builtin(name, bound, span);
        if (name == "counts" && !context && !bound.has("key") && input.tag == Tag::Array) {
            auto* counts = make<Mapping>();
            const auto& items = input.as<Sequence>()->values;
            for (size_t i = 0; i < items.size(); ++i) {
                if ((i & 4095) == 0) poll_interrupt();
                auto item = items[i];
                if (!hashable(item)) fail("counts key for item "+std::to_string(i+1)+
                    " must be hashable (got "+type_name(item)+")", span);
                ++counts->entry(item, Value::integer(0)).i;
            }
            return Value::object(counts);
        }
        if (name == "sum" && !context && !bound.has("transform") && input.tag == Tag::Array) {
            const auto& items = input.as<Sequence>()->values;
            Value acc = bound.get("initial", Value::integer(0));
            if (small_int(acc)) {
                if (items.empty())return acc;
                int64_t total = acc.i;
                size_t i = 0;
                for (; i < items.size(); ++i) {
                    if (!small_int(items[i]) || !add_i64(total, items[i].i, total)) break;
                }
                if (i == items.size()) return Value::integer(total);
            }
        }
        // Resumable builtin frames share the VM call stack, including defaults/callbacks.
        BuiltinTask task;
        task.name = name;
        task.bound = std::move(bound);
        task.span = span;
        task.callback = Value::special(Tag::Unbound);
        if (name == "min" || name == "max" || name == "sort") {
            if (name == "sort" && plain_truth(task.bound.get("in_place")) && (task.bound.items.size() != 1 || task.bound.items[0].tag != Tag::Array))fail("sort in_place=true requires one array input", span);
            task.values = aggregate(name, task.bound, span);
            if (task.bound.has("key"))task.callback = task.bound.get("key");
            if ((name == "min" || name == "max") && task.values.empty()) {
                if (task.bound.has("default"))return task.bound.get("default");
                fail(name+" needs a nonempty input or a default value", span);
            }
        } else {
            if (name == "len" && (input.tag == Tag::Edit || input.tag == Tag::Receipt))fail("len where on edits requires changes{edit} as its input", span);
            task.values = iterable(name, task.bound.get("input", array()), span);
            std::string key = name == "map" || name == "sum" || name == "set"?"transform":name == "filter"?"predicate":name == "reduce"?"combine":name == "len"?"where":name == "any" || name == "all"?"predicate":"key";
            if (task.bound.has(key))task.callback = task.bound.get(key);
        }
        if (name == "map") task.result.reserve(task.values.size());
        if (name == "sort") task.keys.reserve(task.values.size());
        if (name == "sum" && task.bound.has("initial")) {
            task.accumulator = task.bound.get("initial");
            task.has_acc = true;
        }
        if (name == "reduce") {
            if (task.bound.has("initial")) {
                task.accumulator = task.bound.get("initial");
                task.has_acc = true;
            } else if (!task.values.empty()) {
                task.accumulator = task.values[0];
                task.index = 1;
                task.has_acc = true;
            } else fail("reduce needs an initial value when the input is empty", span);
        }
        if (name == "counts" || name == "group_by")task.accumulator = Value::object(make<Mapping>());
        if (name == "len")task.accumulator = Value::integer(0);
        if (frames.size() <= depth)frames.emplace_back();
        auto&frame = frames[depth];
        frame.stack.clear();
        frame.scopes = frames[depth-1].scopes;
        frame.places.clear();
        frame.iterators.clear();
        frame.callable = false;
        frame.builtin = std::move(task);
        ++depth;
        return std::nullopt;
    }
    void VM::callback(BuiltinTask&task, Value fn, std::vector<Value>args) {
        task.pending = true;
        call(fn, std::move(args),{}, task.span);
    }
    void BuiltinTask::consume_filter(Value item, Value decision, bool invert) {
        if (plain_truth(decision) != invert) result.push_back(item);
    }
    void VM::resume_builtin() {
        auto&frame = frames[depth-1];
        auto&t = *frame.builtin;
        const auto& name = t.name;
        Span span = t.span;
        if (!context && !trace_enabled && !gc_stress && !t.pending && !t.skip_batch &&
            t.callback.tag == Tag::Function && t.values.size()-t.index >= 32)
            run_callback_batch(t);
        const bool invert = name == "filter" && plain_truth(t.bound.get("invert"));
        auto consume = [&](Value returned) {
            Value item = t.values[t.index];
            if (name == "map")t.result.push_back(returned);
            else if (name == "filter") {
                t.consume_filter(item, returned, invert);
            }
            else if (name == "reduce")t.accumulator = returned;
            else if (name == "sum") {
                if (!t.has_acc) {
                    switch (returned.tag) {
                        case Tag::Int:case Tag::Bool:case Tag::Float:case Tag::BigInt:t.accumulator = Value::integer(0);
                        break;
                        case Tag::String:t.accumulator = string("");
                        break;
                        case Tag::Array:t.accumulator = array();
                        break;
                        case Tag::Dict:t.accumulator = Value::object(make<Mapping>());
                        break;
                        case Tag::Set:case Tag::Frozen:t.accumulator = Value::object(make<Sequence>(returned.tag));
                        break;
                        default:fail("sum items need a supported '+' operation or an initial value", span);
                    }
                    t.has_acc = true;
                }
                t.accumulator = binary("+", t.accumulator, returned, span);
            } else if (name == "set") {
                if (!hashable(returned))fail("set item "+std::to_string(t.index+1)+" must be hashable (got "+type_name(returned)+")", span);
                if (t.seen.insert(returned).second)t.result.push_back(returned);
            } else if (name == "len") {
                if (plain_truth(returned))++t.accumulator.i;
            }
            else if (name == "sort")t.keys.push_back(returned);
            else if (name == "min" || name == "max") {
                bool better = t.index == 0;
                if (!better)try {
                    better = ordered(returned, t.selected_key, name == "min"?"<":">");
                } catch (const std::invalid_argument&) {
                    fail(name+" expects comparable key values (got "+type_name(t.selected_key)+" and "+type_name(returned)+")", span);
                }
                if (better) {
                    t.selected = item;
                    t.selected_key = returned;
                }
            } else if (name == "counts" || name == "group_by") {
                if (!hashable(returned))fail(name+" key for item "+std::to_string(t.index+1)+" must be hashable (got "+type_name(returned)+")", span);
                auto*m = t.accumulator.as<Mapping>();
                if (name == "counts") ++m->entry(returned, Value::integer(0)).i;
                else {
                    auto& group = m->entry(returned);
                    if (group.tag == Tag::None) group = array();
                    group.as<Sequence>()->values.push_back(item);
                }
            }
        };
        const bool indexed = (name == "map" || name == "filter" || name == "reduce") &&
                             plain_truth(t.bound.get("indexed"));
        while (t.index<t.values.size()) {
            if ((t.index & 255) == 0) {
                poll_interrupt();
                if (allocated_since_gc > gc_threshold) collect();
            }
            Value returned;
            if (t.pending) {
                returned = pop();
                t.pending = false;
                observe(returned);
            } else if (t.callback.tag != Tag::Unbound) {
                std::array<Value, 3> args;
                size_t count = 0;
                if (name == "reduce") args[count++] = t.accumulator;
                args[count++] = t.values[t.index];
                if (indexed) args[count++] = Value::integer(int64_t(t.index));
                if (t.callback.tag == Tag::Function) {
                    auto result = invoke_function(t.callback.as<Function>(), std::span(args).first(count), {}, span);
                    if (!result) { t.pending = true; return; }
                    returned = *result;
                    if (context) observe(returned);
                } else {
                    callback(t, t.callback, std::vector<Value>(args.begin(), args.begin()+count));
                    return;
                }
            } else returned = t.values[t.index];
            if (name == "any" || name == "all") {
                if (plain_truth(returned) == (name == "any")) {
                    return_value(Value::integer(name == "any"));
                    return;
                }
            }
            else consume(returned);
            ++t.index;
        }
        Value result = finish_builtin(t);
        return_value(result);
    }
    Value VM::finish_builtin(BuiltinTask&t) {
        const auto& name = t.name;
        if (name == "min" || name == "max")return t.selected;
        if (name == "sum")return t.has_acc?t.accumulator:Value::integer(0);
        if (name == "reduce" || name == "len" || name == "counts" || name == "group_by")return t.accumulator;
        if (name == "any" || name == "all")return Value::integer(name == "all");
        if (name == "set") {
            auto*s = make<Sequence>(plain_truth(t.bound.get("frozen"))?Tag::Frozen:Tag::Set);
            s->values = std::move(t.result);
            normalize_set(s);
            return Value::object(s);
        }
        if (name == "sort") {
            std::vector<size_t> order(t.values.size());
            std::iota(order.begin(), order.end(), 0);
            bool reverse = plain_truth(t.bound.get("reverse"));
            auto less = [&](size_t a, size_t b) {
                return ordered(t.keys[a], t.keys[b], "<");
            };
            try {
                if (reverse)std::reverse(order.begin(), order.end());
                bool scalars = std::all_of(t.keys.begin(), t.keys.end(), [](Value v) {
                    return v.number() || v.tag == Tag::String;
                });
                if (scalars) std::stable_sort(order.begin(), order.end(), less);
                else {
                    // Set inclusion is a partial order. Do not pass it as the
                    // strict weak ordering required by std::stable_sort.
                    constexpr size_t chunk = 32;
                    for (size_t begin = 0; begin<order.size(); begin += chunk) {
                        size_t stop = std::min(begin+chunk, order.size());
                        for (size_t i = begin+1; i<stop; ++i) {
                            auto value = order[i];
                            size_t lo = begin, hi = i;
                            while (lo<hi) {
                                size_t mid = (lo+hi)/2;
                                if (less(value, order[mid]))hi = mid;
                                else lo = mid+1;
                            }
                            std::move_backward(order.begin()+lo, order.begin()+i, order.begin()+i+1);
                            order[lo] = value;
                        }
                    }
                    std::vector<size_t> merged;
                    merged.reserve(order.size());
                    for (size_t width = chunk; width<order.size(); width *= 2) {
                        merged.clear();
                        for (size_t first = 0; first<order.size(); first += width*2) {
                            size_t mid = std::min(first+width, order.size()), stop = std::min(first+width*2, order.size());
                            size_t a = first, b = mid;
                            while (a<mid && b<stop) {
                                if (less(order[b], order[a]))merged.push_back(order[b++]);
                                else merged.push_back(order[a++]);
                            }
                            while (a<mid)merged.push_back(order[a++]);
                            while (b<stop)merged.push_back(order[b++]);
                        }
                        order.swap(merged);
                    }
                }
                if (reverse)std::reverse(order.begin(), order.end());
            } catch (const std::invalid_argument&) {
                fail("sort expects mutually comparable key values", t.span);
            }
            std::vector<Value>out;
            out.reserve(order.size());
            for (auto i:order)out.push_back(t.values[i]);
            if (plain_truth(t.bound.get("in_place"))) {
                Value target = t.bound.items[0];
                Value slice = Value::object(make<Slice>(std::array<Value, 3>{}, 0));
                permit(target.obj, slice, t.span);
                target.as<Sequence>()->values = std::move(out);
                ++target.as<Sequence>()->mutation;
                wrote(target.obj, slice, true, t.span);
                return target;
            }
            return array(std::move(out));
        }
        return array(std::move(t.result));
    }
}

