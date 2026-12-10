#pragma once
#include "json.hpp"
#include "bigint.hpp"
#include "opcodes.hpp"
#include "region.hpp"
#include <algorithm>
#include <array>
#include <bit>
#include <chrono>
#include <csignal>
#include <deque>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <memory>
#include <optional>
#include <set>
#include <sstream>
#include <span>
#include <unordered_map>
#include <unordered_set>
#include <utility>

namespace bang {
    enum class Tag:uint8_t {
        None, Unbound, Absent, Int, Bool, Float, String, BigInt, Array, Dict, Set, Frozen, Schema, Record, Function, Builtin, Environment, Slice, Error, Edit, Receipt, Result, Heap, Deque
    };
    struct Obj;
    struct Env;
    struct Function;
    struct Plan;
    struct Context;
    struct Graph;
    struct Tracking;
    class VM;
    struct Value {
        union {
            int64_t i;
            double d;
            Obj* obj;
        };
        Tag tag;
        Value():i(0), tag(Tag::None){}
        static Value integer(int64_t n) {
            Value v;
            v.i = n;
            v.tag = Tag::Int;
            return v;
        }
        static Value boolean(bool b) {
            Value v = integer(b);
            v.tag = Tag::Bool;
            return v;
        }
        static Value real(double d) {
            Value v;
            v.d = d;
            v.tag = Tag::Float;
            return v;
        }
        static Value special(Tag t) {
            Value v;
            v.tag = t;
            return v;
        }
        static Value object(Obj* p);
        bool number()const{return tag == Tag::Int || tag == Tag::Bool || tag == Tag::Float || tag == Tag::BigInt; }
        bool integral()const{return tag == Tag::Int || tag == Tag::Bool || tag == Tag::BigInt; }
        bool heap()const{return tag >= Tag::String; }
        template<class T>T* as()const {
            return static_cast<T*>(obj);
        }
    };
    static_assert(sizeof(Value) == 16);
    struct Span {
        int row = 1, start = 1, end = 2;
    };
    struct Interrupted:std::exception {
        const char* what()const noexcept override{return "execution interrupted"; }
    };
    struct ProgramExit {
        int code;
    };
    struct Failure:std::exception {
        std::string message;
        Span span;
        Failure(std::string m, Span s):message(std::move(m)), span(s){}const char*what()const noexcept override{return message.c_str(); }
    };
    struct Obj {
        Tag kind;
        bool marked = false, escaped = false;
        uint64_t uid;
        std::unique_ptr<Tracking> tracking;
        Obj(Tag k, uint64_t id);
        virtual ~Obj();
        virtual void trace(std::vector<Obj*>&)const = 0;
    };
    inline Value Value::object(Obj* p) {
        Value v;
        v.obj = p;
        v.tag = p->kind;
        return v;
    }
    inline void edge(std::vector<Obj*>& out, Value v) {
        if (v.heap())out.push_back(v.obj);
    }
    struct HeapEntry {
        Value priority, value;
        uint64_t order;
    };
    struct HeapObject : Obj {
        std::vector<HeapEntry> entries;
        uint64_t next_order = 0;
        bool descending;
        HeapObject(uint64_t id, bool max) : Obj(Tag::Heap, id), descending(max) {}
        void trace(std::vector<Obj*>& out) const override {
            for (const auto& entry : entries) {
                edge(out, entry.priority);
                edge(out, entry.value);
            }
        }
    };
    struct DequeObject : Obj {
        std::deque<Value> items;
        explicit DequeObject(uint64_t id) : Obj(Tag::Deque, id) {}
        void trace(std::vector<Obj*>& out) const override {
            for (auto item : items) edge(out, item);
        }
    };
    struct String:Obj {
        std::string text;
        mutable std::vector<size_t> offsets;
        mutable bool validated = false;
        void validate() const;
        String(uint64_t id, std::string s):Obj(Tag::String, id), text(std::move(s)){}void trace(std::vector<Obj*>&)const override{}const std::vector<size_t>& chars()const;
    };
    struct BigInteger:Obj {
        Big value;
        mutable uint64_t last_modulus = 0, last_residue = 0;
        BigInteger(uint64_t id, Big v):Obj(Tag::BigInt, id), value(std::move(v)){}void trace(std::vector<Obj*>&)const override{}
    };
    bool equal(Value, Value);
    size_t hash_value(Value);
    bool state_same(Value, Value);
    struct VHash {
        size_t operator()(Value v)const{return hash_value(v); }
    };
    struct VEqual {
        bool operator()(Value a, Value b)const{return equal(a, b); }
    };
    struct Sequence:Obj {
        std::vector<Value> values;
        uint64_t mutation = 0;
        mutable std::optional<std::unordered_set<Value, VHash, VEqual>> members;
        mutable std::optional<size_t> frozen_hash;
        void invalidate() {
            members.reset();
            frozen_hash.reset();
        }
        bool contains(Value)const;
        Sequence(uint64_t id, Tag t = Tag::Array):Obj(t, id){}void trace(std::vector<Obj*>& out)const override{for (auto v:values)edge(out, v); }
    };
    void normalize_set(Sequence*);
    struct Mapping:Obj {
        std::vector<std::pair<Value, Value>> entries;
        std::unordered_map<Value, size_t, VHash, VEqual> lookup;
        uint64_t mutation = 0;
        Mapping(uint64_t id):Obj(Tag::Dict, id){}void trace(std::vector<Obj*>&o)const override{for (auto [k, v]:entries) {
            edge(o, k);
            edge(o, v);
        }
        }void rebuild();
        Value& entry(Value k, Value initial = {});
        void put(Value k, Value v) { entry(k) = v; }
        std::optional<Value> get(Value k)const;
    };
    struct Env:Obj {
        std::vector<Value> slots;
        std::vector<uint8_t> present;
        std::vector<int> order;
        Env(uint64_t id, size_t count):Obj(Tag::Environment, id), slots(count, Value::special(Tag::Unbound)), present(count, 0){}void trace(std::vector<Obj*>&o)const override{for (auto n:order)edge(o, slots[n]); }void put(int name, Value v) {
            if (!present[name]) {
                order.push_back(name);
                present[name] = 1;
            }
            slots[name] = v;
        }
        void clear() {
            for (auto n:order) {
                slots[n] = Value::special(Tag::Unbound);
                present[n] = 0;
            }
            order.clear();
        }
    };
    struct Schema:Obj {
        std::string name;
        std::vector<std::string> fields;
        Schema(uint64_t id, std::string n, std::vector<std::string>f):Obj(Tag::Schema, id), name(std::move(n)), fields(std::move(f)){}void trace(std::vector<Obj*>&)const override{}
    };
    struct Record:Obj {
        Schema* schema;
        std::vector<Value> fields;
        Record(uint64_t id, Schema*s, std::vector<Value>f):Obj(Tag::Record, id), schema(s), fields(std::move(f)){}void trace(std::vector<Obj*>&o)const override{o.push_back(schema); for (auto v:fields)edge(o, v); }
    };
    struct Function:Obj {
        int unit;
        std::string name;
        int line;
        std::vector<Env*> closure;
        Function(uint64_t id, int u, std::string n, int l, std::vector<Env*>c):Obj(Tag::Function, id), unit(u), name(std::move(n)), line(l), closure(std::move(c)){}void trace(std::vector<Obj*>&o)const override{for (auto e:closure)o.push_back(e); }
    };
    struct BuiltinSignature;
    struct Builtin:Obj {
        const BuiltinSignature& signature;
        std::string name;
        Builtin(uint64_t id, const BuiltinSignature& spec, std::string n):Obj(Tag::Builtin, id), signature(spec), name(std::move(n)){}void trace(std::vector<Obj*>&)const override{}
    };
    struct Slice:Obj {
        std::array<Value, 3> bounds;
        uint8_t mask;
        Slice(uint64_t id, std::array<Value, 3>b, uint8_t m):Obj(Tag::Slice, id), bounds(b), mask(m){}void trace(std::vector<Obj*>&o)const override{for (auto v:bounds)edge(o, v); }
    };
    struct Error:Obj {
        std::string category, message, source, diagnostic;
        Span span;
        bool constructor = false;
        Error(uint64_t id, std::string k, std::string m, Span s):Obj(Tag::Error, id), category(std::move(k)), message(std::move(m)), span(s){}void trace(std::vector<Obj*>&)const override{}
    };
    enum InstructionFlag : uint8_t {
        ObserveTruth = 1, ParameterSlot = 2, FusedOperands = 4, RegionEntry = 8
    };
    struct Instruction {
        Op op;
        uint8_t flags = 0;
        uint16_t reserved = 0;
        uint32_t arg = 0;
    };
    static_assert(sizeof(Instruction) == 8);
    struct CompoundSite {
        uint32_t target, rhs;
        uint8_t binary;
        bool constant;
    };
    enum class IntegerOp : uint8_t {
        Constant, Parameter, Self, Drop, Math, Jump, FalseBranch, And, Or, Call, Return,
        ParameterMath, ParameterBranch, ParameterReturn, CallWithOffset, MathReturn, AddReturn,
        CallAdjust, BranchLess, BranchLessEqual
    };
    struct IntegerInstruction {
        IntegerOp op;
        uint8_t arithmetic = 0;
        uint32_t destination = 0;
        Value constant;
    };
    struct IntegerFrame {
        Value parameter;
        Value* base = nullptr;
        uint32_t ip = 0;
    };
    struct Unit {
        std::string name;
        int line = 1, variadic = -1;
        bool declared = false;
        std::vector<std::pair<int, bool>> params;
        std::vector<Instruction> code;
        std::vector<uint32_t> spans, work;
        std::vector<CompoundSite> compounds;
        size_t max_stack = 0;
        std::vector<IntegerInstruction> integer_code;
        std::vector<int> integer_names;
        std::vector<Region> regions;
        std::unordered_map<uint32_t, size_t> loop_entries;
        int leaf_region = -1;
    };
    struct CallSite {
        int count;
        std::vector<int> labels;
    };
    struct StageSite {
        int end, roots;
    };
    struct Module {
        std::string source;
        std::vector<std::string> names;
        std::unordered_map<std::string, int> name_ids;
        std::vector<Value> name_values, constants;
        std::vector<Span> spans;
        std::vector<Unit> units;
        std::vector<CallSite> calls;
        std::vector<Schema*> schemas;
        std::vector<StageSite> stages;
        std::vector<std::array<int, 4>> slices;
    };
    struct Place {
        Obj* target = nullptr;
        Value key;
        int name = -1, field = -1, level = 0;
        Span span;
        bool binding = false;
        Value old;
    };
    struct Iterator {
        Value source;
        int64_t position = 0, bound = 0, step = 1;
        size_t byte_position = 0;
        uint64_t mutation = 0;
        bool range = false, wide_range = false;
        Value wide_position;
    };
    struct Bound {
        std::unordered_map<std::string, Value> values;
        std::vector<Value> items;
        bool has(const std::string&s)const{return values.contains(s); }Value get(const std::string&s, Value fallback = {})const{auto i = values.find(s); return i == values.end()?fallback:i->second; }
    };
    struct BuiltinTask {
        std::string name;
        Bound bound;
        Span span;
        std::vector<Value> values, keys, result;
        std::unordered_set<Value, VHash, VEqual> seen;
        Value callback, accumulator, selected, selected_key;
        size_t index = 0;
        int phase = 0;
        bool pending = false, has_acc = false, skip_batch = false;
        void consume_filter(Value item, Value decision, bool invert);

    };
    struct Frame {
        int unit = 0;
        size_t ip = 0, scope_base = 0;
        std::vector<Value> stack;
        std::vector<Env*> scopes;
        std::vector<Place> places;
        std::vector<Iterator> iterators;
        Env* local = nullptr;
        Span call_span;
        std::string call_name;
        std::optional<BuiltinTask> builtin;
        std::unordered_map<int, Value> pending_parameters;
        bool callable = false;
    };

    class VM {
        public:
        Module module;
        std::vector<std::unique_ptr<Obj>> heap;
        uint64_t next_uid = 0, next_revision = 0;
        std::unordered_map<std::string, std::weak_ptr<const struct Revision>> revision_cache;
        size_t allocated_since_gc = 0, gc_threshold = 4096, collections = 0, peak_objects = 0;
        bool allow_fs = true, trace_enabled = false, gc_stress = false;
        bool allow_env = false, allow_clock = false;
        std::vector<std::string> program_args;
        uint64_t random_state = 0;
        int max_depth = 1024, call_depth = 0;
        uint64_t instructions = 0;
        bool specialize_regions = true;
        uint64_t region_entries = 0, region_steps = 0, region_exits = 0;
        std::deque<Frame> frames;
        size_t depth = 0;
        std::vector<Value> builtin_values;
        std::unordered_map<int, Value> builtin_by_name;
        std::vector<Obj*> temporary_roots;
        std::unique_ptr<Context> context;
        Error* error_literal = nullptr;
        Schema* change_type = nullptr;
        Schema* conflict_type = nullptr;
        Value last_result;
        const volatile std::sig_atomic_t* interrupt_flag = nullptr;
#ifdef BANG_VM_TEST_CONTROLS
        int fault_after = -1;
#endif
        void poll_interrupt() const {if (interrupt_flag && *interrupt_flag)throw Interrupted{}; }
        VM();
        ~VM();
        template<class T, class...A>T* make(A && ...args) {
            auto p = std::make_unique<T>(++next_uid, std::forward<A>(args)...);
            T* raw = p.get();
            heap.push_back(std::move(p));
            ++allocated_since_gc;
            peak_objects = std::max(peak_objects, heap.size());
            return raw;
        }
        std::array<Value, 128> ascii_chars{};
        std::unordered_map<uint32_t, Value> char_cache;
        std::vector<Env*> scope_cache;
        Env* acquire_scope();
        void release_scope(Env*);
        Value character(std::string_view bytes) {
            if (bytes.size() == 1 && uint8_t(bytes[0])<128) {
                auto& value = ascii_chars[uint8_t(bytes[0])];
                if (value.tag == Tag::None)value = string(std::string(bytes));
                return value;
            }
            uint32_t key = 0;
            for (unsigned char c:bytes)key = (key<<8)|c;
            if (auto it = char_cache.find(key); it != char_cache.end())return it->second;
            auto result = string(std::string(bytes));
            if (char_cache.size()<512)char_cache.emplace(key, result);
            return result;
        }
        Value string(std::string s) {
            return Value::object(make<String>(std::move(s)));
        }
        Value integer(Big n) {
            return big_fits(n)?Value::integer(big_int64(n)):Value::object(make<BigInteger>(std::move(n)));
        }
        Value array(std::vector<Value> a = {}) {
            auto*p = make<Sequence>();
            p->values = std::move(a);
            return Value::object(p);
        }
        Value record(Schema*s, std::vector<Value> f) {
            return Value::object(make<Record>(s, std::move(f)));
        }
        [[noreturn]]void fail(std::string message, Span span) {
            throw Failure(std::move(message), span);
        }
        std::string render(const Failure&)const;
        std::string source_line(int row)const;
        void load(const std::filesystem::path&);
        void load(const Json&);
        void verify();
        void optimize();
        void lower_integer_function(Unit&);
        bool run_loop_region(Region&, Frame&);
        LeafStatus call_leaf_region(Function*, std::span<const Value>, Span, Value&);
        Value next_character(Iterator&);
        std::optional<Value> run_integer_function(Function*, Value);
        std::vector<IntegerFrame> integer_frames;
        std::vector<Value> integer_stack;
        void collect();
        void run();
        Value pop();
        void trace(std::string_view event, Span, std::string detail = {});
        bool truth(Value);
        Value binary(std::string_view, Value, Value, Span);
        Value unary(std::string_view, Value, Span);
        Value read_name(int, Span);
        Env* binding_scope(int);
        void store_name(int, Value, Span);
        void store_binding(Env*, int, Value, Span, bool initializing = false);
        Value read_index(Value, Value, Span, int level = 1);
        Value read_field(Value, int, Span);
        void write_place(const Place&, Value);
        Value read_place(const Place&);
        void call(Value, std::vector<Value>, std::vector<int>, Span);
        std::optional<Value> invoke_function(Function*, std::span<const Value>, const std::vector<int>&, Span);
        void push_function(Function*, std::span<const Value>, const std::vector<int>&, Span);
        void return_value(Value);
        Bound bind_builtin(const Builtin&, const std::vector<Value>&, const std::vector<int>&, Span);
        std::optional<Value> start_builtin(const Builtin&, Bound, Span);
        void resume_builtin();
        void run_callback_batch(BuiltinTask&);
        void callback(BuiltinTask&, Value, std::vector<Value>);
        Value finish_builtin(BuiltinTask&);
        std::vector<Value> iterable(const std::string&, Value, Span);
        std::vector<Value> aggregate(const std::string&, const Bound&, Span);
        void tick(uint64_t n = 1);
        void observe(Value, bool deep = true);
        void read_location(Obj*, Value, Span, int role = 0);
        void normal_write(Obj*, Value, bool structural = false, int role = 0);
        void permit(Obj*, Value, Span, int role = 0);
        void wrote(Obj*, Value, bool structural, Span, int role = 0);
        void stage_begin(int, Span);
        void stage_root(int, Span);
        void stage_grant(Span);
        void stage_finish(Span);
        bool capture_failure(const Failure&);
        Value edit_field(Value, int, Span);
        Value edit_binary(std::string_view, Value, Value, Span);
        Value edit_builtin(const std::string&, const Bound&, Span);
        void write_observation(const std::filesystem::path&);
        void disassemble(std::ostream&)const;
    };
    std::string format(Value, bool quoted = false);
    std::string type_name(Value);
    std::string diagnostic(Value);
    bool plain_truth(Value);
    Big as_big(Value);
    double as_double(Value);
    bool callable(Value);
    bool hashable(Value);
    int compare(Value, Value);
    bool ordered(Value, Value, std::string_view);
    std::string python_type(Value);
    std::string py_quote(std::string_view);
    std::string strip_unicode(std::string_view, bool trailing_only = false);
    std::vector<size_t> utf8_offsets(std::string_view);
    uint32_t decode_codepoint(std::string_view, size_t start, size_t end);
    void validate_utf8(std::string_view);
    std::array<int64_t, 3> slice_indices(const Slice*, size_t);
    Value value_key(VM&, std::string_view);
}

