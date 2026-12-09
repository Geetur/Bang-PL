#include "edit_profile.hpp"
#include "edits.hpp"
#include <numeric>

namespace bang {
    static Resource whole() {
        return {ResourceKind::Whole,{},{}};
    }
    static Resource shape() {
        return {ResourceKind::Shape,{},{}};
    }
    static bool paired(Obj*o) {
        return o->kind == Tag::Environment || o->kind == Tag::Dict || o->kind == Tag::Record;
    }
    bool editable(Value v) {
        return v.tag == Tag::Array || v.tag == Tag::Dict || v.tag == Tag::Record || v.tag == Tag::Set || v.tag == Tag::Frozen;
    }
    static bool tracked_type(Obj*o) {
        return o->kind == Tag::Environment || editable(Value::object(o));
    }
    void Frozen::trace(std::vector<Obj*>&out)const{edge(out, scalar); for (auto v:seq)edge(out, v); for (auto[k, v]:pairs) {
        edge(out, k);
        edge(out, v);
    }
    }
    static void trace_locations(std::vector<Obj*>&out, const Locations&locations) {
        for (auto&l:locations) {
            out.push_back(l.object);
            edge(out, l.resource.key);
        }
    }
    void Graph::trace(std::vector<Obj*>&out)const{for (auto&[o, s]:states) {
        out.push_back(o);
        s.trace(out);
    }
    for (auto&[o, s]:stamps) {
        out.push_back(o);
        for (auto&[k, _]:s.versions)edge(out, k.key);
    }
    }
    void Plan::trace(std::vector<Obj*>&out)const{before.trace(out); after.trace(out); trace_locations(out, reads); trace_locations(out, writes); trace_locations(out, bindings); for (auto&[k, deps]:dependencies) {
        out.push_back(k.object);
        edge(out, k.resource.key);
        trace_locations(out, deps);
    }
    for (auto&r:roots) {
        out.push_back(r.object);
        edge(out, r.resource.key);
    }
    for (auto a:allowed)out.push_back(a); for (auto&[_, origin]:origins) {
        trace_locations(out, origin.reads);
        trace_locations(out, origin.writes);
    }
    for (auto&[l, _]:positions) {
        out.push_back(l.object);
        edge(out, l.resource.key);
    }
    if (error)out.push_back(error); }
    void Context::trace(std::vector<Obj*>&out)const{graph.trace(out); for (auto[a, b]:copies) {
        out.push_back(a);
        out.push_back(b);
    }
    for (auto e:saved_scopes)out.push_back(e); for (auto v:root_values)edge(out, v); trace_locations(out, reads); trace_locations(out, writes); trace_locations(out, bindings); for (auto&a:allowed)out.push_back(a); for (auto&[l, deps]:dependencies) {
        out.push_back(l.object);
        edge(out, l.resource.key);
        trace_locations(out, deps);
    }
    for (auto&[l, _]:positions) {
        out.push_back(l.object);
        edge(out, l.resource.key);
    }
    }
    Tracking& track(VM&vm, Obj*o) {
        if (!o->tracking) {
            o->tracking = std::make_unique<Tracking>();
            o->tracking->uid = ++vm.next_revision;
            if (o->kind == Tag::Array) {
                auto n = static_cast<Sequence*>(o)->values.size();
                o->tracking->stamp.slots.reserve(n);
                for (size_t i = 0; i<n; ++i)o->tracking->stamp.slots.push_back({0, i});
            }
            if (o->kind == Tag::Environment)o->escaped = true;
        }
        return *o->tracking;
    }
    Frozen frozen_state(VM&vm, Obj*o) {
        Frozen out;
        if (paired(o)) {
            out.kind = Frozen::Kind::Pairs;
            if (o->kind == Tag::Environment) {
                auto*e = static_cast<Env*>(o);
                out.pairs.reserve(e->order.size());
                for (int n:e->order)out.pairs.emplace_back(vm.module.name_values[n], e->slots[n]);
            } else if (o->kind == Tag::Dict)out.pairs = static_cast<Mapping*>(o)->entries;
            else {
                auto*r = static_cast<Record*>(o);
                out.pairs.reserve(r->fields.size());
                for (size_t i = 0; i<r->fields.size(); ++i) {
                    auto found = vm.module.name_ids.find(r->schema->fields[i]);
                    Value key = found == vm.module.name_ids.end()?vm.string(r->schema->fields[i]):vm.module.name_values[found->second];
                    out.pairs.emplace_back(key, r->fields[i]);
                }
            }
        } else {
            out.kind = Frozen::Kind::Sequence;
            out.seq = static_cast<Sequence*>(o)->values;
        }
        return out;
    }
    bool frozen_same(const Frozen&a, const Frozen&b) {
        if (a.kind != b.kind)return false;
        if (a.kind == Frozen::Kind::Scalar)return state_same(a.scalar, b.scalar);
        if (a.kind == Frozen::Kind::Slots)return a.slots == b.slots;
        if (a.kind == Frozen::Kind::Sequence) {
            if (a.seq.size() != b.seq.size())return false;
            for (size_t i = 0; i<a.seq.size(); ++i)if (!state_same(a.seq[i], b.seq[i]))return false;
            return true;
        }
        if (a.pairs.size() != b.pairs.size())return false;
        for (size_t i = 0; i<a.pairs.size(); ++i)if (!state_same(a.pairs[i].first, b.pairs[i].first) || !state_same(a.pairs[i].second, b.pairs[i].second))return false;
        return true;
    }
    static Rev point_revision(const Stamp&s, const Resource&r) {
        auto p = s.versions.find(r);
        return p == s.versions.end()?Rev{}:p->second;
    }
    static uint64_t revnum(Rev r) {
        return r?r->number:0;
    }
    Frozen Graph::value(const Location&l)const{
    const auto&state = states.at(l.object); const auto&r = l.resource; if (r.kind == ResourceKind::Whole)return state; if (r.kind == ResourceKind::Shape) {
        Frozen out;
        if (l.object->kind == Tag::Array) {
            out.kind = Frozen::Kind::Slots;
            out.slots = stamps.at(l.object).slots;
        } else if (paired(l.object)) {
            out.kind = Frozen::Kind::Sequence;
            for (auto[k, _]:state.pairs)out.seq.push_back(k);
        } else return state;
        return out;
    }
    if (r.kind == ResourceKind::Item) {
        auto&slots = stamps.at(l.object).slots;
        auto it = std::find(slots.begin(), slots.end(), r.slot);
        if (it != slots.end()) {
            size_t index = size_t(it-slots.begin());
            if (index<state.seq.size())return Frozen(state.seq[index]);
        }
        return Frozen(Value::special(Tag::Absent));
    }
    for (auto[k, v]:state.pairs)if (equal(k, r.key))return Frozen(v); return Frozen(Value::special(Tag::Absent));
    }
    bool Graph::version_equal(const Location&l, const Graph&b)const{const auto&a = stamps.at(l.object), &other = b.stamps.at(l.object); if (l.resource.kind == ResourceKind::Shape)return revnum(a.shape) == revnum(other.shape); if (l.resource.kind != ResourceKind::Whole)return revnum(point_revision(a, l.resource)) == revnum(point_revision(other, l.resource)); if (revnum(a.shape) != revnum(other.shape) || a.versions.size() != other.versions.size())return false; for (auto&[k, v]:a.versions)if (revnum(v) != revnum(point_revision(other, k)))return false; return true; }
    static std::string fingerprint(Value v) {
        switch (v.tag) {
            case Tag::None:return "none";
            case Tag::Absent:return "absent";
            case Tag::Unbound:return "unbound";
            case Tag::Int:return "int:"+std::to_string(v.i);
            case Tag::Bool:return "bool:"+std::to_string(v.i);
            case Tag::Float: {
                uint64_t bits = std::bit_cast<uint64_t>(v.d == 0?0.0:v.d);
                return "float:"+std::to_string(bits);
            }
            case Tag::BigInt:return "int:"+big_string(v.as<BigInteger>()->value);
            case Tag::String:return "str:"+json_quote(v.as<String>()->text);
            case Tag::Frozen: {
                std::vector<std::string>keys;
                for (auto x:v.as<Sequence>()->values)keys.push_back(fingerprint(x));
                std::sort(keys.begin(), keys.end());
                std::string out = "frozen{";
                for (auto&x:keys)out += std::to_string(x.size())+":"+x;
                return out+'}';
            }
            default:return "obj:"+std::to_string(v.obj->uid);
        }
    }
    static std::string resource_fingerprint(const Resource&r) {
        static const char*names[] = {"whole", "shape", "item", "binding", "field", "key"};
        std::string out = names[int(r.kind)];
        if (r.kind == ResourceKind::Item)return out+":"+std::to_string(r.slot.revision)+":"+std::to_string(r.slot.index);
        if (r.kind >= ResourceKind::Binding)out += ":"+fingerprint(r.key);
        return out;
    }
    std::string Graph::version_fingerprint(const Location&l)const{auto&s = stamps.at(l.object); if (l.resource.kind == ResourceKind::Shape)return std::to_string(revnum(s.shape)); if (l.resource.kind != ResourceKind::Whole)return std::to_string(revnum(point_revision(s, l.resource))); std::vector<std::string>values; for (auto&[r, v]:s.versions)values.push_back(resource_fingerprint(r)+'='+std::to_string(revnum(v))); std::sort(values.begin(), values.end()); std::string result = std::to_string(revnum(s.shape))+"{"; for (auto&x:values)result += std::to_string(x.size())+":"+x; return result+'}'; }
    static std::string frozen_fingerprint(const Frozen&f) {
        if (f.kind == Frozen::Kind::Scalar)return fingerprint(f.scalar);
        std::string out = f.kind == Frozen::Kind::Pairs?"pairs[":f.kind == Frozen::Kind::Slots?"slots[":"seq[";
        auto add = [&](Value v) {
            auto s = fingerprint(v);
            out += std::to_string(s.size())+":"+s;
        };
        for (auto v:f.seq)add(v);
        for (auto[k, v]:f.pairs) {
            add(k);
            add(v);
        }
        for (auto s:f.slots)out += std::to_string(s.revision)+":"+std::to_string(s.index)+",";
        return out+']';
    }
    static size_t state_size(const Frozen&f) {
        return f.kind == Frozen::Kind::Pairs?f.pairs.size():f.seq.size();
    }
    static void graph_limit(const Graph&g) {
        size_t count = 0;
        for (auto&[_, s]:g.states)count += state_size(s);
        if (g.states.size()>10000 || count>100000)throw std::invalid_argument("edit snapshot exceeds the object/item limit");
    }
    Graph capture(VM&vm, const std::vector<Env*>&scopes, const std::vector<Obj*>&extra) {
        Graph out;
        std::vector<Obj*>pending;
        for (auto e:scopes)pending.push_back(e);
        for (auto o:extra)pending.push_back(o);
        std::unordered_set<Obj*>functions;
        size_t items = 0;
        while (!pending.empty()) {
            Obj*o = pending.back();
            pending.pop_back();
            if (o->kind == Tag::Function) {
                if (functions.insert(o).second)for (auto e:static_cast<Function*>(o)->closure)pending.push_back(e);
                continue;
            }
            if (!tracked_type(o) || out.states.contains(o))continue;
            auto&t = track(vm, o);
            Frozen s = frozen_state(vm, o);
            items += state_size(s);
            if (out.states.size()+1>10000 || items>100000)throw std::invalid_argument("edit snapshot exceeds the object/item limit");
            for (auto v:s.seq)if (v.heap())pending.push_back(v.obj);
            for (auto[k, v]:s.pairs) {
                if (k.heap())pending.push_back(k.obj);
                if (v.heap())pending.push_back(v.obj);
            }
            out.states.emplace(o, std::move(s));
            out.stamps.emplace(o, t.stamp);
        }
        return out;
    }
    Value resolved(Value value, const std::unordered_map<Obj*, Obj*>&copies) {
        if (value.heap()) {
            auto p = copies.find(value.obj);
            if (p != copies.end())return Value::object(p->second);
        }
        return value;
    }
    static Obj* shell(VM&vm, Obj*o) {
        switch (o->kind) {
            case Tag::Environment:return vm.make<Env>(vm.module.names.size());
            case Tag::Dict:return vm.make<Mapping>();
            case Tag::Record:return vm.make<Record>(static_cast<Record*>(o)->schema, std::vector<Value>(static_cast<Record*>(o)->fields.size()));
            case Tag::Array:case Tag::Set:case Tag::Frozen:return vm.make<Sequence>(o->kind);
            default:throw std::invalid_argument("invalid graph object");
        }
    }
    static void fill(VM&vm, Obj*target, const Frozen&s, const std::function<Value(Value)>&resolve) {
        if (target->kind == Tag::Environment) {
            auto*e = static_cast<Env*>(target);
            e->clear();
            for (auto[k, v]:s.pairs) {
                auto it = vm.module.name_ids.find(k.as<String>()->text);
                if (it != vm.module.name_ids.end())e->put(it->second, resolve(v));
            }
        }
        else if (target->kind == Tag::Dict) {
            auto*m = static_cast<Mapping*>(target);
            m->entries.clear();
            m->lookup.clear();
            for (auto[k, v]:s.pairs)m->put(resolve(k), resolve(v));
        }
        else if (target->kind == Tag::Record) {
            auto*r = static_cast<Record*>(target);
            for (size_t i = 0; i<s.pairs.size(); ++i)r->fields[i] = resolve(s.pairs[i].second);
        }
        else {
            auto*a = static_cast<Sequence*>(target);
            a->values.clear();
            for (auto v:s.seq)a->values.push_back(resolve(v));
            if (target->kind == Tag::Set || target->kind == Tag::Frozen)normalize_set(a);
        }
    }
    std::unordered_map<Obj*, Obj*> clone_graph(VM&vm, const Graph&graph, std::unordered_map<Obj*, Obj*>copies) {
        std::vector<Obj*>fresh;
        std::unordered_set<Obj*>frozen;
        for (auto&[o, _]:graph.states)if (!copies.contains(o)) {
            copies.emplace(o, shell(vm, o));
            fresh.push_back(o);
            if (o->kind == Tag::Frozen)frozen.insert(o);
        }
        auto resolve = [&](Value v) {
            return resolved(v, copies);
        };
        while (!frozen.empty()) {
            bool progress = false;
            for (auto it = frozen.begin(); it != frozen.end(); ) {
                Obj*o = *it;
                bool ready = true;
                for (auto v:graph.states.at(o).seq)if (v.heap() && frozen.contains(v.obj)) {
                    ready = false;
                    break;
                }
                if (!ready) {
                    ++it;
                    continue;
                }
                fill(vm, copies.at(o), graph.states.at(o), resolve);
                it = frozen.erase(it);
                progress = true;
            }
            if (!progress)throw std::invalid_argument("invalid cycle through immutable sets");
        }
        for (auto o:fresh)if (o->kind != Tag::Frozen)fill(vm, copies.at(o), graph.states.at(o), resolve);
        return copies;
    }
    Env* context_scope(VM&vm, Env*env) {
        auto&ctx = *vm.context;
        if (ctx.locals.contains(env) || ctx.reverse.contains(env))return env;
        auto found = ctx.copies.find(env);
        if (found != ctx.copies.end())return static_cast<Env*>(found->second);
        Graph extra = capture(vm,{}, std::vector<Obj*>{env});
        for (auto&[o, state]:extra.states)if (!ctx.graph.states.contains(o)) {
            ctx.graph.states[o] = state;
            ctx.graph.stamps[o] = extra.stamps.at(o);
        }
        ctx.copies = clone_graph(vm, ctx.graph, std::move(ctx.copies));
        ctx.reverse.clear();
        for (auto[a, b]:ctx.copies)ctx.reverse[b] = a;
        return static_cast<Env*>(ctx.copies.at(env));
    }
    static std::optional<Location> context_key(VM&vm, Obj*obj, Value key, int role) {
        auto&ctx = *vm.context;
        auto found = ctx.reverse.find(obj);
        if (found == ctx.reverse.end())return {};
        Obj*o = found->second;
        Resource r;
        if (role == 1)r = {ResourceKind::Binding, key,{}};
        else if (o->kind == Tag::Record)r = {ResourceKind::Field, key,{}};
        else if (o->kind == Tag::Array) {
            if (key.tag == Tag::Slice || ctx.writes.contains({o, whole()}))r = whole();
            else {
                Big index = as_big(key);
                if (index<0)index += big_i64(int64_t(static_cast<Sequence*>(obj)->values.size()));
                auto&slots = ctx.graph.stamps.at(o).slots;
                if (index<0 || index >= big_i64(int64_t(slots.size())))r = whole();
                else r = {ResourceKind::Item,{}, slots[size_t(big_int64(index))]};
            }
        }
        else if (o->kind == Tag::Dict) {
            key = resolved(key, ctx.reverse);
            for (auto[k, _]:ctx.graph.states.at(o).pairs)if (equal(k, key)) {
                key = k;
                break;
            }
            r = {ResourceKind::Key, key,{}};
        } else r = whole();
        return Location{o, r};
    }
    void VM::tick(uint64_t n) {
        if (context && (context->steps += n)>1000000)fail("edit staging exceeds its instruction limit", context->span);
    }
    void VM::read_location(Obj*obj, Value key, Span, int role) {
        if (!context)return;
        auto it = context->reverse.find(obj);
        if (it == context->reverse.end())return;
        std::optional<Location>location = role == 2?Location{it->second, shape()}:role == 3?Location{it->second, whole()}:context_key(*this, obj, key, role);
        if (!location)return;
        context->reads.insert(*location);
        if ((location->object->kind == Tag::Array || location->object->kind == Tag::Dict) && location->resource.kind != ResourceKind::Whole)context->reads.insert({location->object, shape()});
    }
    void VM::observe(Value value, bool deep) {
        if (!context)return;
        std::vector<Value>pending{value};
        std::unordered_set<Obj*>seen;
        while (!pending.empty()) {
            Value v = pending.back();
            pending.pop_back();
            if (!v.heap() || !seen.insert(v.obj).second)continue;
            auto it = context->reverse.find(v.obj);
            if (it != context->reverse.end() && it->second->kind != Tag::Environment)context->reads.insert({it->second, whole()});
            if (!deep)continue;
            if (v.tag == Tag::Record) {
                for (auto x:v.as<Record>()->fields)pending.push_back(x);
            } else if (v.tag == Tag::Dict) {
                for (auto[k, x]:v.as<Mapping>()->entries) {
                    pending.push_back(k);
                    pending.push_back(x);
                }
            } else if (v.tag == Tag::Array || v.tag == Tag::Set || v.tag == Tag::Frozen)for (auto x:v.as<Sequence>()->values)pending.push_back(x);
        }
    }
    void VM::permit(Obj*o, Value key, Span span, int role) {
        if (!context)return;
        auto l = context_key(*this, o, key, role);
        if (!l)return;
        bool allowed = l->object->kind == Tag::Environment?context->bindings.contains(*l):context->allowed.contains(l->object);
        if (!allowed)fail("edit cannot write an undeclared target or captured binding", span);
    }
    static Rev revision(VM&vm) {
        return std::make_shared<Revision>(Revision{++vm.next_revision});
    }
    void VM::normal_write(Obj*o, Value key, bool structural, int role) {
        if (!o->tracking)return;
        auto&s = o->tracking->stamp;
        Rev rev = revision(*this);
        ++s.epoch;
        if (structural) {
            s.shape = rev;
            s.versions.clear();
            if (o->kind == Tag::Array) {
                s.slots.clear();
                for (size_t i = 0; i<static_cast<Sequence*>(o)->values.size(); ++i)s.slots.push_back({rev->number, i});
            }
        } else {
            Resource r;
            if (role == 1)r = {ResourceKind::Binding, key,{}};
            else if (o->kind == Tag::Array) {
                int64_t index = big_int64(as_big(key));
                if (index<0)index += int64_t(static_cast<Sequence*>(o)->values.size());
                r = {ResourceKind::Item,{}, s.slots.at(size_t(index))};
            } else r = {o->kind == Tag::Record?ResourceKind::Field:ResourceKind::Key, key,{}};
            s.versions[r] = rev;
        }
    }
    void VM::wrote(Obj*o, Value key, bool structural, Span span, int role) {
        if (!context) {
            normal_write(o, key, structural, role);
            if (trace_enabled && role != 1)trace("write", span, type_name(Value::object(o)));
            return;
        }
        auto l = context_key(*this, o, key, role);
        if (!l) {
            if (trace_enabled && role != 1)trace("write", span, type_name(Value::object(o)));
            return;
        }
        auto&ctx = *context;
        if (structural)l->resource = whole();
        if (l->resource.kind == ResourceKind::Whole) {
            std::erase_if(ctx.dependencies, [&](auto&v) {
                return v.first.object == l->object;
            });
            std::erase_if(ctx.writes, [&](auto&v) {
                return v.object == l->object;
            });
        } else if (ctx.writes.contains({l->object, whole()}))l->resource = whole();
        ctx.writes.insert(*l);
        ctx.dependencies[*l] = ctx.reads;
        size_t total = 0;
        for (auto&[_, deps]:ctx.dependencies)total += deps.size();
        if (total>100000)fail("edit exceeds its read-dependency limit", ctx.span);
        ctx.positions[*l] = span;
        if (l->object->kind == Tag::Array || l->object->kind == Tag::Dict)ctx.reads.insert({l->object, shape()});
        if (ctx.writes.size()>10000)fail("edit exceeds its change limit", ctx.span);
        if (trace_enabled && role != 1)trace("write", span, type_name(Value::object(o)));
    }
    std::string location_label(const Location&l) {
        auto&r = l.resource;
        if (r.kind == ResourceKind::Whole)return "contents";
        if (r.kind == ResourceKind::Shape)return "structure";
        if (r.kind == ResourceKind::Item)return "["+std::to_string(r.slot.index)+"]";
        return format(r.key);
    }
    std::vector<Location> sorted_locations(const Locations&set) {
        std::vector<Location>out(set.begin(), set.end());
        std::sort(out.begin(), out.end(), [](const auto&a, const auto&b) {
            uint64_t x = a.object->tracking->uid, y = b.object->tracking->uid;
            return x != y?x<y:resource_fingerprint(a.resource)<resource_fingerprint(b.resource);
        });
        return out;
    }
    bool overlaps(const Location&a, const Location&b) {
        return a.object == b.object && (REqual{}(a.resource, b.resource) || a.resource.kind == ResourceKind::Whole || b.resource.kind == ResourceKind::Whole);
    }
    static Locations union_locations(Locations a, const Locations&b) {
        a.insert(b.begin(), b.end());
        return a;
    }
    static bool subset(const Locations&a, const Locations&b) {
        for (auto&l:a)if (!b.contains(l))return false;
        return true;
    }
    static bool same_locations(const Locations&a, const Locations&b) {
        return a.size() == b.size() && subset(a, b);
    }
    static bool same_roots(const std::vector<Location>&a, const std::vector<Location>&b) {
        Locations x(a.begin(), a.end()), y(b.begin(), b.end());
        return same_locations(x, y);
    }
    static bool same_origins(const Plan&a, const Plan&b) {
        if (a.origins.size() != b.origins.size())return false;
        for (auto&[key, value]:a.origins) {
            auto it = b.origins.find(key);
            if (it == b.origins.end() || !same_locations(value.reads, it->second.reads) || !same_locations(value.writes, it->second.writes))return false;
        }
        return true;
    }
    bool plans_equal(const Plan&a, const Plan&b) {
        if (a.owner != b.owner)return false;
        if (a.error || b.error)return a.error == b.error;
        if (!same_origins(a, b) || !same_locations(a.writes, b.writes) || !same_locations(a.reads, b.reads) || !same_roots(a.roots, b.roots) || a.dependencies.size() != b.dependencies.size())return false;
        for (auto&l:union_locations(a.reads, a.writes))if (!a.before.version_equal(l, b.before) || !frozen_same(a.before.value(l), b.before.value(l)))return false;
        for (auto&l:a.writes) {
            auto da = a.dependencies.find(l), db = b.dependencies.find(l);
            if ((da == a.dependencies.end()) != (db == b.dependencies.end()))return false;
            if (da != a.dependencies.end() && !same_locations(da->second, db->second))return false;
            if (!a.after.version_equal(l, b.after) || !frozen_same(a.after.value(l), b.after.value(l)))return false;
        }
        return true;
    }
    Value preview(VM&vm, const Graph&graph, const std::vector<Location>&roots) {
        auto copies = clone_graph(vm, graph);
        std::vector<Value>values;
        for (auto&r:roots)values.push_back(resolved(r.resource.kind == ResourceKind::Whole?Value::object(r.object):graph.value(r).scalar, copies));
        return values.size() == 1?values[0]:vm.array(std::move(values));
    }
    static Value visible(VM&vm, const Frozen&f, const std::unordered_map<Obj*, Obj*>&copies) {
        if (f.kind == Frozen::Kind::Scalar)return f.scalar.tag == Tag::Absent?Value():resolved(f.scalar, copies);
        if (f.kind == Frozen::Kind::Pairs) {
            auto*m = vm.make<Mapping>();
            for (auto[k, v]:f.pairs)m->put(resolved(k, copies), resolved(v, copies));
            return Value::object(m);
        }
        std::vector<Value>values;
        if (f.kind == Frozen::Kind::Slots)for (auto s:f.slots)values.push_back(vm.array({Value::integer(int64_t(s.revision)), Value::integer(int64_t(s.index))}));
        else for (auto v:f.seq)values.push_back(resolved(v, copies));
        return vm.array(std::move(values));
    }
    static Schema* change_schema(VM&vm) {
        if (!vm.change_type)vm.change_type = vm.make<Schema>("EditChange", std::vector<std::string>{"target", "kind", "key", "before", "after", "before_exists", "after_exists", "line", "column"});
        return vm.change_type;
    }
    Value change_values(VM&vm, const Plan&p) {
        auto before = clone_graph(vm, p.before), after = clone_graph(vm, p.after);
        std::vector<Value>values;
        auto*schema = change_schema(vm);
        auto locations = sorted_locations(p.writes);
        std::sort(locations.begin(), locations.end(), [](auto&a, auto&b) {
            auto x = a.object->tracking->uid, y = b.object->tracking->uid;
            return x != y?x<y:location_label(a)<location_label(b);
        });
        static const char*kinds[] = {"whole", "shape", "item", "binding", "field", "key"};
        for (auto&l:locations) {
            auto old = p.before.value(l), now = p.after.value(l);
            auto found = p.positions.find(l);
            Span span = found == p.positions.end()?Span{}:found->second;
            values.push_back(vm.record(schema,{Value::integer(int64_t(l.object->tracking->uid)), vm.string(kinds[int(l.resource.kind)]), vm.string(location_label(l)), visible(vm, old, before), visible(vm, now, after), Value::integer(old.kind != Frozen::Kind::Scalar || old.scalar.tag != Tag::Absent), Value::integer(now.kind != Frozen::Kind::Scalar || now.scalar.tag != Tag::Absent), Value::integer(span.row), Value::integer(span.start)}));
        }
        return vm.array(std::move(values));
    }
    Value conflict_values(VM&vm, const std::vector<Issue>&issues) {
        if (!vm.conflict_type)vm.conflict_type = vm.make<Schema>("EditConflict", std::vector<std::string>{"kind", "target", "key", "expected", "actual", "message", "line", "column"});
        auto*s = vm.conflict_type;
        std::vector<Value>out;
        for (auto&i:issues)out.push_back(vm.record(s,{vm.string(i.kind), Value::integer(int64_t(i.target)), vm.string(i.key), vm.string(i.expected), vm.string(i.actual), vm.string(i.message), Value::integer(i.span.row), Value::integer(i.span.start)}));
        return vm.array(std::move(out));
    }
    std::string format_edit(Value v) {
        if (v.tag == Tag::Edit) {
            auto*p = v.as<Plan>();
            return p->error?"<failed edit: "+format(Value::object(p->error))+">":"<edit: "+std::to_string(p->writes.size())+" changes>";
        }
        if (v.tag == Tag::Receipt)return "<edit receipt: "+std::to_string(v.as<Receipt>()->plan->writes.size())+" changes>";
        auto*r = v.as<Result>();
        return r->error?"<edit application failed: "+format(Value::object(r->error))+">":r->ok?"<edit applied>":"<edit conflict: "+std::to_string(r->issues.size())+">";
    }

    static Rev projected_revision(VM&vm, const Graph&base, const Location&l, const Frozen&value) {
        std::string key = std::to_string(l.object->uid)+"/"+resource_fingerprint(l.resource)+"/"+base.version_fingerprint(l)+"/"+frozen_fingerprint(value);
        auto it = vm.revision_cache.find(key);
        if (it != vm.revision_cache.end())if (auto r = it->second.lock())return r;
        auto r = revision(vm);
        vm.revision_cache[std::move(key)] = r;
        return r;
    }
    using Values = std::unordered_map<Location, Frozen, LHash, LEqual>;
    using Sources = std::unordered_map<Location, const Graph*, LHash, LEqual>;
    static Graph project(VM&vm, const Graph&base, const Values&values, const Sources&sources = {}) {
        Graph out = base;
        std::unordered_map<Obj*, Locations>groups;
        for (auto&[l, _]:values)groups[l.object].insert(l);
        for (auto&[o, locations]:groups) {
            auto& stamp = out.stamps.at(o);
            auto whole_location = Location{o, whole()};
            auto complete = values.find(whole_location);
            auto& state = out.states.at(o);
            if (complete != values.end()) {
                state = complete->second;
                auto source = sources.find(whole_location);
                if (source != sources.end()) {
                    auto&other = source->second->stamps.at(o);
                    stamp.shape = other.shape;
                    stamp.versions = other.versions;
                    stamp.slots = other.slots;
                } else {
                    stamp.shape = projected_revision(vm, base, whole_location, state);
                    stamp.versions.clear();
                    if (o->kind == Tag::Array) {
                        stamp.slots.clear();
                        for (size_t i = 0; i<state.seq.size(); ++i)stamp.slots.push_back({stamp.shape->number, i});
                    }
                }
            }
            else {
                for (auto&l:sorted_locations(locations)) {
                    const auto&value = values.at(l);
                    if (o->kind == Tag::Array) {
                        auto p = std::find(stamp.slots.begin(), stamp.slots.end(), l.resource.slot);
                        if (p == stamp.slots.end())throw std::invalid_argument("edit refers to an obsolete array element");
                        state.seq[size_t(p-stamp.slots.begin())] = value.scalar;
                    } else {
                        auto p = std::find_if(state.pairs.begin(), state.pairs.end(), [&](auto&item) {
                            return equal(item.first, l.resource.key);
                        });
                        if (value.scalar.tag == Tag::Absent) {
                            if (p != state.pairs.end())state.pairs.erase(p);
                        } else if (p == state.pairs.end())state.pairs.emplace_back(l.resource.key, value.scalar);
                        else p->second = value.scalar;
                    }
                    auto source = sources.find(l);
                    stamp.versions[l.resource] = source == sources.end()?projected_revision(vm, base, l, value):point_revision(source->second->stamps.at(o), l.resource);
                }
            }
            ++stamp.epoch;
        }
        return out;
    }
    static Locations payload_guards(const Graph&graph, const Locations&locations) {
        std::vector<Value>pending;
        for (auto&l:locations) {
            auto value = graph.value(l);
            if (value.kind == Frozen::Kind::Scalar)pending.push_back(value.scalar);
            for (auto v:value.seq)pending.push_back(v);
            for (auto[k, v]:value.pairs) {
                pending.push_back(k);
                pending.push_back(v);
            }
        }
        Locations guards;
        std::unordered_set<Obj*>seen;
        while (!pending.empty()) {
            Value v = pending.back();
            pending.pop_back();
            if (!v.heap() || !seen.insert(v.obj).second)continue;
            auto p = graph.states.find(v.obj);
            if (p == graph.states.end())continue;
            guards.insert({v.obj, whole()});
            for (auto x:p->second.seq)pending.push_back(x);
            for (auto[k, x]:p->second.pairs) {
                pending.push_back(k);
                pending.push_back(x);
            }
        }
        return guards;
    }
    static void prune(Graph&before, Graph&after, const std::vector<Location>&roots, const Locations&required) {
        std::unordered_map<Obj*, std::unordered_set<Value, VHash, VEqual>>names;
        std::unordered_set<Obj*>full, anchors, visited;
        for (auto&l:required) {
            anchors.insert(l.object);
            if (l.object->kind == Tag::Environment) {
                if (l.resource.kind == ResourceKind::Whole)full.insert(l.object);
                else if (l.resource.kind == ResourceKind::Binding)names[l.object].insert(l.resource.key);
            }
        }
        for (auto&r:roots) {
            anchors.insert(r.object);
            if (r.object->kind == Tag::Environment && r.resource.kind == ResourceKind::Binding)names[r.object].insert(r.resource.key);
        }
        std::vector<Obj*>pending(anchors.begin(), anchors.end());
        while (!pending.empty()) {
            Obj*o = pending.back();
            pending.pop_back();
            if (!visited.insert(o).second)continue;
            for (auto*g: {
                &before, &after
            }) {
                auto it = g->states.find(o);
                if (it == g->states.end())continue;
                auto append = [&](Value v) {
                    if (v.heap() && (before.states.contains(v.obj) || after.states.contains(v.obj)))pending.push_back(v.obj);
                };
                for (auto v:it->second.seq)append(v);
                for (auto[k, v]:it->second.pairs) {
                    if (o->kind == Tag::Environment && !full.contains(o) && !names[o].contains(k))continue;
                    append(k);
                    append(v);
                }
            }
        }
        for (auto*g: {
            &before, &after
        }) {
            std::erase_if(g->states, [&](auto&v) {
                return !visited.contains(v.first);
            });
            std::erase_if(g->stamps, [&](auto&v) {
                return !visited.contains(v.first);
            });
            for (auto&[o, s]:g->states)if (o->kind == Tag::Environment && !full.contains(o))std::erase_if(s.pairs, [&](auto&p) {
                return !names[o].contains(p.first);
            });
        }
    }
    void VM::stage_begin(int descriptor, Span span) {
        if (context)fail("nested edit staging is not allowed; use 'edit previous'", span);
        if (edit_profile) {
            edit_profile->in_stage = true;
            edit_profile->stage = EditProfile::Clock::now();
        }
        trace("edit.begin", span);
        auto ctx = std::make_unique<Context>(this);
        auto&f = frames[depth-1];
        ctx->span = span;
        ctx->saved_scopes = f.scopes;
        ctx->frame_depth = depth;
        ctx->stack_size = f.stack.size();
        ctx->place_size = f.places.size();
        ctx->iterator_size = f.iterators.size();
        ctx->end_ip = module.stages[descriptor].end;
        context = std::move(ctx);
        try {
            context->graph = capture(*this, context->saved_scopes);
            context->copies = clone_graph(*this, context->graph);
            for (auto[a, b]:context->copies)context->reverse[b] = a;
            for (auto*&e:f.scopes)e = static_cast<Env*>(context->copies.at(e));
            auto*local = make<Env>(module.names.size());
            context->locals.insert(local);
            f.scopes.push_back(local);
        } catch (const std::invalid_argument&e) {
            fail("cannot stage edit: "+std::string(e.what()), span);
        }
    }
    void VM::stage_root(int encoded, Span span) {
        if (!context)throw std::runtime_error("edit root outside an active region");
        auto&ctx = *context;
        Value value;
        if (encoded) {
            tick();
            int name = encoded-1;
            value = read_name(name, span);
            for (auto it = frames[depth-1].scopes.rbegin(); it != frames[depth-1].scopes.rend(); ++it) {
                if (!(*it)->present[name])continue;
                auto original = ctx.reverse.find(*it);
                if (original != ctx.reverse.end()) {
                    Location l{original->second,{ResourceKind::Binding, module.name_values[name],{}}};
                    ctx.bindings.insert(l);
                    ctx.roots.push_back(l);
                    ctx.root_values.push_back(value);
                    return;
                }
                break;
            }
        } else value = pop();
        ctx.root_values.push_back(value);
        auto original = value.heap()?ctx.reverse.find(value.obj):ctx.reverse.end();
        if (original != ctx.reverse.end() && original->second->kind != Tag::Environment)ctx.roots.push_back({original->second, whole()});
        else if (value.tag != Tag::Edit)fail("edit target must refer to an existing object or user binding", ctx.span);
    }
    static void allow_targets(VM&vm) {
        auto&ctx = *vm.context;
        std::vector<Value>pending;
        for (auto&r:ctx.roots)pending.push_back(r.resource.kind == ResourceKind::Whole?Value::object(r.object):ctx.graph.value(r).scalar);
        std::unordered_set<Obj*>seen;
        while (!pending.empty()) {
            Value v = pending.back();
            pending.pop_back();
            if (!v.heap() || !seen.insert(v.obj).second)continue;
            if (v.tag == Tag::Function) {
                for (auto*e:v.as<Function>()->closure) {
                    if (e == ctx.saved_scopes.front())continue;
                    auto p = ctx.graph.states.find(e);
                    if (p != ctx.graph.states.end())for (auto[k, x]:p->second.pairs) {
                        ctx.bindings.insert({e,{ResourceKind::Binding, k,{}}});
                        pending.push_back(x);
                    }
                }
                continue;
            }
            auto it = ctx.graph.states.find(v.obj);
            if (it == ctx.graph.states.end() || v.tag == Tag::Environment)continue;
            if (v.tag != Tag::Frozen)ctx.allowed.insert(v.obj);
            for (auto x:it->second.seq)pending.push_back(x);
            for (auto[k, x]:it->second.pairs) {
                pending.push_back(k);
                pending.push_back(x);
            }
        }
    }
    void VM::stage_grant(Span span) {
        if (!context)throw std::runtime_error("edit grant outside an active region");
        auto&ctx = *context;
        Plan*previous = ctx.root_values.size() == 1 && ctx.root_values[0].tag == Tag::Edit?ctx.root_values[0].as<Plan>():nullptr;
        for (auto v:ctx.root_values)if (v.tag == Tag::Edit && !previous)fail("a predecessor edit must be the only edit target", ctx.span);
        if (previous) {
            if (previous->owner != this)fail("expected an edit from this runtime", span);
            if (previous->error) {
                auto saved = std::move(context);
                auto&f = frames[depth-1];
                f.scopes = std::move(saved->saved_scopes);
                f.ip = size_t(saved->end_ip);
                f.stack.resize(saved->stack_size);
                f.stack.push_back(Value::object(previous));
                trace("edit.failed", span, "0 writes");
                return;
            }
            Locations selector_reads;
            for (auto&l:ctx.reads) {
                auto value = ctx.graph.value(l);
                if (value.kind != Frozen::Kind::Scalar || value.scalar.tag != Tag::Edit)selector_reads.insert(l);
            }
            for (auto&[o, s]:previous->after.states)if (o->kind != Tag::Environment || !ctx.graph.states.contains(o)) {
                ctx.graph.states[o] = s;
                ctx.graph.stamps[o] = previous->after.stamps.at(o);
            }
            for (auto&l:previous->writes)if (l.object->kind == Tag::Environment) {
                auto&fields = ctx.graph.states.at(l.object).pairs;
                auto p = std::find_if(fields.begin(), fields.end(), [&](auto&v) {
                    return equal(v.first, l.resource.key);
                });
                Value v = previous->after.value(l).scalar;
                if (p == fields.end())fields.emplace_back(l.resource.key, v);
                else p->second = v;
                ctx.graph.stamps.at(l.object).versions[l.resource] = point_revision(previous->after.stamps.at(l.object), l.resource);
            }
            ctx.steps = 0;
            ctx.locals.clear();
            ctx.functions.clear();
            ctx.roots = previous->roots;
            ctx.bindings = previous->bindings;
            ctx.copies = clone_graph(*this, ctx.graph);
            ctx.reverse.clear();
            for (auto[a, b]:ctx.copies)ctx.reverse[b] = a;
            ctx.reads = union_locations(std::move(selector_reads), previous->writes);
            auto&f = frames[depth-1];
            f.scopes.clear();
            for (auto e:ctx.saved_scopes)f.scopes.push_back(static_cast<Env*>(ctx.copies.at(e)));
            auto*e = make<Env>(module.names.size());
            ctx.locals.insert(e);
            f.scopes.push_back(e);
        }
        allow_targets(*this);
        ctx.reads.insert(ctx.bindings.begin(), ctx.bindings.end());
    }
    void VM::stage_finish(Span span) {
        struct FinishProfile {
            ~FinishProfile() { if (edit_profile) edit_profile->finish_stage(); }
        } finish_profile;
        if (!context)throw std::runtime_error("edit completion outside an active region");
        auto&ctx = *context;
        std::unordered_map<Obj*, Obj*>memo = ctx.reverse;
        for (auto&[o, _]:ctx.graph.states)memo[o] = o;
        std::vector<std::pair<Obj*, Obj*>>pending;
        std::vector<Obj*>created;
        auto reserve = [&](Value v)->Value {
            if (!v.heap())return v;
            auto found = memo.find(v.obj);
            if (found != memo.end())return Value::object(found->second);
            Obj*result = nullptr;
            if (v.tag == Tag::Function && ctx.functions.contains(v.obj)) {
                auto*f = v.as<Function>();
                result = make<Function>(f->unit, f->name, f->line, std::vector<Env*>{});
            } else if (tracked_type(v.obj))result = shell(*this, v.obj);
            if (!result)return v;
            memo[v.obj] = result;
            pending.emplace_back(v.obj, result);
            created.push_back(result);
            return Value::object(result);
        };
        for (auto&[_, copy]:ctx.copies) {
            auto state = frozen_state(*this, copy);
            for (auto v:state.seq)reserve(v);
            for (auto[k, v]:state.pairs) {
                reserve(k);
                reserve(v);
            }
        }
        for (size_t i = 0; i<pending.size(); ++i) {
            if (pending.size()>10000)fail("cannot stage edit: edit creates too many objects", span);
            auto source = pending[i].first;
            if (source->kind == Tag::Function) {
                for (auto e:static_cast<Function*>(source)->closure)reserve(Value::object(e));
            } else {
                auto state = frozen_state(*this, source);
                for (auto v:state.seq)reserve(v);
                for (auto[k, v]:state.pairs) {
                    reserve(k);
                    reserve(v);
                }
            }
        }
        auto actual = [&](Value v) {
            return resolved(v, memo);
        };
        std::unordered_set<Obj*>unfilled;
        for (auto[source, _]:pending)if (source->kind == Tag::Frozen)unfilled.insert(source);
        while (!unfilled.empty()) {
            bool progress = false;
            for (auto it = unfilled.begin(); it != unfilled.end(); ) {
                auto*source = *it;
                bool ready = true;
                for (auto v:static_cast<Sequence*>(source)->values)if (v.tag == Tag::Frozen && unfilled.contains(v.obj)) {
                    ready = false;
                    break;
                }
                if (!ready) {
                    ++it;
                    continue;
                }
                fill(*this, memo.at(source), frozen_state(*this, source), actual);
                it = unfilled.erase(it);
                progress = true;
            }
            if (!progress)fail("invalid cycle through immutable sets", span);
        }
        for (auto[source, target]:pending) {
            if (source->kind == Tag::Frozen)continue;
            if (source->kind == Tag::Function) {
                for (auto e:static_cast<Function*>(source)->closure) {
                    auto value = actual(Value::object(e));
                    static_cast<Function*>(target)->closure.push_back(value.as<Env>());
                    value.obj->escaped = true;
                }
            } else fill(*this, target, frozen_state(*this, source), actual);
        }
        Graph candidate = ctx.graph;
        for (auto[o, copy]:ctx.copies) {
            Frozen s = frozen_state(*this, copy);
            for (auto&v:s.seq)v = actual(v);
            for (auto&[k, v]:s.pairs) {
                k = actual(k);
                v = actual(v);
            }
            candidate.states[o] = std::move(s);
        }
        Graph before = ctx.graph, extra = capture(*this,{}, created);
        std::unordered_set<Obj*>new_objects;
        for (auto&[o, s]:extra.states)if (!candidate.states.contains(o)) {
            new_objects.insert(o);
            before.states[o] = candidate.states[o] = s;
            before.stamps[o] = candidate.stamps[o] = extra.stamps.at(o);
        }
        graph_limit(candidate);
        auto canonical = [&](Location l) {
            if (l.resource.kind == ResourceKind::Key)l.resource.key = actual(l.resource.key);
            return l;
        };
        Locations reads, writes;
        for (auto&l:ctx.reads)reads.insert(canonical(l));
        for (auto&l:ctx.writes)writes.insert(canonical(l));
        auto guards = payload_guards(candidate, writes);
        reads.insert(guards.begin(), guards.end());
        for (auto o:new_objects)reads.insert({o, whole()});
        Dependencies deps;
        for (auto&[l, ds]:ctx.dependencies) {
            auto&out = deps[canonical(l)];
            for (auto&d:ds)out.insert(canonical(d));
        }
        Positions positions;
        for (auto&[l, s]:ctx.positions)positions[canonical(l)] = s;
        Values values;
        for (auto&l:writes)values[l] = candidate.value(l);
        Graph after = project(*this, before, values);
        prune(before, after, ctx.roots, union_locations(reads, writes));
        auto*plan = make<Plan>(this);
        plan->before = std::move(before);
        plan->after = std::move(after);
        plan->reads = std::move(reads);
        plan->writes = std::move(writes);
        plan->dependencies = std::move(deps);
        plan->roots = std::move(ctx.roots);
        plan->allowed = std::move(ctx.allowed);
        plan->bindings = std::move(ctx.bindings);
        plan->positions = std::move(positions);
        plan->origins.emplace(++next_uid, Origin{plan->reads, plan->writes});
        auto saved = std::move(context);
        auto&f = frames[depth-1];
        f.scopes = std::move(saved->saved_scopes);
        f.stack.resize(saved->stack_size);
        f.stack.push_back(Value::object(plan));
        trace("edit.ready", span, std::to_string(plan->writes.size())+" writes");
    }
    bool VM::capture_failure(const Failure&failure) {
        if (edit_profile) edit_profile->finish_stage();
        if (!context)return false;
        auto saved = std::move(context);
        while (depth>saved->frame_depth) {
            auto&f = frames[depth-1];
            if (f.callable)--call_depth;
            f.stack.clear();
            f.scopes.clear();
            f.places.clear();
            f.iterators.clear();
            f.builtin.reset();
            f.pending_parameters.clear();
            if (f.local) {
                if (f.local->escaped || f.local->tracking)f.local = nullptr;
                else f.local->clear();
            }
            --depth;
        }
        auto*error = make<Error>("runtime", failure.message, failure.span);
        error->source = source_line(failure.span.row);
        error->diagnostic = render(failure);
        auto*plan = make<Plan>(this);
        plan->error = error;
        auto&f = frames[depth-1];
        f.scopes = std::move(saved->saved_scopes);
        f.stack.resize(saved->stack_size);
        f.places.resize(saved->place_size);
        f.iterators.resize(saved->iterator_size);
        f.ip = size_t(saved->end_ip);
        f.stack.push_back(Value::object(plan));
        trace("edit.failed", saved->span, failure.message);
        return true;
    }

    static Plan* require_edit(VM&vm, Value value, Span span) {
        if (value.tag == Tag::Receipt)value = Value::object(value.as<Receipt>()->plan);
        if (value.tag != Tag::Edit || value.as<Plan>()->owner != &vm)vm.fail("expected an edit from this runtime", span);
        return value.as<Plan>();
    }
    static std::vector<Issue> failure_issues(const Plan&p) {
        if (!p.error)return {};
        auto*e = p.error;
        return {{"staging_error", 0, "stage", "valid edit", e->message, e->message, e->span}};
    }
    static std::string display_frozen(VM&vm, const Frozen&f) {
        if (f.kind == Frozen::Kind::Scalar && f.scalar.tag == Tag::Absent)return "<absent>";
        try {
            if (f.kind == Frozen::Kind::Pairs || f.kind == Frozen::Kind::Slots) {
                size_t count = f.kind == Frozen::Kind::Pairs?f.pairs.size():f.slots.size();
                std::string out = "[";
                for (size_t i = 0; i<count; ++i) {
                    if (i)out += ", ";
                    out += "<tuple>";
                    if (out.size()>500)break;
                }
                return (out+"]").substr(0, 500);
            }
            return format(visible(vm, f,{})).substr(0, 500);
        } catch (const std::exception&) {
            return "<value>";
        }
    }
    static Issue issue(VM&vm, const std::string&kind, const Location&l, const Frozen&expected, const Frozen&actual, const std::string&message, const Positions&positions) {
        auto p = positions.find(l);
        Span span = p == positions.end()?Span{}:p->second;
        return {kind, l.object->tracking->uid, location_label(l), display_frozen(vm, expected), display_frozen(vm, actual), message, span};
    }
    static std::vector<Issue> stale(VM&vm, const Plan&p) {
        if (p.error)return failure_issues(p);
        Locations required = union_locations(p.reads, p.writes);
        Graph live;
        for (auto&l:required)if (!live.states.contains(l.object)) {
            live.states[l.object] = frozen_state(vm, l.object);
            live.stamps[l.object] = track(vm, l.object).stamp;
        }
        std::vector<Issue>issues;
        for (auto&l:sorted_locations(required))if (!live.version_equal(l, p.before) || !frozen_same(live.value(l), p.before.value(l))) {
            issues.push_back(issue(vm, "stale", l, p.before.value(l), live.value(l), "target or read dependency changed since staging", p.positions));
            if (issues.size() == 64)break;
        }
        return issues;
    }
    static bool plan_subset(const Plan&a, const Plan&b) {
        if (a.error || b.error)return plans_equal(a, b);
        if (!subset(a.writes, b.writes) || !subset(Locations(a.roots.begin(), a.roots.end()), Locations(b.roots.begin(), b.roots.end())))return false;
        auto required = union_locations(a.reads, a.writes);
        if (!subset(required, union_locations(b.reads, b.writes)))return false;
        for (auto&[origin, footprint]:a.origins) {
            auto it = b.origins.find(origin);
            if (it == b.origins.end() || !subset(footprint.reads, it->second.reads) || !subset(footprint.writes, it->second.writes))return false;
        }
        for (auto&l:required)if (!a.before.version_equal(l, b.before) || !frozen_same(a.before.value(l), b.before.value(l)))return false;
        for (auto&l:a.writes) {
            if (!a.after.version_equal(l, b.after) || !frozen_same(a.after.value(l), b.after.value(l)))return false;
            auto ad = a.dependencies.find(l), bd = b.dependencies.find(l);
            if (ad != a.dependencies.end() && (bd == b.dependencies.end()?!ad->second.empty():!subset(ad->second, bd->second)))return false;
        }
        return true;
    }
    static std::vector<Issue> plan_conflicts(VM&vm, const Plan&left, const Plan&right, bool sequential) {
        if (left.error)return failure_issues(left);
        if (right.error)return failure_issues(right);
        std::vector<Issue>issues;
        std::set<std::pair<std::string, std::string>>seen;
        auto lk = union_locations(left.reads, left.writes), rk = union_locations(right.reads, right.writes);
        std::unordered_set<Obj*>left_objects, right_objects, written;
        for (auto&l:lk)left_objects.insert(l.object);
        for (auto&l:rk)right_objects.insert(l.object);
        for (auto&l:left.writes)written.insert(l.object);
        const Graph&expected = sequential?left.after:left.before;
        auto add = [&](std::string kind, const Location&l, const Frozen&a, const Frozen&b, std::string message) {
            std::string key = std::to_string(l.object->uid)+resource_fingerprint(l.resource);
            if (issues.size()<64 && seen.emplace(kind, key).second)issues.push_back(issue(vm, kind, l, a, b, message, right.positions));
        };
        for (auto o:left_objects)if (o->kind != Tag::Environment && right_objects.contains(o)) {
            Location l{o, whole()};
            if (!expected.version_equal(l, right.before))add("base_mismatch", l, expected.value(l), right.before.value(l), "edits were captured from incompatible object revisions");
        }
        for (auto&l:rk)if (expected.states.contains(l.object) && ((sequential && written.contains(l.object)) || lk.contains(l)))if (!expected.version_equal(l, right.before) || !frozen_same(expected.value(l), right.before.value(l)))add("base_mismatch", l, expected.value(l), right.before.value(l), sequential?"successor must be staged from the predecessor result":"edits captured different starting facts");
        if (sequential)return issues;
        std::unordered_set<uint64_t>shared_origins;
        for (auto&[id, origin]:left.origins) {
            auto it = right.origins.find(id);
            if (it != right.origins.end() && same_locations(origin.reads, it->second.reads) && same_locations(origin.writes, it->second.writes))shared_origins.insert(id);
        }
        Locations identical;
        for (auto&l:left.writes)if (right.writes.contains(l) && left.after.version_equal(l, right.after) && frozen_same(left.after.value(l), right.after.value(l)))identical.insert(l);
        for (auto&a:left.writes)for (auto&b:right.writes)if (overlaps(a, b) && !(LEqual{}(a, b) && identical.contains(a))) {
            add("write_write", a, left.after.value(a), right.after.value(b), "edits propose competing writes");
            if (issues.size() == 64)return issues;
        }
        for (auto pair: {
            std::pair{&left, &right}, std::pair{&right, &left}
        }) {
            const auto&first = *pair.first;
            const auto&second = *pair.second;
            for (auto&w:first.writes)for (auto&r:second.reads)if (overlaps(w, r)) {
                std::unordered_set<uint64_t>participants;
                for (auto&[id, origin]:first.origins)if (origin.writes.contains(w))participants.insert(id);
                for (auto&[id, origin]:second.origins)if (origin.reads.contains(r))participants.insert(id);
                bool all_shared = std::all_of(participants.begin(), participants.end(), [&](auto id) {
                    return shared_origins.contains(id);
                });
                if (participants.size() == 1 || all_shared)continue;
                add("read_write", w, first.after.value(w), second.before.value(r), "one edit changes a fact used by the other");
                if (issues.size() == 64)return issues;
            }
        }
        return issues;
    }
    static Locations external_reads(const Location&l, const Locations&produced, const Graph&graph) {
        bool matched = false;
        for (auto&p:produced)if (overlaps(l, p)) {
            matched = true;
            break;
        }
        if (!matched)return Locations{l};
        if (l.resource.kind != ResourceKind::Whole || produced.contains({l.object, whole()}))return {};
        Locations remaining{{l.object, shape()}};
        auto&state = graph.states.at(l.object);
        if (l.object->kind == Tag::Array) {
            for (auto slot:graph.stamps.at(l.object).slots) {
                Location item{l.object,{ResourceKind::Item,{}, slot}};
                bool supplied = false;
                for (auto&p:produced)if (overlaps(item, p)) {
                    supplied = true;
                    break;
                }
                if (!supplied)remaining.insert(item);
            }
        } else for (auto[k, _]:state.pairs) {
            Location item{l.object,{l.object->kind == Tag::Environment?ResourceKind::Binding:l.object->kind == Tag::Record?ResourceKind::Field:ResourceKind::Key, k,{}}};
            bool supplied = false;
            for (auto&p:produced)if (overlaps(item, p)) {
                supplied = true;
                break;
            }
            if (!supplied)remaining.insert(item);
        }
        return remaining;
    }
    static Graph base_union(const Plan&left, const Plan&right, bool sequential) {
        Graph out = left.before;
        auto required = union_locations(left.reads, left.writes);
        for (auto&[o, s]:right.before.states) {
            if (!out.states.contains(o)) {
                out.states[o] = s;
                out.stamps[o] = right.before.stamps.at(o);
            } else if (o->kind == Tag::Environment) {
                auto&state = out.states[o];
                auto&versions = out.stamps[o].versions;
                for (auto[k, v]:s.pairs) {
                    Location l{o,{ResourceKind::Binding, k,{}}};
                    auto p = std::find_if(state.pairs.begin(), state.pairs.end(), [&](auto&q) {
                        return equal(q.first, k);
                    });
                    if (p == state.pairs.end() || !required.contains(l)) {
                        if (!sequential || !left.writes.contains(l)) {
                            if (p == state.pairs.end())state.pairs.emplace_back(k, v);
                            else p->second = v;
                            auto it = right.before.stamps.at(o).versions.find(l.resource);
                            if (it != right.before.stamps.at(o).versions.end())versions[l.resource] = it->second;
                        }
                    }
                }
            }
        }
        for (auto*g: {
            &left.after, &right.after
        })for (auto&[o, s]:g->states)if (!out.states.contains(o)) {
            out.states[o] = s;
            out.stamps[o] = g->stamps.at(o);
        }
        graph_limit(out);
        return out;
    }
    static Plan* combined(VM&vm, Plan*left, Plan*right, Span span, bool sequential) {
        if (left->error)return left;
        if (right->error)return right;
        if (!sequential && plans_equal(*left, *right))return left;
        auto issues = plan_conflicts(vm, *left, *right, sequential);
        if (!issues.empty())vm.fail("edit conflict ("+issues[0].kind+"): "+issues[0].message+"; use conflicts{...} for details", span);
        Graph before = base_union(*left, *right, sequential);
        Values values;
        Sources sources;
        Dependencies dependencies = left->dependencies;
        for (auto&l:left->writes) {
            values[l] = left->after.value(l);
            sources[l] = &left->after;
        }
        for (auto&l:sorted_locations(right->writes)) {
            Location all{l.object, whole()};
            if (sequential && (values.contains(all) || l.resource.kind == ResourceKind::Whole)) {
                Locations deps;
                std::vector<Location>remove;
                for (auto&[k, _]:values)if (k.object == l.object) {
                    remove.push_back(k);
                    auto p = dependencies.find(k);
                    if (p != dependencies.end())deps.insert(p->second.begin(), p->second.end());
                }
                for (auto&k:remove) {
                    values.erase(k);
                    sources.erase(k);
                    dependencies.erase(k);
                }
                values[all] = right->after.states.at(l.object);
                sources[all] = &right->after;
                auto p = right->dependencies.find(l);
                if (p != right->dependencies.end())deps.insert(p->second.begin(), p->second.end());
                dependencies[all] = std::move(deps);
            } else {
                values[l] = right->after.value(l);
                sources[l] = &right->after;
                auto p = right->dependencies.find(l);
                if (p != right->dependencies.end())dependencies[l].insert(p->second.begin(), p->second.end());
            }
        }
        if (values.size()>10000)throw std::invalid_argument("combined edit exceeds its change limit");
        Locations reads = left->reads;
        std::unordered_map<Location, Locations, LHash, LEqual>external;
        for (auto&l:right->reads) {
            external[l] = sequential?external_reads(l, left->writes, left->after):Locations{l};
            reads.insert(external[l].begin(), external[l].end());
        }
        if (reads.size()>100000)throw std::invalid_argument("combined edit exceeds the read-dependency limit");
        auto origins = left->origins;
        for (auto&[id, origin]:right->origins) {
            auto&out = origins[id];
            for (auto&l:origin.reads) {
                auto it = external.find(l);
                if (it != external.end())out.reads.insert(it->second.begin(), it->second.end());
            }
            out.writes.insert(origin.writes.begin(), origin.writes.end());
        }
        size_t origin_items = 0;
        for (auto&[_, origin]:origins) {
            Locations writes;
            for (auto&l:origin.writes)if (values.contains(l))writes.insert(l);
            else if (values.contains({l.object, whole()}))writes.insert({l.object, whole()});
            origin.writes = std::move(writes);
            origin_items += 1+origin.reads.size()+origin.writes.size();
        }
        if (origin_items>100000)throw std::invalid_argument("combined edit exceeds the provenance limit");
        size_t dependency_items = 0;
        for (auto&[_, deps]:dependencies)dependency_items += deps.size();
        for (auto&[l, deps]:dependencies) {
            std::vector<Location>pending(deps.begin(), deps.end());
            while (!pending.empty()) {
                auto last = pending.back();
                pending.pop_back();
                for (auto&[other, extra]:dependencies)if (!LEqual{}(other, l) && overlaps(last, other))for (auto&d:extra)if (deps.insert(d).second) {
                    pending.push_back(d);
                    if (++dependency_items>100000)throw std::invalid_argument("combined edit exceeds the read-dependency limit");
                }
            }
        }
        if (dependency_items>100000)throw std::invalid_argument("combined edit exceeds the read-dependency limit");
        auto*p = vm.make<Plan>(&vm);
        p->before = std::move(before);
        p->after = project(vm, p->before, values, sources);
        p->reads = std::move(reads);
        for (auto&[l, _]:values)p->writes.insert(l);
        p->dependencies = std::move(dependencies);
        p->origins = std::move(origins);
        p->roots = left->roots;
        for (auto&r:right->roots)if (std::none_of(p->roots.begin(), p->roots.end(), [&](auto&l) {
            return LEqual{}(l, r);
        }))p->roots.push_back(r);
        std::sort(p->roots.begin(), p->roots.end(), [](auto&a, auto&b) {
            auto x = a.object->tracking->uid, y = b.object->tracking->uid;
            return x != y?x<y:resource_fingerprint(a.resource)<resource_fingerprint(b.resource);
        });
        p->allowed = left->allowed;
        p->allowed.insert(right->allowed.begin(), right->allowed.end());
        p->bindings = union_locations(left->bindings, right->bindings);
        p->positions = left->positions;
        for (auto&[l, s]:right->positions)p->positions[l] = s;
        return p;
    }
    static Plan* subtract(VM&vm, Plan*left, Plan*right, Span span) {
        if (left->error)return left;
        if (right->error)return right;
        if (!plan_subset(*right, *left))vm.fail("edit subtraction requires an included edit", span);
        Locations remaining;
        for (auto&l:left->writes)if (!right->writes.contains(l))remaining.insert(l);
        for (auto&l:remaining) {
            auto it = left->dependencies.find(l);
            if (it != left->dependencies.end())for (auto&d:it->second)for (auto&r:right->writes)if (overlaps(d, r))vm.fail("edit subtraction would remove a required dependency", span);
        }
        auto*p = vm.make<Plan>(&vm);
        p->before = left->before;
        Values values;
        Sources sources;
        for (auto&l:remaining) {
            values[l] = left->after.value(l);
            sources[l] = &left->after;
            auto it = left->dependencies.find(l);
            if (it != left->dependencies.end())p->dependencies[l] = it->second;
        }
        p->after = project(vm, p->before, values, sources);
        p->reads = left->reads;
        p->writes = std::move(remaining);
        p->roots = left->roots;
        p->allowed = left->allowed;
        p->bindings = left->bindings;
        p->positions = left->positions;
        for (auto&[id, origin]:left->origins) {
            Origin out{origin.reads,{}};
            for (auto&l:origin.writes)if (p->writes.contains(l))out.writes.insert(l);
            p->origins.emplace(id, std::move(out));
        }
        return p;
    }
    static Plan* inverse(VM&vm, Plan*change) {
        if (change->error)return change;
        auto*p = vm.make<Plan>(&vm);
        Values values;
        for (auto&l:change->writes)values[l] = change->before.value(l);
        p->before = change->after;
        p->after = project(vm, change->after, values);
        p->reads = change->writes;
        p->writes = change->writes;
        for (auto&l:change->reads)if (l.resource.kind == ResourceKind::Whole || l.resource.kind == ResourceKind::Shape)p->reads.insert(l);
        size_t items = 0;
        for (auto&l:change->writes) {
            Locations guards{l};
            auto old = payload_guards(change->before, Locations{l}), now = payload_guards(change->after, Locations{l});
            guards.insert(old.begin(), old.end());
            guards.insert(now.begin(), now.end());
            if (l.object->kind == Tag::Array || l.object->kind == Tag::Dict)guards.insert({l.object, shape()});
            items += guards.size();
            if (items>100000)throw std::invalid_argument("inverse edit exceeds the read-dependency limit");
            p->reads.insert(guards.begin(), guards.end());
            p->dependencies[l] = std::move(guards);
        }
        p->roots = change->roots;
        p->allowed = change->allowed;
        p->bindings = change->bindings;
        p->positions = change->positions;
        p->origins.emplace(++vm.next_uid, Origin{p->reads, p->writes});
        return p;
    }

    struct Prepared {
        Obj* object = nullptr;
        std::vector<Value> seq, slots;
        std::vector<uint8_t> present;
        std::vector<int> order;
        std::vector<std::pair<Value, Value>> entries;
        std::unordered_map<Value, size_t, VHash, VEqual> lookup;
        Stamp stamp;
        uint64_t mutation = 0;
        bool object_done = false, stamp_done = false;
        void swap_object()noexcept{switch (object->kind) {
            case Tag::Environment: {
                auto*e = static_cast<Env*>(object);
                e->slots.swap(slots);
                e->present.swap(present);
                e->order.swap(order);
                break;
            }
            case Tag::Record:static_cast<Record*>(object)->fields.swap(seq);
            break;
            case Tag::Dict: {
                auto*m = static_cast<Mapping*>(object);
                m->entries.swap(entries);
                m->lookup.swap(lookup);
                std::swap(m->mutation, mutation);
                break;
            }
            case Tag::Array:case Tag::Set:case Tag::Frozen: {
                auto*s = static_cast<Sequence*>(object);
                s->values.swap(seq);
                s->invalidate();
                std::swap(s->mutation, mutation);
                break;
            }
            default:break;
        }
        }
        void swap_stamp()noexcept{auto&s = object->tracking->stamp; std::swap(s.epoch, stamp.epoch); s.shape.swap(stamp.shape); s.versions.swap(stamp.versions); s.slots.swap(stamp.slots); }
    };
    static Result* apply(VM&vm, Plan*change, Span span) {
        if (vm.context)vm.fail("apply and undo are not allowed while staging an edit", span);
        if (change->error) {
            auto*r = vm.make<Result>(false);
            r->error = change->error;
            vm.trace("apply.failed", span, change->error->message);
            return r;
        }
        auto issues = stale(vm, *change);
        if (!issues.empty()) {
            auto*r = vm.make<Result>(false);
            r->issues = std::move(issues);
            vm.trace("apply.conflict", span, std::to_string(r->issues.size())+" conflicts");
            return r;
        }
        std::unordered_set<Obj*>changed;
        for (auto&l:change->writes)changed.insert(l.object);
        std::vector<Obj*>extra;
        for (auto&[o, _]:change->before.states)if (o->kind != Tag::Environment)extra.push_back(o);
        Graph live = capture(vm,{}, extra), before = change->before;
        for (auto&[o, s]:live.states) {
            before.states[o] = std::move(s);
            before.stamps[o] = std::move(live.stamps.at(o));
        }
        for (auto o:changed) {
            before.states[o] = frozen_state(vm, o);
            before.stamps[o] = track(vm, o).stamp;
        }
        Values values;
        Sources sources;
        for (auto&l:change->writes) {
            values[l] = change->after.value(l);
            sources[l] = &change->after;
        }
        Graph after = project(vm, before, values, sources);
        auto*transition = vm.make<Plan>(&vm);
        transition->before = std::move(before);
        transition->after = std::move(after);
        transition->reads = change->reads;
        transition->writes = change->writes;
        transition->dependencies = change->dependencies;
        transition->roots = change->roots;
        transition->allowed = change->allowed;
        transition->bindings = change->bindings;
        transition->positions = change->positions;
        transition->origins = change->origins;
        auto*receipt = vm.make<Receipt>(transition);
        auto*result = vm.make<Result>(true);
        result->receipt = receipt;
        std::vector<Obj*>objects(changed.begin(), changed.end());
        std::sort(objects.begin(), objects.end(), [](auto a, auto b) {
            return a->tracking->uid<b->tracking->uid;
        });
        std::vector<Prepared>prepared;
        prepared.reserve(objects.size());
        for (auto o:objects) {
            Prepared p;
            p.object = o;
            p.stamp = transition->after.stamps.at(o);
            const auto& s = transition->after.states.at(o);
            if (o->kind == Tag::Environment) {
                p.slots.assign(vm.module.names.size(), Value::special(Tag::Unbound));
                p.present.assign(vm.module.names.size(), 0);
                for (auto[k, v]:s.pairs) {
                    int n = vm.module.name_ids.at(k.as<String>()->text);
                    p.slots[n] = v;
                    p.present[n] = 1;
                    p.order.push_back(n);
                }
            } else if (o->kind == Tag::Dict) {
                p.entries = s.pairs;
                p.lookup.reserve(p.entries.size());
                for (size_t i = 0; i<p.entries.size(); ++i)p.lookup.emplace(p.entries[i].first, i);
                p.mutation = static_cast<Mapping*>(o)->mutation+(s.pairs.size() != static_cast<Mapping*>(o)->entries.size() || std::any_of(s.pairs.begin(), s.pairs.end(), [&, i = size_t(0)](const auto&entry)mutable{return !equal(entry.first, static_cast<Mapping*>(o)->entries[i++].first); }));
            } else if (o->kind == Tag::Record) {
                for (auto[k, v]:s.pairs)p.seq.push_back(v);
            } else {
                p.seq = s.seq;
                p.mutation = static_cast<Sequence*>(o)->mutation+1;
            }
            prepared.push_back(std::move(p));
        }
#ifdef BANG_VM_TEST_CONTROLS
        int point = 0;
#endif
        auto interrupt = [&]() {
            vm.poll_interrupt();
#ifdef BANG_VM_TEST_CONTROLS
            if (vm.fault_after >= 0 && point++ == vm.fault_after)throw Interrupted{};
#endif
        };
        try {
            for (auto&p:prepared) {
                interrupt();
                p.swap_object();
                p.object_done = true;
            }
            for (auto&p:prepared) {
                interrupt();
                p.swap_stamp();
                p.stamp_done = true;
            }
            interrupt();
        }
        catch (...) {
            for (auto it = prepared.rbegin(); it != prepared.rend(); ++it) {
                if (it->stamp_done)it->swap_stamp();
                if (it->object_done)it->swap_object();
            }
            throw;
        }
        vm.trace("apply.ok", span, std::to_string(change->writes.size())+" writes");
        return result;
    }
    Value VM::edit_field(Value base, int name, Span span) {
        auto&field = module.names[name];
        if (base.tag == Tag::Error) {
            auto*e = base.as<Error>();
            if (field == "kind")return string(e->category);
            if (field == "message")return string(e->message);
            if (field == "line")return Value::integer(e->span.row);
            if (field == "column")return Value::integer(e->span.start);
            if (field == "end_column")return Value::integer(e->span.end);
            if (field == "source")return string(e->source);
            if (field == "diagnostic")return string(e->diagnostic);
            fail("edit error fields are kind, message, line, column, end_column, source, diagnostic", span);
        }
        if (base.tag == Tag::Edit) {
            auto*p = base.as<Plan>();
            if (field == "ok")return Value::integer(!p->error);
            if (field == "error")return p->error?Value::object(p->error):Value();
            if (field == "before" || field == "after")return p->error?Value::object(p->error):preview(*this, field == "before"?p->before:p->after, p->roots);
            if (field == "changes")return change_values(*this, *p);
            if (field == "count")return Value::integer(int64_t(p->writes.size()));
            fail("edit fields are ok, error, before, after, changes, and count", span);
        }
        if (base.tag == Tag::Receipt) {
            auto*r = base.as<Receipt>();
            if (field == "edit")return Value::object(r->plan);
            if (field == "changes")return change_values(*this, *r->plan);
            fail("edit receipt fields are edit and changes", span);
        }
        auto*r = base.as<Result>();
        if (field == "ok")return Value::integer(r->ok);
        if (field == "receipt")return r->receipt?Value::object(r->receipt):Value();
        if (field == "error")return r->error?Value::object(r->error):Value();
        if (field == "conflicts")return conflict_values(*this, r->issues);
        fail("edit result fields are ok, error, receipt, and conflicts", span);
    }
    Value VM::edit_binary(std::string_view op, Value a, Value b, Span span) {
        bool both = a.tag == Tag::Edit && b.tag == Tag::Edit;
        if (op == "==" || op == "!=") {
            bool same = both && plans_equal(*a.as<Plan>(), *b.as<Plan>());
            return Value::boolean(op == "=="?same:!same);
        }
        if (!both || a.as<Plan>()->owner != this || b.as<Plan>()->owner != this)fail("edit operators require two edits from this runtime", span);
        auto*left = a.as<Plan>(), *right = b.as<Plan>();
        if (op == "+")return Value::object(combined(*this, left, right, span, false));
        if (op == "-")return Value::object(subtract(*this, left, right, span));
        if (op == "<=" || op == "<")return Value::boolean(plan_subset(*left, *right) && (op == "<=" || !plans_equal(*left, *right)));
        if (op == ">=" || op == ">")return Value::boolean(plan_subset(*right, *left) && (op == ">=" || !plans_equal(*left, *right)));
        fail("unsupported edit operator", span);
    }
    Value VM::edit_builtin(const std::string&name, const Bound&bound, Span span) {
        if (name == "undo") {
            EditTimer timer(EditPhase::Undo);
            Value v = bound.get("input");
            if (v.tag != Tag::Receipt)fail("undo expects a successful application receipt: apply{change}.receipt", span);
            return Value::object(apply(*this, inverse(*this, v.as<Receipt>()->plan), span));
        }
        auto*change = require_edit(*this, bound.get("input"), span);
        if (name == "apply") {
            EditTimer timer(EditPhase::Apply);
            return Value::object(apply(*this, change, span));
        }
        if (name == "preview") {
            EditTimer timer(EditPhase::Preview);
            return change->error ? Value::object(change->error)
                : preview(*this, plain_truth(bound.get("before")) ? change->before : change->after, change->roots);
        }
        if (name == "changes")return change_values(*this, *change);
        if (name == "inverse")return Value::object(inverse(*this, change));
        if (name == "compose")return Value::object(combined(*this, change, require_edit(*this, bound.get("other"), span), span, true));
        if (name == "conflicts") {
            std::vector<Issue>issues;
            if (!bound.has("other")) {
                if (plain_truth(bound.get("sequential")))fail("sequential conflict queries require two edits", span);
                issues = stale(*this, *change);
            } else issues = plan_conflicts(*this, *change, *require_edit(*this, bound.get("other"), span), plain_truth(bound.get("sequential")));
            return conflict_values(*this, issues);
        }
        throw std::runtime_error("unimplemented native edit builtin");
    }

}
// namespace bang

