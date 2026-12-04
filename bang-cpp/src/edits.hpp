#pragma once
#include "runtime.hpp"
namespace bang {
    enum class ResourceKind:uint8_t {
        Whole, Shape, Item, Binding, Field, Key
    };
    struct Slot {
        uint64_t revision = 0, index = 0;
        bool operator == (const Slot&)const = default;
    };
    struct Resource {
        ResourceKind kind = ResourceKind::Whole;
        Value key;
        Slot slot;
    };
    struct RHash {
        size_t operator()(const Resource&r)const{return size_t(r.kind)*0x9e3779b9u^(r.kind == ResourceKind::Item?size_t(r.slot.revision*1000003+r.slot.index):r.kind >= ResourceKind::Binding?hash_value(r.key):0); }
    };
    struct REqual {
        bool operator()(const Resource&a, const Resource&b)const{return a.kind == b.kind && (a.kind == ResourceKind::Item?a.slot == b.slot:a.kind >= ResourceKind::Binding?equal(a.key, b.key):true); }
    };
    struct Location {
        Obj* object = nullptr;
        Resource resource;
    };
    struct LHash {
        size_t operator()(const Location&l)const{return size_t(reinterpret_cast<uintptr_t>(l.object)>>3)^RHash{}(l.resource); }
    };
    struct LEqual {
        bool operator()(const Location&a, const Location&b)const{return a.object == b.object && REqual{}(a.resource, b.resource); }
    };
    using Locations = std::unordered_set<Location, LHash, LEqual>;
    using Dependencies = std::unordered_map<Location, Locations, LHash, LEqual>;
    using Positions = std::unordered_map<Location, Span, LHash, LEqual>;
    struct Revision {
        uint64_t number;
    };
    using Rev = std::shared_ptr<const Revision>;
    struct Stamp {
        uint64_t epoch = 0;
        Rev shape;
        std::unordered_map<Resource, Rev, RHash, REqual> versions;
        std::vector<Slot> slots;
    };
    struct Tracking {
        uint64_t uid = 0;
        Stamp stamp;
    };
    struct Frozen {
        enum class Kind {
            Scalar, Sequence, Pairs, Slots
        };
        Kind kind = Kind::Scalar;
        Value scalar;
        std::vector<Value> seq;
        std::vector<std::pair<Value, Value>> pairs;
        std::vector<Slot> slots;
        Frozen() = default;
        Frozen(Value v):scalar(v){}void trace(std::vector<Obj*>&o)const;
    };
    using States = std::unordered_map<Obj*, Frozen>;
    struct Graph {
        States states;
        std::unordered_map<Obj*, Stamp> stamps;
        Frozen value(const Location&)const;
        bool version_equal(const Location&, const Graph&)const;
        std::string version_fingerprint(const Location&)const;
        void trace(std::vector<Obj*>&)const;
    };
    struct Origin {
        Locations reads, writes;
    };
    struct Plan:Obj {
        VM* owner;
        Graph before, after;
        Locations reads, writes, bindings;
        Dependencies dependencies;
        std::vector<Location> roots;
        std::unordered_set<Obj*> allowed;
        Positions positions;
        Error* error = nullptr;
        std::unordered_map<uint64_t, Origin> origins;
        Plan(uint64_t id, VM*v):Obj(Tag::Edit, id), owner(v){}void trace(std::vector<Obj*>&)const override;
    };
    struct Receipt:Obj {
        Plan* plan;
        Receipt(uint64_t id, Plan*p):Obj(Tag::Receipt, id), plan(p){}void trace(std::vector<Obj*>&o)const override{o.push_back(plan); }
    };
    struct Issue {
        std::string kind;
        uint64_t target;
        std::string key, expected, actual, message;
        Span span;
    };
    struct Result:Obj {
        bool ok;
        Receipt* receipt = nullptr;
        Error* error = nullptr;
        std::vector<Issue> issues;
        Result(uint64_t id, bool success):Obj(Tag::Result, id), ok(success){}void trace(std::vector<Obj*>&o)const override{if (receipt)o.push_back(receipt); if (error)o.push_back(error); }
    };
    struct Context {
        VM* owner;
        Graph graph;
        std::unordered_map<Obj*, Obj*> copies, reverse;
        std::unordered_set<Obj*> locals, functions, allowed;
        Locations reads, writes, bindings;
        Dependencies dependencies;
        Positions positions;
        std::vector<Location> roots;
        std::vector<Value> root_values;
        std::vector<Env*> saved_scopes;
        size_t frame_depth = 0, stack_size = 0, place_size = 0, iterator_size = 0;
        int end_ip = 0;
        Span span;
        uint64_t steps = 0;
        Context(VM*v):owner(v){}void trace(std::vector<Obj*>&)const;
    };
    Tracking& track(VM&, Obj*);
    bool editable(Value);
    Frozen frozen_state(VM&, Obj*);
    bool frozen_same(const Frozen&, const Frozen&);
    Graph capture(VM&, const std::vector<Env*>&, const std::vector<Obj*>&extra = {});
    std::unordered_map<Obj*, Obj*> clone_graph(VM&, const Graph&, std::unordered_map<Obj*, Obj*>existing = {});
    Env* context_scope(VM&, Env*);
    Value resolved(Value, const std::unordered_map<Obj*, Obj*>&);
    Value preview(VM&, const Graph&, const std::vector<Location>&);
    Value change_values(VM&, const Plan&);
    Value conflict_values(VM&, const std::vector<Issue>&);
    std::string format_edit(Value);
    bool plans_equal(const Plan&, const Plan&);
    bool overlaps(const Location&, const Location&);
    std::vector<Location> sorted_locations(const Locations&);
    std::string location_label(const Location&);
}
