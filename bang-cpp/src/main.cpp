#include "edits.hpp"
#include "frontend.hpp"
#include <cerrno>
#include <csignal>
#include <cstring>
#include <iterator>

namespace bang {
void VM::write_observation(const std::filesystem::path&path){
    std::unordered_map<Obj*,size_t>ids;std::vector<Obj*>queue;
    auto encode=[&](Value v)->std::string{
        if(v.tag==Tag::None)return "[\"none\"]";if(v.tag==Tag::Unbound)return "[\"unbound\"]";if(v.tag==Tag::Absent)return "[\"absent\"]";
        if(v.tag==Tag::Int||v.tag==Tag::BigInt)return "[\"int\","+json_quote(v.tag==Tag::Int?std::to_string(v.i):big_string(v.as<BigInteger>()->value))+"]";
        if(v.tag==Tag::Bool)return "[\"bool\","+std::to_string(v.i)+"]";
        if(v.tag==Tag::Float)return "[\"float\","+json_quote(format(v))+"]";
        if(v.tag==Tag::String)return "[\"str\","+json_quote(v.as<String>()->text)+"]";
        auto[it,new_value]=ids.emplace(v.obj,ids.size());if(new_value)queue.push_back(v.obj);return "[\"ref\","+std::to_string(it->second)+"]";
    };
    std::string globals="[";if(!frames.empty()&&frames[0].local){auto*e=frames[0].local;for(size_t i=0;i<e->order.size();++i){int n=e->order[i];if(i)globals+=',';globals+='['+json_quote(module.names[n])+','+encode(e->slots[n])+']';}}globals+=']';std::vector<std::string>nodes;
    for(size_t pos=0;pos<queue.size();++pos){Obj*o=queue[pos];std::string node="{\"kind\":"+json_quote(type_name(Value::object(o)));
        if(o->kind==Tag::Array||o->kind==Tag::Set||o->kind==Tag::Frozen){node+=",\"items\":[";auto&items=static_cast<Sequence*>(o)->values;for(size_t i=0;i<items.size();++i){if(i)node+=',';node+=encode(items[i]);}node+=']';}
        else if(o->kind==Tag::Dict){node+=",\"items\":[";auto&items=static_cast<Mapping*>(o)->entries;for(size_t i=0;i<items.size();++i){if(i)node+=',';node+='['+encode(items[i].first)+','+encode(items[i].second)+']';}node+=']';}
        else if(o->kind==Tag::Record){auto*r=static_cast<Record*>(o);node+=",\"name\":"+json_quote(r->schema->name)+",\"schema\":"+encode(Value::object(r->schema))+",\"fields\":[";for(size_t i=0;i<r->fields.size();++i){if(i)node+=',';node+='['+json_quote(r->schema->fields[i])+','+encode(r->fields[i])+']';}node+=']';}
        else if(o->kind==Tag::Schema){auto*s=static_cast<Schema*>(o);if(s==conflict_type)node+=",\"builtin_schema\":\"EditConflict\"";else if(s==change_type)node+=",\"builtin_schema\":\"EditChange\"";node+=",\"name\":"+json_quote(s->name)+",\"fields\":[";for(size_t i=0;i<s->fields.size();++i){if(i)node+=',';node+=json_quote(s->fields[i]);}node+=']';}
        else if(o->kind==Tag::Function){auto*f=static_cast<Function*>(o);node+=",\"name\":"+(f->name.empty()?std::string("null"):json_quote(f->name))+",\"line\":"+std::to_string(f->line);}
        else if(o->kind==Tag::Builtin)node+=",\"name\":"+json_quote(static_cast<Builtin*>(o)->name);
        else if(o->kind==Tag::Error){auto*e=static_cast<Error*>(o);node+=",\"error_kind\":"+json_quote(e->category)+",\"message\":"+json_quote(e->message)+",\"line\":"+std::to_string(e->span.row)+",\"column\":"+std::to_string(e->span.start)+",\"end_column\":"+std::to_string(e->span.end)+",\"source\":"+json_quote(e->source)+",\"diagnostic\":"+json_quote(e->diagnostic);}
        else if(o->kind==Tag::Edit){auto*p=static_cast<Plan*>(o);node+=",\"ok\":"+std::to_string(!p->error)+",\"count\":"+std::to_string(p->writes.size())+",\"error\":"+encode(p->error?Value::object(p->error):Value());}
        else if(o->kind==Tag::Receipt)node+=",\"edit\":"+encode(Value::object(static_cast<Receipt*>(o)->plan));
        else if(o->kind==Tag::Result){auto*r=static_cast<Result*>(o);node+=",\"ok\":"+std::to_string(r->ok)+",\"receipt\":"+encode(r->receipt?Value::object(r->receipt):Value())+",\"error\":"+encode(r->error?Value::object(r->error):Value())+",\"conflict_count\":"+std::to_string(r->issues.size());}
        nodes.push_back(node+'}');
    }
    std::ofstream out(path,std::ios::binary);if(!out)throw std::runtime_error("cannot write observation file");out<<"{\"module_source\":"<<json_quote(module.source)<<",\"globals\":"<<globals<<",\"nodes\":[";for(size_t i=0;i<nodes.size();++i){if(i)out<<',';out<<nodes[i];}out<<"]}\n";
}
}
namespace {
volatile std::sig_atomic_t interrupted=0;
void stop_execution(int) { interrupted=1; }
int run_cli(const std::vector<std::string>& args) {
    using namespace bang;
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    VM vm;
    vm.interrupt_flag=&interrupted;
    std::signal(SIGINT, stop_execution);
    std::string input, source, observation, output;
    bool bytecode = false, disassemble = false, stats = false, check = true;
    bool tokens = false, ast = false;
    try {
        auto argument = [&](size_t& i) -> const std::string& {
            if (i + 1 == args.size()) throw std::runtime_error(args[i] + " requires a value");
            return args[++i];
        };
        auto set_input = [&](std::string path) {
            if (!input.empty()) throw std::runtime_error("expected exactly one input file");
            input = std::move(path);
        };
        for (size_t i = 1; i < args.size(); ++i) {
            const auto& arg = args[i];
            if (arg == "--bytecode") {
                bytecode = true;
                set_input(argument(i));
            } else if (arg == "--disassemble") {
                disassemble = true;
                if (i + 1 < args.size() && !args[i + 1].starts_with('-')) {
                    auto path = argument(i);
                    bytecode = std::filesystem::u8path(path).extension() == ".bbc";
                    set_input(path);
                }
            } else if (arg == "--compile") output = argument(i);
            else if (arg == "--no-fs") vm.allow_fs = false;
            else if (arg == "--trace") vm.trace_enabled = true;
            else if (arg == "--tokens") tokens = true;
            else if (arg == "--ast") ast = true;
            else if (arg == "--gc-stress") vm.gc_stress = true;
#ifdef BANG_VM_TEST_CONTROLS
            else if (arg == "--fault-after") vm.fault_after = std::stoi(argument(i));
#endif
            else if (arg == "--no-regions") vm.specialize_regions = false;
            else if (arg == "--stats") stats = true;
            else if (arg == "--no-check") check = false;
            else if (arg == "--observe-json") observation = argument(i);
            else if (arg == "--max-call-depth") {
                auto& value = argument(i);
                size_t end = 0;
                vm.max_depth = std::stoi(value, &end);
                if (vm.max_depth < 1 || end != value.size())
                    throw std::runtime_error("--max-call-depth must be a positive integer");
            } else if (arg == "--version") {
                std::cout << "Bang native bytecode VM 0.1.0 (C++23, module ABI 1)\n";
                return 0;
            } else if (arg == "--help" || arg == "-h") {
                std::cout << "Usage: bang-vm program.bang [--no-fs] [--trace] [--max-call-depth N] [--no-regions] [--stats]\n"
                             "       bang-vm program.bang --compile program.bbc\n"
                             "       bang-vm --bytecode program.bbc\n"
                             "       bang-vm --disassemble program.bbc\n";
                return 0;
            } else if (arg == "--") set_input(argument(i));
            else if (arg.starts_with('-')) throw std::runtime_error("unknown option: " + arg);
            else set_input(arg);
        }
        if (input.empty()) throw std::runtime_error("a Bang source file or bytecode module is required");
        const auto path = std::filesystem::u8path(input);
        auto started = std::chrono::steady_clock::now();
        if (bytecode) vm.load(path);
        else {
            errno = 0;
            std::error_code ec;
            bool directory = std::filesystem::is_directory(path, ec);
            std::ifstream file(path, std::ios::binary);
            if (directory || !file) {
                int error = directory ? EISDIR : errno;
                std::cerr << "[FileError] [Errno " << error << "] "
                          << std::strerror(error) << ": " << py_quote(input) << '\n';
                return 1;
            }
            source.assign(std::istreambuf_iterator<char>(file), {});
            auto module = compile_source(source, check, tokens ? &std::cout : nullptr, ast ? &std::cout : nullptr);
            if (!output.empty()) {
                save_bytecode(module, std::filesystem::u8path(output));
                return 0;
            }
            vm.load(module);
        }
        if (disassemble) {
            vm.disassemble(std::cout);
            return 0;
        }
        auto loaded = std::chrono::steady_clock::now();
        vm.run();
        auto finished = std::chrono::steady_clock::now();
        if (!observation.empty()) vm.write_observation(std::filesystem::u8path(observation));
        if (stats) {
            using namespace std::chrono;
            std::cerr << "{\"instructions\":" << vm.instructions
                      << ",\"region_entries\":" << vm.region_entries
                      << ",\"region_steps\":" << vm.region_steps
                      << ",\"region_guard_exits\":" << vm.region_exits
                      << ",\"collections\":" << vm.collections
                      << ",\"live_objects\":" << vm.heap.size()
                      << ",\"peak_objects\":" << vm.peak_objects
                      << ",\"load_ns\":" << duration_cast<nanoseconds>(loaded - started).count()
                      << ",\"run_ns\":" << duration_cast<nanoseconds>(finished - loaded).count()
                      << "}\n";
        }
        return 0;
    } catch (const Interrupted& error) {
        if (!observation.empty() && !vm.frames.empty())
            vm.write_observation(std::filesystem::u8path(observation));
        std::cerr << "[NativeError] " << error.what() << '\n';
        return 130;
    } catch (const SourceFailure& error) {
        std::cerr << render_source_error(source, error) << '\n';
        return error.status;
    } catch (const Failure& error) {
        std::cerr << vm.render(error) << '\n';
        if (!observation.empty()) {
            try { vm.write_observation(std::filesystem::u8path(observation)); }
            catch (const std::exception&) {}
        }
        return 4;
    } catch (const std::bad_alloc&) {
        std::cerr << "[NativeError] memory allocation failed\n";
        return 70;
    } catch (const std::exception& error) {
        std::cerr << "[BytecodeError] " << error.what() << '\n';
        return 2;
    }
}
}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
    std::vector<std::string> args;
    for (int i = 0; i < argc; ++i) {
        auto text = std::filesystem::path(argv[i]).u8string();
        args.emplace_back(text.begin(), text.end());
    }
    return run_cli(args);
}
#else
int main(int argc, char** argv) { return run_cli({argv, argv + argc}); }
#endif
