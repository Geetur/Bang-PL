#include "edits.hpp"
#include "array_math.hpp"
#include <limits>

namespace bang {
    Env* VM::acquire_scope() {
        if (context || scope_cache.empty())return make<Env>(module.names.size());
        auto* scope = scope_cache.back();
        scope_cache.pop_back();
        return scope;
    }
    void VM::release_scope(Env* scope) {
        if (!context && !scope->escaped && !scope->tracking && scope_cache.size()<64) {
            scope->clear();
            scope_cache.push_back(scope);
        }
    }
    Value VM::pop() {
        auto&s = frames[depth-1].stack;
        if (s.empty())throw std::runtime_error("VM stack underflow");
        Value v = s.back();
        s.pop_back();
        return v;
    }
    bool VM::truth(Value v) {
        if (context && editable(v))read_location(v.obj,{}, Span{}, 2);
        return plain_truth(v);
    }
    Value VM::read_name(int n, Span span) {
        auto&scopes = frames[depth-1].scopes;
        for (auto i = scopes.rbegin(); i != scopes.rend(); ++i) {
            Env*e = *i;
            if (context)read_location(e, module.name_values[n], span, 1);
            if (e->present[n]) {
                Value v = e->slots[n];
                if (v.tag == Tag::Unbound)fail("parameter '"+module.names[n]+"' read before binding", span);
                return v;
            }
        }
        auto b = builtin_by_name.find(n);
        if (b != builtin_by_name.end())return b->second;
        fail("variable not initialized '"+module.names[n]+"'", span);
    }
    Env* VM::binding_scope(int n) {
        auto&scopes = frames[depth-1].scopes;
        for (size_t i = scopes.size(); i-->0; ) {
            auto*scope = scopes[i];
            if (!scope->present[n])continue;
            if (i == 0 && call_depth) {
                bool explicit_binding = false;
                if (context) {
                    auto a = context->reverse.find(scope);
                    if (a != context->reverse.end())explicit_binding = context->bindings.contains({a->second,{ResourceKind::Binding, module.name_values[n],{}}});
                }
                if (!explicit_binding)return scopes.back();
            }
            return scope;
        }
        return scopes.back();
    }
    void VM::store_binding(Env*e, int n, Value value, Span span, bool initializing) {
        if (!initializing && context) {
            tick();
            permit(e, module.name_values[n], span, 1);
        }
        e->put(n, value);
        if (!initializing) {
            if (context)wrote(e, module.name_values[n], false, span, 1);
            else normal_write(e, module.name_values[n], false, 1);
            if (trace_enabled)trace("bind", span, module.names[n]+" = "+format(value).substr(0, 160));
        }
    }
    void VM::store_name(int n, Value value, Span span) {
        store_binding(binding_scope(n), n, value, span);
    }
    Value VM::unary(std::string_view op, Value v, Span span) {
        if (op == "!")return Value::boolean(!truth(v));
        if (!v.number())fail("unary '"+std::string(op.substr(0, 1))+"' requires a number (got "+type_name(v)+")", span);
        if (op == "+u")return v.tag == Tag::Bool?Value::integer(v.i):v;
        if (v.tag == Tag::Float)return Value::real(-v.d);
        if (v.tag != Tag::BigInt && v.i != INT64_MIN)return Value::integer(-v.i);
        return integer(Big(-as_big(v)));
    }
    Value VM::binary(std::string_view op, Value a, Value b, Span span) {
        try {
            if (a.tag == Tag::Error || b.tag == Tag::Error) {
                if (op == "==" || op == "!=") {
                    bool same = a.tag == Tag::Error && b.tag == Tag::Error;
                    return Value::boolean(op == "=="?same:!same);
                }
                if (op != "in")fail("operator '"+std::string(op)+"' does not support "+type_name(a)+" and "+type_name(b), span);
            }
            if (a.tag == Tag::Edit || b.tag == Tag::Edit)return edit_binary(op, a, b, span);
            if (context) {
                observe(a);
                observe(b);
            }
            if (a.number() && b.number() && op != "in") {
                if (op == "==" || op == "!=" || op == "<" || op == "<=" || op == ">" || op == ">=") {
                    int c = compare(a, b);
                    return Value::boolean(op == "=="?c == 0:op == "!="?c != 0:op == "<"?c<0:op == "<="?c <= 0:op == ">"?c>0:c >= 0);
                }
                if (op == "/" || op == "//" || op == "%")if (!plain_truth(b))fail(op == "%"?"modulo by zero":"division by zero", span);
                Value result;
                if (small_int(a) && small_int(b) && inline_integer(binary_opcode(op), a.i, b.i, result))return result;
                if (a.integral() && b.integral() && op == "/")return Value::real(big_ratio(as_big(a), as_big(b)));
                if (mixed_integer(*this, binary_opcode(op), a, b, result))return result;
                if (a.integral() && b.integral() && op != "/" && !(op == "**" && as_big(b)<0)) {
                    Big x = as_big(a), y = as_big(b), z;
                    if (op == "+")z = x+y;
                    else if (op == "-")z = x-y;
                    else if (op == "*")z = x*y;
                    else if (op == "//" || op == "%") {
                        Big q = x/y, r = x%y;
                        if (r != 0 && ((r<0) != (y<0))) {
                            --q;
                            r += y;
                        }
                        z = op == "//"?q:r;
                    }
                    else if (op == "**") {
                        if (y>Big(1000000000) && x != 0 && x != 1 && x != -1)throw std::overflow_error("exponent is too large");
                        if (x == 1)return Value::integer(1);
                        if (x == -1)return Value::integer((y%2) == 0?1:-1);
                        if (x == 0)return Value::integer(y == 0?1:0);
                        z = 1;
                        while (y>0) {
                            if ((y%2) != 0)z *= x;
                            y>>=1;
                            if (y>0)x *= x;
                        }
                    }
                    else fail("operator '"+std::string(op)+"' does not support number and number", span);
                    return integer(std::move(z));
                }
                double x = as_double(a), y = as_double(b), z = 0;
                if (!std::isfinite(x) || !std::isfinite(y))throw std::overflow_error("int too large to convert to float");
                if (op == "+")z = x+y;
                else if (op == "-")z = x-y;
                else if (op == "*")z = x*y;
                else if (op == "/")z = x/y;
                else if (op == "%" || op == "//") {
                    double mod = std::fmod(x, y), div = (x-mod)/y;
                    if (mod != 0) {
                        if ((y<0) != (mod<0)) {
                            mod += y;
                            div -= 1;
                        }
                    } else mod = std::copysign(0.0, y);
                    double floordiv;
                    if (div != 0) {
                        floordiv = std::floor(div);
                        if (div-floordiv>0.5)floordiv += 1;
                    } else floordiv = std::copysign(0.0, x/y);
                    z = op == "%"?mod:floordiv;
                } else if (op == "**") {
                    if (x == 0 && y<0)throw std::invalid_argument("0.0 cannot be raised to a negative power");
                    if (x<0 && std::trunc(y) != y)throw std::invalid_argument("numeric result is outside the supported real-number range");
                    z = std::pow(x, y);
                } else fail("operator '"+std::string(op)+"' does not support number and number", span);
                if (!std::isfinite(z))throw std::invalid_argument("numeric result is outside the supported real-number range");
                return Value::real(z);
            }
            if (op == "==" || op == "!=") {
                bool same = equal(a, b);
                return Value::boolean(op == "=="?same:!same);
            }
            bool arithmetic = op == "+" || op == "-" || op == "*" || op == "/" || op == "//" || op == "%" || op == "**";
            if (a.tag == Tag::Array && b.tag == Tag::Array) {
                if (op == "+") {
                    auto values = a.as<Sequence>()->values;
                    auto&right = b.as<Sequence>()->values;
                    values.insert(values.end(), right.begin(), right.end());
                    return array(std::move(values));
                }
                if (op == "-") {
                    auto unused = b.as<Sequence>()->values;
                    std::vector<Value>out;
                    for (auto x:a.as<Sequence>()->values) {
                        auto it = std::find_if(unused.begin(), unused.end(), [&](Value y) {
                            return equal(x, y);
                        });
                        if (it == unused.end())out.push_back(x);
                        else unused.erase(it);
                    }
                    return array(std::move(out));
                }
                if (arithmetic)fail("two arrays support only '+' concatenation and '-' removal", span);
            } else if (arithmetic && (a.tag == Tag::Array || b.tag == Tag::Array)) {
                Value scalar = a.tag == Tag::Array?b:a, values = a.tag == Tag::Array?a:b;
                if (!scalar.number())fail("operator '"+std::string(op)+"' does not support "+type_name(a)+" and "+type_name(b), span);
                if (!context) {
                    auto& source = values.as<Sequence>()->values;
                    std::vector<Value> result;
                    if (integer_array_binary(binary_opcode(op), source, scalar, a.tag == Tag::Array, result))
                        return array(std::move(result));
                }
                struct Work {
                    Sequence*source;
                    Sequence*target;
                    size_t position;
                };
                auto*result = make<Sequence>();
                std::vector<Work>todo{{values.as<Sequence>(), result, 0}};
                std::unordered_set<Obj*>active{values.obj};
                while (!todo.empty()) {
                    auto&w = todo.back();
                    if (w.position == w.source->values.size()) {
                        active.erase(w.source);
                        todo.pop_back();
                        continue;
                    }
                    Value item = w.source->values[w.position++];
                    if (item.tag == Tag::Array) {
                        if (!active.insert(item.obj).second)throw std::invalid_argument("array arithmetic cannot contain cycles");
                        auto*n = make<Sequence>();
                        w.target->values.push_back(Value::object(n));
                        todo.push_back({item.as<Sequence>(), n, 0});
                    } else if (item.number())w.target->values.push_back(a.tag == Tag::Array?binary(op, item, scalar, span):binary(op, scalar, item, span));
                    else throw std::invalid_argument("array arithmetic requires numeric elements");
                }
                return Value::object(result);
            }
            if (op == "in") {
                if (b.tag == Tag::Dict) {
                    if (!hashable(a))throw std::invalid_argument("unhashable type: \'"+python_type(a)+"\'");
                    return Value::boolean(b.as<Mapping>()->get(a).has_value());
                }
                if (b.tag == Tag::String) {
                    if (a.tag != Tag::String)throw std::invalid_argument("'in <string>' requires string as left operand, not "+python_type(a));
                    return Value::boolean(b.as<String>()->text.find(a.as<String>()->text) != std::string::npos);
                }
                if (b.tag == Tag::Array || b.tag == Tag::Set || b.tag == Tag::Frozen) {
                    if (b.tag != Tag::Array && !hashable(a)) {
                        if (a.tag == Tag::Set)fail("set membership needs a hashable item; use frozen=true for a set member", span);
                        throw std::invalid_argument("unhashable type: \'"+python_type(a)+"\'");
                    }
                    if (b.tag != Tag::Array)return Value::boolean(b.as<Sequence>()->contains(a));
                    auto&v = b.as<Sequence>()->values;
                    return Value::boolean(std::any_of(v.begin(), v.end(), [&](Value x) {
                        return equal(a, x);
                    }));
                }
                throw std::invalid_argument("argument of type '"+python_type(b)+"' is not iterable");
            }
            if (op == "<" || op == "<=" || op == ">" || op == ">=") {
                bool sets = (a.tag == Tag::Set || a.tag == Tag::Frozen) && (b.tag == Tag::Set || b.tag == Tag::Frozen);
                if (sets || (a.tag == b.tag && (a.tag == Tag::Array || a.tag == Tag::String)))
                return Value::boolean(ordered(a, b, op));
            }
            if ((a.tag == Tag::Set || a.tag == Tag::Frozen) && (b.tag == Tag::Set || b.tag == Tag::Frozen) && (op == "+" || op == "-")) {
                auto*out = make<Sequence>(a.tag);
                for (auto x:a.as<Sequence>()->values)if (op == "+" || !b.as<Sequence>()->contains(x))out->values.push_back(x);
                if (op == "+")for (auto x:b.as<Sequence>()->values)if (!a.as<Sequence>()->contains(x))out->values.push_back(x);
                normalize_set(out);
                return Value::object(out);
            }
            if (a.tag == Tag::Dict && b.tag == Tag::Dict && (op == "+" || op == "-")) {
                auto*out = make<Mapping>();
                for (auto[k, v]:a.as<Mapping>()->entries)if (op == "+" || !b.as<Mapping>()->get(k))out->put(k, v);
                if (op == "+")for (auto[k, v]:b.as<Mapping>()->entries)out->put(k, v);
                return Value::object(out);
            }
            if (a.tag == Tag::String && b.tag == Tag::String) {
                auto&x = a.as<String>()->text;
                auto&y = b.as<String>()->text;
                if (op == "+")return string(x+y);
                if (op == "-") {
                    if (y.empty())return a;
                    std::string out;
                    size_t start = 0, p;
                    while ((p = x.find(y, start)) != std::string::npos) {
                        out.append(x, start, p-start);
                        start = p+y.size();
                    }
                    out.append(x, start);
                    return string(std::move(out));
                }
                if (op == "/") {
                    std::vector<Value>out;
                    if (y.empty()) {
                        auto&offsets = a.as<String>()->chars();
                        for (size_t i = 1; i<offsets.size(); ++i)out.push_back(string(x.substr(offsets[i-1], offsets[i]-offsets[i-1])));
                    } else {
                        size_t start = 0, p;
                        while ((p = x.find(y, start)) != std::string::npos) {
                            out.push_back(string(x.substr(start, p-start)));
                            start = p+y.size();
                        }
                        out.push_back(string(x.substr(start)));
                    }
                    return array(std::move(out));
                }
            }
            if (op == "*" && (a.tag == Tag::String && b.integral() || b.tag == Tag::String && a.integral())) {
                Value str = a.tag == Tag::String?a:b, num = a.tag == Tag::String?b:a;
                Big n = as_big(num);
                if (n <= 0)return string("");
                if (!big_fits(n))throw std::overflow_error("cannot fit 'int' into an index-sized integer");
                auto&text = str.as<String>()->text;
                uint64_t count = uint64_t(big_int64(n));
                if (text.size() && count>std::string().max_size()/text.size())throw std::length_error("repeated string is too long");
                std::string out;
                out.reserve(text.size()*count);
                if (text.empty()) return string("");
                out += text;
                const size_t target = text.size() * count;
                while (out.size() < target) out.append(out, 0, std::min(out.size(), target-out.size()));
                return string(std::move(out));
            }
            fail("operator '"+std::string(op)+"' does not support "+type_name(a)+" and "+type_name(b), span);
        } catch (const Failure&) {
            throw;
        } catch (const std::invalid_argument&e) {
            fail("invalid operator operands or numeric result: "+std::string(e.what()), span);
        } catch (const std::overflow_error&e) {
            fail("invalid operator operands or numeric result: "+std::string(e.what()), span);
        }
    }

    static int64_t index_number(Value key) {
        if (!key.integral())throw std::invalid_argument("not an integer");
        Big v = as_big(key);
        if (!big_fits(v))throw std::out_of_range("index");
        return big_int64(v);
    }
    static std::string nonindex(Value base, int level) {
        return "cannot index "+type_name(base)+" at level "+std::to_string(level)+"; expected an array, string, or dictionary";
    }
    Value VM::read_index(Value base, Value key, Span span, int level) {
        if (!context && base.tag == Tag::Array && small_int(key)) {
            const auto& items = base.as<Sequence>()->values;
            int64_t index = key.i<0?key.i+int64_t(items.size()):key.i;
            if (index >= 0 && uint64_t(index)<items.size())return items[size_t(index)];
        }
        auto suffix = " at level "+std::to_string(level);
        if (key.tag == Tag::Slice) {
            if (base.tag != Tag::Array && base.tag != Tag::String)fail("slicing requires an array or string"+suffix+" (got "+type_name(base)+")", span);
            auto indices = slice_indices(key.as<Slice>(), base.tag == Tag::Array?base.as<Sequence>()->values.size():base.as<String>()->chars().size()-1);
            auto[start, stop, step] = indices;
            std::vector<Value>out;
            std::string str;
            for (int64_t p = start; step>0?p<stop:p>stop; ) {
                if (base.tag == Tag::Array)out.push_back(base.as<Sequence>()->values[size_t(p)]);
                else {
                    auto*s = base.as<String>();
                    auto&ch = s->chars();
                    str.append(s->text, ch[p], ch[p+1]-ch[p]);
                }
                if (step>0 && p>INT64_MAX-step || step<0 && p<INT64_MIN-step)break;
                p += step;
            }
            if (context)read_location(base.obj, key, span);
            return base.tag == Tag::Array?array(std::move(out)):string(std::move(str));
        }
        if (base.tag == Tag::Dict) {
            if (!hashable(key))fail("dictionary key"+suffix+" must be hashable (got "+type_name(key)+")", span);
            auto value = base.as<Mapping>()->get(key);
            if (!value)fail("key "+diagnostic(key)+" not found"+suffix, span);
            if (context)read_location(base.obj, key, span);
            return *value;
        }
        if (base.tag != Tag::Array && base.tag != Tag::String)fail(nonindex(base, level), span);
        if (!key.integral()) {
            std::string detail = (key.tag == Tag::String || key.number())?" "+diagnostic(key):"";
            fail(type_name(base)+" index"+suffix+" must be an integer (got "+type_name(key)+detail+")", span);
        }
        size_t length = base.tag == Tag::Array?base.as<Sequence>()->values.size():base.as<String>()->chars().size()-1;
        int64_t position;
        try {
            position = index_number(key);
        } catch (const std::out_of_range&) {
            fail("index "+diagnostic(key)+" out of bounds"+suffix+" (length "+std::to_string(length)+")", span);
        }
        if (position<0)position += int64_t(length);
        if (position<0 || uint64_t(position) >= length)fail("index "+diagnostic(key)+" out of bounds"+suffix+" (length "+std::to_string(length)+")", span);
        if (context)read_location(base.obj, key, span);
        if (base.tag == Tag::Array)return base.as<Sequence>()->values[size_t(position)];
        auto*s = base.as<String>();
        auto&ch = s->chars();
        return character(std::string_view(s->text).substr(ch[position], ch[position+1]-ch[position]));
    }
    Value VM::read_field(Value base, int name, Span span) {
        if (base.tag == Tag::Edit || base.tag == Tag::Error || base.tag == Tag::Receipt || base.tag == Tag::Result)return edit_field(base, name, span);
        auto field = module.names[name];
        if (base.tag != Tag::Record)fail("cannot access field '"+field+"' on "+type_name(base)+(base.tag == Tag::Dict?"; use indexing for dictionary keys":""), span);
        auto*r = base.as<Record>();
        auto i = std::find(r->schema->fields.begin(), r->schema->fields.end(), field);
        if (i == r->schema->fields.end()) {
            std::string available;
            for (size_t j = 0; j<std::min<size_t>(12, r->schema->fields.size()); ++j) {
                if (j)available += ", ";
                available += r->schema->fields[j];
            }
            if (available.empty())available = "(none)";
            if (r->schema->fields.size()>12)available += ", ...";
            fail(r->schema->name+" has no field '"+field+"'; available fields: "+available, span);
        }
        if (context)read_location(r, module.name_values[name], span);
        return r->fields[size_t(i-r->schema->fields.begin())];
    }
    Value VM::read_place(const Place&p) {
        if (p.binding) {
            if (context)read_location(p.target, module.name_values[p.name], p.span, 1);
            return p.old;
        }
        if (p.field >= 0)return read_field(Value::object(p.target), p.field, p.span);
        return read_index(Value::object(p.target), p.key, p.span, p.level);
    }
    void VM::write_place(const Place&p, Value value) {
        if (p.binding) {
            store_binding(static_cast<Env*>(p.target), p.name, value, p.span);
            return;
        }
        if (!context && !trace_enabled && !p.target->tracking && p.target->kind == Tag::Array && small_int(p.key)) {
            auto& items = static_cast<Sequence*>(p.target)->values;
            int64_t index = p.key.i<0?p.key.i+int64_t(items.size()):p.key.i;
            if (index >= 0 && uint64_t(index)<items.size()) {
                items[size_t(index)] = value;
                return;
            }
        }
        auto suffix = " at level "+std::to_string(p.level);
        Value base = Value::object(p.target);
        if (p.field >= 0) {
            permit(p.target, module.name_values[p.field], p.span);
            auto*r = static_cast<Record*>(p.target);
            auto it = std::find(r->schema->fields.begin(), r->schema->fields.end(), module.names[p.field]);
            r->fields[size_t(it-r->schema->fields.begin())] = value;
            wrote(p.target, module.name_values[p.field], false, p.span);
            return;
        }
        if (base.tag == Tag::String)fail(p.key.tag == Tag::Slice?"cannot assign to string slice"+suffix+"; strings are immutable":"cannot assign to string index"+suffix+"; strings are immutable", p.span);
        if (p.key.tag == Tag::Slice) {
            if (base.tag != Tag::Array || value.tag != Tag::Array)fail("slice assignment requires an array target and array value"+suffix+" (got "+type_name(base)+" and "+type_name(value)+")", p.span);
            auto*a = base.as<Sequence>();
            auto[start, stop, step] = slice_indices(p.key.as<Slice>(), a->values.size());
            auto replacement = value.as<Sequence>()->values;
            std::vector<size_t>positions;
            for (int64_t n = start; step>0?n<stop:n>stop; ) {
                positions.push_back(size_t(n));
                if (step>0 && n>INT64_MAX-step || step<0 && n<INT64_MIN-step)break;
                n += step;
            }
            if (step != 1 && positions.size() != replacement.size())fail("extended slice assignment length mismatch"+suffix+" (expected "+std::to_string(positions.size())+" values, got "+std::to_string(replacement.size())+")", p.span);
            permit(p.target, p.key, p.span);
            if (step == 1) {
                size_t begin = size_t(start), end = size_t(std::max(start, stop));
                a->values.erase(a->values.begin()+begin, a->values.begin()+end);
                a->values.insert(a->values.begin()+begin, replacement.begin(), replacement.end());
            } else for (size_t n = 0; n<positions.size(); ++n)a->values[positions[n]] = replacement[n];
            ++a->mutation;
            wrote(p.target, p.key, true, p.span);
            return;
        }
        if (base.tag == Tag::Dict) {
            if (!hashable(p.key))fail("dictionary key"+suffix+" must be hashable (got "+type_name(p.key)+")", p.span);
            auto*d = base.as<Mapping>();
            bool structural = !d->get(p.key);
            permit(p.target, p.key, p.span);
            d->put(p.key, value);
            wrote(p.target, p.key, structural, p.span);
            return;
        }
        if (base.tag != Tag::Array)fail(nonindex(base, p.level), p.span);
        // Revalidate against the current array: the RHS may have resized it.
        if (!p.key.integral())fail("array index"+suffix+" must be an integer (got "+type_name(p.key)+(p.key.tag == Tag::String || p.key.number()?" "+diagnostic(p.key):"")+")", p.span);
        int64_t index;
        try {
            index = index_number(p.key);
        } catch (const std::out_of_range&) {
            fail("index "+diagnostic(p.key)+" out of bounds"+suffix+" (length "+std::to_string(base.as<Sequence>()->values.size())+")", p.span);
        }
        int64_t check = index<0?index+int64_t(base.as<Sequence>()->values.size()):index;
        if (check<0 || uint64_t(check) >= base.as<Sequence>()->values.size())fail("index "+diagnostic(p.key)+" out of bounds"+suffix+" (length "+std::to_string(base.as<Sequence>()->values.size())+")", p.span);
        auto*a = base.as<Sequence>();
        if (index<0)index += int64_t(a->values.size());
        permit(p.target, p.key, p.span);
        a->values[size_t(index)] = value;
        wrote(p.target, p.key, false, p.span);
    }

    // Both a source call and a higher-order builtin enter through this gate.
    // An immediate result keeps execution in the caller. Otherwise the callee
    // has a fully rooted frame and the usual VM trampoline resumes it.
    std::optional<Value> VM::invoke_function(Function* fn, std::span<const Value> args,
                                             const std::vector<int>& labels, Span span) {
        const auto& unit = module.units[fn->unit];
        if (!context && !trace_enabled && !gc_stress && labels.empty()) {
            if (args.size() == 1 && small_int(args.front()) && !unit.integer_code.empty()) {
                if (auto value = run_integer_function(fn, args.front())) return value;
            }
            if (unit.leaf_region >= 0) {
                Value value;
                auto status = call_leaf_region(fn, args, span, value);
                if (status == LeafStatus::Returned) return value;
                if (status == LeafStatus::Materialized) return {};
            }
        }
        push_function(fn, args, labels, span);
        return {};
    }

    void VM::push_function(Function*fn, std::span<const Value>args, const std::vector<int>&labels, Span span) {
        if (call_depth >= max_depth)fail("function call depth exceeds the limit of "+std::to_string(max_depth), span);
        auto&unit = module.units[fn->unit];
        if (frames.size() <= depth)frames.emplace_back();
        auto&f = frames[depth];
        f.unit = fn->unit;
        f.ip = 0;
        f.stack.clear();
        f.places.clear();
        f.iterators.clear();
        f.builtin.reset();
        f.pending_parameters.clear();
        f.callable = true;
        f.call_span = span;
        f.call_name = fn->name.empty()?"<anonymous>":fn->name;
        if (!f.local || f.local->escaped || f.local->tracking)f.local = make<Env>(module.names.size());
        else f.local->clear();
        Env*env = f.local;
        f.scopes = fn->closure;
        if (context) {
            for (auto*&scope:f.scopes)scope = context_scope(*this, scope);
            context->locals.insert(env);
        }
        f.scopes.push_back(env);
        f.scope_base = f.scopes.size();
        bool defaults = std::any_of(unit.params.begin(), unit.params.end(), [](auto p) {
            return p.second;
        });
        bool direct = unit.declared && unit.variadic<0 && labels.empty() && args.size() == unit.params.size() && !defaults;
        if (!unit.declared) {
            if (!labels.empty())fail("variadic functions accept positional arguments only", span);
            env->put(unit.variadic, array(std::vector<Value>(args.begin(), args.end())));
        }
        else if (direct) {
            for (size_t i = 0; i<args.size(); ++i)env->put(unit.params[i].first, args[i]);
        }
        else {
            std::unordered_map<int, Value>supplied;
            std::vector<Value>variadic;
            bool named = false;
            size_t position = 0;
            for (size_t i = 0; i<args.size(); ++i) {
                int label = labels.empty()?-1:labels[i];
                if (label<0) {
                    if (named)fail("positional arguments must precede named arguments", span);
                    if (unit.variadic >= 0) {
                        variadic.push_back(args[i]);
                        continue;
                    }
                    if (position >= unit.params.size()) {
                        size_t count = labels.empty()?args.size():size_t(std::count(labels.begin(), labels.end(), -1));
                        fail("too many positional arguments (expected at most "+std::to_string(unit.params.size())+", got "+std::to_string(count)+")", span);
                    }
                    label = unit.params[position++].first;
                } else {
                    named = true;
                    if (std::none_of(unit.params.begin(), unit.params.end(), [&](auto p) {
                        return p.first == label;
                    })) {
                        std::string expected;
                        for (size_t j = 0; j<std::min<size_t>(12, unit.params.size()); ++j) {
                            if (j)expected += ", ";
                            expected += module.names[unit.params[j].first];
                        }
                        if (expected.empty())expected = "(none)";
                        if (unit.params.size()>12)expected += ", ...";
                        fail("unknown argument '"+module.names[label]+"'; declared parameters: "+expected, span);
                    }
                }
                if (supplied.contains(label))fail("multiple values for argument '"+module.names[label]+"'", span);
                supplied.emplace(label, args[i]);
            }
            for (auto[name, has_default]:unit.params) {
                if (!supplied.contains(name) && !has_default) {
                    std::string hint = unit.variadic<0?"":"; '"+module.names[name]+"' is a named option: use "+module.names[name]+"=...; positional arguments are collected in '"+module.names[unit.variadic]+"'";
                    fail("missing required argument '"+module.names[name]+"'"+hint, span);
                }
                env->put(name, !defaults && supplied.contains(name)?supplied.at(name):Value::special(Tag::Unbound));
            }
            if (defaults)f.pending_parameters = std::move(supplied);
            if (unit.variadic >= 0)env->put(unit.variadic, array(std::move(variadic)));
        }
        ++depth;
        ++call_depth;
        if (trace_enabled)trace("call", span, f.call_name);
    }
    void VM::return_value(Value value) {
        auto&f = frames[depth-1];
        if (context && depth == context->frame_depth)fail("control flow cannot leave an edit block", context->span);
        if (f.callable) {
            if (trace_enabled)trace("return", f.call_span, format(value));
            --call_depth;
        }
        bool main = !f.callable && !f.builtin && depth == 1;
        if (!f.builtin)for (size_t i = f.scope_base; i<f.scopes.size(); ++i)release_scope(f.scopes[i]);
        f.stack.clear();
        f.scopes.clear();
        f.places.clear();
        f.iterators.clear();
        f.builtin.reset();
        f.pending_parameters.clear();
        if (f.local && !main) {
            if (f.local->escaped || f.local->tracking)f.local = nullptr;
            else f.local->clear();
        }
        --depth;
        if (depth)frames[depth-1].stack.push_back(value);
        else last_result = value;
    }
    void VM::call(Value callee, std::vector<Value>args, std::vector<int>labels, Span span) {
        if (callee.tag == Tag::Function) {
            if (auto result = invoke_function(callee.as<Function>(), args, labels, span))
                frames[depth-1].stack.push_back(*result);
            return;
        }
        if (callee.tag == Tag::Builtin) {
            const auto& builtin = *callee.as<Builtin>();
            const auto& name = builtin.name;
            if (trace_enabled)trace("builtin", span, name);
            auto bound = bind_builtin(builtin, args, labels, span);
            if (context && name != "preview" && name != "changes" && name != "inverse" && name != "compose" && name != "conflicts")for (auto v:args)observe(v);
            try {
                auto result = start_builtin(builtin, std::move(bound), span);
                if (result)frames[depth-1].stack.push_back(*result);
            } catch (const std::invalid_argument& error) {
                fail("invalid "+name+" operation: "+error.what(), span);
            }
            catch (const std::overflow_error& error) {
                fail("invalid "+name+" operation: "+error.what(), span);
            }
            return;
        }
        if (callee.tag == Tag::Error && callee.as<Error>()->constructor) {
            std::optional<Value> supplied;
            bool named = false;
            for (size_t i = 0; i<args.size(); ++i) {
                int label = labels.empty()?-1:labels[i];
                if (label<0) {
                    if (named)fail("positional arguments must precede named arguments", span);
                    if (i>0)fail("too many positional arguments (expected at most 1, got "+std::to_string(std::count(labels.begin(), labels.end(), -1)+(labels.empty()?args.size():0))+")", span);
                } else {
                    named = true;
                    if (module.names[label] != "message")fail("unknown argument '"+module.names[label]+"'; declared parameters: message", span);
                }
                if (supplied)fail("multiple values for argument 'message'", span);
                supplied = args[i];
            }
            Value message = supplied?*supplied:string("");
            if (message.tag != Tag::String)fail("error message must be a string", span);
            auto*e = make<Error>("user", message.as<String>()->text, span);
            e->source = source_line(span.row);
            e->diagnostic = render(Failure(e->message, span));
            e->diagnostic.replace(1, 14, "Error");
            frames[depth-1].stack.push_back(Value::object(e));
            return;
        }
        if (!labels.empty())fail("named arguments require a function with declared parameters", span);
        if (callee.tag == Tag::Schema) {
            auto*s = callee.as<Schema>();
            if (args.size()>s->fields.size())fail(s->name+" received too many constructor arguments (expected at most "+std::to_string(s->fields.size())+", got "+std::to_string(args.size())+")", span);
            args.resize(s->fields.size());
            frames[depth-1].stack.push_back(record(s, std::move(args)));
            return;
        }
        fail("attempt to call a non-function (got "+type_name(callee)+")", span);
    }

    Value VM::next_character(Iterator& it) {
        auto* string = it.source.as<String>();
        if (!it.byte_position) string->validate();
        const auto& text = string->text;
        const size_t start = it.byte_position;
        const auto lead = static_cast<unsigned char>(text[start]);
        // All Bang strings have already passed UTF-8 validation.
        it.byte_position += lead < 0x80 ? 1 : lead < 0xe0 ? 2 : lead < 0xf0 ? 3 : 4;
        ++it.position;
        return character(std::string_view(text).substr(start, it.byte_position - start));
    }

    void VM::run() {
        frames.emplace_back();
        depth = 1;
        frames[0].unit = 0;
        frames[0].local = make<Env>(module.names.size());
        frames[0].scopes.push_back(frames[0].local);
        frames[0].scope_base = 1;
        while (depth) {
            poll_interrupt();
            if (gc_stress || allocated_since_gc>gc_threshold)collect();
            if (frames[depth-1].builtin) {
                try {
                    resume_builtin();
                } catch (const Failure&e) {
                    if (!capture_failure(e))throw;
                }
                continue;
            }
            auto&f = frames[depth-1];
            const auto&unit = module.units[f.unit];
            if (f.ip >= unit.code.size())throw std::runtime_error("instruction pointer outside verified code");
            size_t pc = f.ip++;
            Instruction in = unit.code[pc];
            if ((in.flags & RegionEntry) && !context &&
                run_loop_region(module.units[f.unit].regions[unit.loop_entries.at(uint32_t(pc))], f))
                continue;
            Span span = module.spans[unit.spans[pc]];
            uint32_t a = in.arg;
            ++instructions;
            auto pop_value = [&]() {
                Value v = f.stack.back();
                f.stack.pop_back();
                return v;
            };
            try {
                if (context) {
                    if (unit.work[pc])tick(unit.work[pc]);
                    if (in.flags & ObserveTruth)truth(f.stack.back());
                }
                switch (in.op) {
                    case Op::CONST:f.stack.push_back(module.constants[a]);
                    break;
                    case Op::LOAD: {
                        if ((in.flags & ParameterSlot) && !context && f.local->slots[a].tag != Tag::Unbound) {
                            Value v = f.local->slots[a], result;
                            if ((in.flags & FusedOperands) && !gc_stress && small_int(v)) {
                                Value rhs = module.constants[unit.code[pc+1].arg];
                                if (inline_integer(BinaryOp(unit.code[pc+2].reserved), v.i, rhs.i, result)) {
                                    f.stack.push_back(result);
                                    f.ip += 2;
                                    break;
                                }
                            }
                            f.stack.push_back(v);
                        } else if (!context && f.scopes.back()->present[a] && f.scopes.back()->slots[a].tag != Tag::Unbound)
                        f.stack.push_back(f.scopes.back()->slots[a]);
                        else f.stack.push_back(read_name(int(a), span));
                        break;
                    }
                    case Op::STORE: {
                        Value v = pop_value();
                        if ((in.flags & ParameterSlot) && !context && !trace_enabled && !f.local->tracking)f.local->slots[a] = v;
                        else store_name(int(a), v, span);
                        break;
                    }
                    case Op::POP:pop_value();
                    break;
                    case Op::DUP:f.stack.push_back(f.stack.back());
                    break;
                    case Op::UNARY: {
                        Value v = pop_value();
                        f.stack.push_back(unary(module.names[a], v, span));
                        break;
                    }
                    case Op::BINARY: {
                        auto& stack = f.stack;
                        Value rhs = stack.back(), lhs = stack[stack.size()-2], result;
                        if ((in.flags & FusedOperands) && !context && !gc_stress &&
                            (lhs.tag == Tag::Array || rhs.tag == Tag::Array)) {
                            const auto operand = unit.code[pc+1];
                            Value tail;
                            if (operand.op == Op::CONST) tail = module.constants[operand.arg];
                            else {
                                for (auto it = f.scopes.rbegin(); it != f.scopes.rend(); ++it) {
                                    if ((*it)->present[operand.arg]) { tail = (*it)->slots[operand.arg]; break; }
                                }
                            }
                            std::vector<Value> values;
                            if (integer_array_pair(BinaryOp(in.reserved), BinaryOp(unit.code[pc+2].reserved),
                                                   lhs, rhs, tail, values)) {
                                stack.pop_back();
                                stack.back() = array(std::move(values));
                                f.ip += 2;
                                break;
                            }
                        }
                        if (!context && small_int(lhs) && small_int(rhs) && inline_integer(BinaryOp(in.reserved), lhs.i, rhs.i, result)) {
                            stack.pop_back();
                            stack.back() = result;
                        } else if (!context && lhs.tag == Tag::String && rhs.tag == Tag::String && (BinaryOp(in.reserved) == BinaryOp::Equal || BinaryOp(in.reserved) == BinaryOp::NotEqual)) {
                            bool same = lhs.obj == rhs.obj || lhs.as<String>()->text == rhs.as<String>()->text;
                            stack.pop_back();
                            stack.back() = Value::boolean(same == (BinaryOp(in.reserved) == BinaryOp::Equal));
                        } else {
                            stack.resize(stack.size()-2);
                            stack.push_back(binary(module.names[a], lhs, rhs, span));
                        }
                        break;
                    }
                    case Op::JUMP:f.ip = a;
                    break;
                    case Op::FALSE_JUMP:if (!truth(pop_value()))f.ip = a;
                    break;
                    case Op::SHORT_AND:case Op::SHORT_OR: {
                        bool yes = truth(f.stack.back());
                        if (in.op == Op::SHORT_AND?!yes:yes)f.ip = a;
                        else pop_value();
                        break;
                    }
                    case Op::ENTER: {
                        auto*e = acquire_scope();
                        f.scopes.push_back(e);
                        if (context)context->locals.insert(e);
                        break;
                    }
                    case Op::LEAVE:if (f.scopes.size() <= 1)throw std::runtime_error("scope underflow");
                    release_scope(f.scopes.back());
                    f.scopes.pop_back();
                    break;
                    case Op::ITER_BEGIN: {
                        Value bound = pop_value();
                        observe(bound, false);
                        Iterator it;
                        it.source = bound;
                        if (small_int(bound)) {
                            it.range = true;
                            it.bound = bound.i;
                            it.step = it.bound<0?-1:1;
                        } else if (bound.integral()) {
                            it.range = true;
                            it.wide_range = true;
                            it.step = bound.as<BigInteger>()->value<0?-1:1;
                            it.wide_position = Value::integer(0);
                        } else if (bound.tag == Tag::Array || bound.tag == Tag::Set || bound.tag == Tag::Frozen)it.mutation = bound.as<Sequence>()->mutation;
                        else if (bound.tag == Tag::Dict)it.mutation = bound.as<Mapping>()->mutation;
                        else if (bound.tag != Tag::String)fail("bound not iterable", span);
                        f.iterators.push_back(it);
                        break;
                    }
                    case Op::ITER_NEXT: {
                        if (context)tick();
                        auto& it = f.iterators.back();
                        if ((in.flags & FusedOperands) && !context && !gc_stress && it.range && !it.wide_range) {
                            auto site = unit.compounds[in.reserved];
                            auto* accumulator = binding_scope(int(site.target));
                            auto* iterator_binding = binding_scope(int(site.rhs));
                            auto initial = accumulator->slots[site.target];
                            if (!accumulator->tracking && !iterator_binding->tracking && accumulator->present[site.target] && small_int(initial)) {
                                int64_t start = it.position, position = start;
                                Value current = initial;
                                const auto op = BinaryOp(site.binary);
                                auto reduce = [&](auto combine) {
                                    while (position != it.bound) {
                                        Value next;
                                        if (!combine(current.i, position, next) || !small_int(next))break;
                                        current = next;
                                        position += it.step;
                                        if ((uint64_t(position) & 4095) == 0 && interrupt_flag && *interrupt_flag) break;
                                    }
                                };
                                if (op == BinaryOp::Add) {
                                    reduce([](int64_t x, int64_t y, Value& result) {
                                        return inline_integer(BinaryOp::Add, x, y, result);
                                    });
                                } else reduce([op](int64_t x, int64_t y, Value& result) {
                                    return inline_integer(op, x, y, result);
                                });
                                if (position != start) {
                                    accumulator->slots[site.target] = current;
                                    iterator_binding->put(int(site.rhs), Value::integer(position-it.step));
                                    it.position = position;
                                }
                                poll_interrupt();
                                if (position == it.bound) {
                                    f.ip = a;
                                    break;
                                }
                            }
                        }
                        bool done = false;
                        Value v;
                        if (it.wide_range) {
                            Big position = as_big(it.wide_position);
                            const auto& end = it.source.as<BigInteger>()->value;
                            done = it.step>0?position >= end:position <= end;
                            if (!done) {
                                v = it.wide_position;
                                position += int(it.step);
                                it.wide_position = integer(std::move(position));
                            }
                        } else if (it.range) {
                            done = it.step>0?it.position >= it.bound:it.position <= it.bound;
                            if (!done) {
                                v = Value::integer(it.position);
                                it.position += it.step;
                            }
                        } else if (it.source.tag == Tag::Dict) {
                            auto*m = it.source.as<Mapping>();
                            if (m->mutation != it.mutation)fail("collection changed during iteration", span);
                            done = uint64_t(it.position) >= m->entries.size();
                            if (!done)v = m->entries[it.position++].first;
                        } else if (it.source.tag == Tag::String) {
                            done = it.byte_position == it.source.as<String>()->text.size();
                            if (!done)v = next_character(it);
                        } else {
                            auto*s = it.source.as<Sequence>();
                            if (it.source.tag != Tag::Array && s->mutation != it.mutation)fail("collection changed during iteration", span);
                            done = uint64_t(it.position) >= s->values.size();
                            if (!done)v = s->values[it.position++];
                        }
                        if (done)f.ip = a;
                        else f.stack.push_back(v);
                        break;
                    }
                    case Op::ITER_END:f.iterators.pop_back();
                    break;
                    case Op::FUNCTION: {
                        auto&u = module.units[a];
                        for (auto*e:f.scopes)e->escaped = true;
                        auto*fn = make<Function>(int(a), u.name, u.line, f.scopes);
                        if (context)context->functions.insert(fn);
                        f.stack.push_back(Value::object(fn));
                        break;
                    }
                    case Op::SCHEMA: {
                        auto*s = module.schemas[a];
                        f.stack.push_back(Value::object(make<Schema>(s->name, s->fields)));
                        break;
                    }
                    case Op::ARRAY: {
                        std::vector<Value>values(f.stack.end()-a, f.stack.end());
                        f.stack.resize(f.stack.size()-a);
                        f.stack.push_back(array(std::move(values)));
                        break;
                    }
                    case Op::SLICE: {
                        auto descriptor = module.slices[a];
                        unsigned mask = unsigned(descriptor[0]);
                        std::array<Value, 3>b{};
                        for (int i = 2; i >= 0; --i)if (mask&(1u<<i))b[i] = pop_value();
                        static constexpr const char*roles[] = {"start", "stop", "step"};
                        for (int i = 0; i<3; ++i)if ((mask&(1u<<i)) && !b[i].integral())fail("slice "+std::string(roles[i])+" must be an integer (got "+type_name(b[i])+")", module.spans[descriptor[i+1]]);
                        if ((mask&4) && !plain_truth(b[2]))fail("slice step cannot be zero", module.spans[descriptor[3]]);
                        f.stack.push_back(Value::object(make<Slice>(b, uint8_t(mask))));
                        break;
                    }
                    case Op::INDEX: {
                        Value key = pop_value(), base = pop_value();
                        f.stack.push_back(read_index(base, key, span, int(a)));
                        break;
                    }
                    case Op::FIELD: {
                        Value base = pop_value();
                        f.stack.push_back(read_field(base, int(a), span));
                        break;
                    }
                    case Op::PLACE_NAME: {
                        if ((in.flags & FusedOperands) && !context && !gc_stress) {
                            const auto& site = unit.compounds[in.reserved];
                            auto* target = binding_scope(int(a));
                            auto lhs = target->slots[a];
                            Value rhs, result;
                            if (site.constant)rhs = module.constants[site.rhs];
                            else for (auto it = f.scopes.rbegin(); it != f.scopes.rend(); ++it)if ((*it)->present[site.rhs]) {
                                rhs = (*it)->slots[site.rhs];
                                break;
                            }
                            if (!target->tracking && target->present[a] && small_int(lhs) && small_int(rhs) && inline_integer(BinaryOp(site.binary), lhs.i, rhs.i, result)) {
                                target->slots[a] = result;
                                f.ip += 4;
                                break;
                            }
                        }
                        Value current;
                        bool found = false;
                        for (auto it = f.scopes.rbegin(); it != f.scopes.rend(); ++it)if ((*it)->present[a]) {
                            current = (*it)->slots[a];
                            found = true;
                            break;
                        }
                        if (!found) {
                            auto b = builtin_by_name.find(int(a));
                            if (b != builtin_by_name.end())current = b->second;
                            else current = Value::special(Tag::Unbound);
                        }
                        f.places.push_back({binding_scope(int(a)),{}, int(a), -1, 0, span, true, current});
                        break;
                    }
                    case Op::PLACE_INDEX: {
                        Value key = pop_value(), base = pop_value();
                        if (!base.heap())fail(nonindex(base, int(a)), span);
                        f.places.push_back({base.obj, key, -1, -1, int(a), span, false,{}});
                        break;
                    }
                    case Op::PLACE_FIELD: {
                        Value base = pop_value();
                        if (base.tag == Tag::Edit || base.tag == Tag::Error || base.tag == Tag::Result || base.tag == Tag::Receipt)fail("edit values, errors, results, and receipts are read-only", span);
                        if (base.tag != Tag::Record || std::find(base.as<Record>()->schema->fields.begin(), base.as<Record>()->schema->fields.end(), module.names[a]) == base.as<Record>()->schema->fields.end())read_field(base, int(a), span);
                        f.places.push_back({base.obj,{}, -1, int(a), 0, span, false,{}});
                        break;
                    }
                    case Op::READ_PLACE: {
                        auto&p = f.places.back();
                        Value current;
                        if (p.binding) {
                            current = read_name(p.name, span);
                        } else current = read_place(p);
                        if (a) {
                            Value rhs = pop_value();
                            f.stack.push_back(current);
                            f.stack.push_back(rhs);
                        } else f.stack.push_back(current);
                        break;
                    }
                    case Op::WRITE_PLACE: {
                        Value v = pop_value();
                        Place p = f.places.back();
                        f.places.pop_back();
                        if (p.binding)p.span = span;
                        write_place(p, v);
                        break;
                    }
                    case Op::UNPACK: {
                        auto v = f.stack.back();
                        if (v.tag != Tag::Array)fail("multi-variable assignment right hand must be type list", span);
                        if (v.as<Sequence>()->values.size()<a)fail("not enough values to unpack", span);
                        break;
                    }
                    case Op::CALL: {
                        const auto&site = module.calls[a];
                        size_t pos = f.stack.size()-size_t(site.count)-1;
                        Value callee = f.stack[pos];
                        if (callee.tag == Tag::Function) {
                            std::span<const Value> args(f.stack.data()+pos+1, size_t(site.count));
                            auto result = invoke_function(callee.as<Function>(), args, site.labels, span);
                            f.stack.resize(pos);
                            if (result) f.stack.push_back(*result);
                        } else {
                            std::vector<Value>args(f.stack.begin()+pos+1, f.stack.end());
                            f.stack.resize(pos);
                            call(callee, std::move(args), site.labels, span);
                        }
                        break;
                    }
                    case Op::HAS_ARGUMENT: {
                        auto value = f.pending_parameters.extract(int(a));
                        if (value)f.local->slots[a] = value.mapped();
                        f.stack.push_back(Value::boolean(f.local->slots[a].tag != Tag::Unbound));
                        break;
                    }
                    case Op::INIT_PARAMETER:store_binding(f.local, int(a), f.stack.back(), span, true);
                    break;
                    case Op::RETURN_CHECK:if (!call_depth)fail(a?"'return edit' is only valid inside a function":"cannot return outside of function scope", span);
                    break;
                    case Op::ESCAPE:fail(a?"cannot continue outside of loop scope":"cannot break outside of loop scope", span);
                    case Op::RETURN:case Op::HALT: {
                        Value v = pop_value();
                        return_value(v);
                        break;
                    }
                    case Op::FORMAT: {
                        Value v = pop_value();
                        observe(v);
                        try {
                            f.stack.push_back(string(format(v)));
                        }
                        catch (const std::invalid_argument&) {
                            fail("value cannot be formatted as a string", span);
                        }
                        catch (const std::overflow_error&) {
                            fail("value cannot be formatted as a string", span);
                        }
                        break;
                    }
                    case Op::CONCAT: {
                        Value right = pop_value(), left = pop_value();
                        if (right.tag != Tag::String || left.tag != Tag::String)throw std::runtime_error("invalid bytecode concatenation operands");
                        f.stack.push_back(string(left.as<String>()->text+right.as<String>()->text));
                        break;
                    }
                    case Op::STAGE_BEGIN:stage_begin(int(a), span);
                    break;
                    case Op::STAGE_ROOT:stage_root(int(a), span);
                    break;
                    case Op::STAGE_GRANT:stage_grant(span);
                    break;
                    case Op::STAGE_END:stage_finish(span);
                    break;
                    case Op::OBSERVE_TRUTH:if (context)truth(f.stack.back());
                    break;
                    case Op::TICK:if (context)tick(a);
                    break;
                    case Op::TRACE:if (trace_enabled)trace("statement", module.names[a] == "ExpressionNode"?Span{0, 0, 0}:span, module.names[a]);
                    break;
                    default:throw std::runtime_error("unknown verified opcode");
                }
            } catch (const Failure&e) {
                if (!capture_failure(e))throw;
            } catch (const std::invalid_argument&e) {
                Failure failure(e.what(), span);
                if (!capture_failure(failure))throw failure;
            } catch (const std::out_of_range&e) {
                Failure failure("invalid assignment target or index", span);
                if (!capture_failure(failure))throw failure;
            }
        }
    }
}

