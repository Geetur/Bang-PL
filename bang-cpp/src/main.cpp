#include "edits.hpp"
#include "frontend.hpp"
#include "edit_profile.hpp"
#include "project.hpp"
#include <cerrno>
#include <csignal>
#include <cstring>
#include <iterator>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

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

std::string read_buffer() {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
#endif
    return {std::istreambuf_iterator<char>(std::cin), {}};
}

int editor_column(std::string_view text, bang::Span span) {
    for (int row = 1; row < span.row; ++row) {
        auto next = text.find('\n');
        if (next == text.npos) return 1;
        text.remove_prefix(next + 1);
    }
    int character = 1, column = 1;
    for (uint8_t byte : text) {
        if (byte == '\n') break;
        if ((byte & 0xc0) == 0x80) continue;
        if (character++ >= span.start) break;
        column += byte >= 0xf0 && byte <= 0xf4 ? 2 : 1;
    }
    return column;
}

void report_error(const bang::SourceFile& source, const bang::SourceFailure& error,
                  bool diagnostics_json, bool editor_diagnostics) {
    using bang::Json;
    if (diagnostics_json) {
        const auto span = error.span;
        std::cout << Json(Json::Array{Json::Object{
            {"file", bang::path_utf8(source.path)}, {"kind", error.category},
            {"message", error.message}, {"line", span.row}, {"start", span.start},
            {"end", error.single_column ? span.start + 1 : span.end},
        }}).dump() << '\n';
        return;
    }
    if (editor_diagnostics) {
        auto message = error.message;
        std::replace(message.begin(), message.end(), '\n', ' ');
        std::replace(message.begin(), message.end(), '\r', ' ');
        std::cerr << bang::path_utf8(source.path) << ':' << error.span.row << ':'
            << editor_column(source.text, error.span) << ": BANG ERROR " << message << '\n';
    }
    std::cerr << bang::render_source_error(source.text, error) << '\n';
}
int run_cli(const std::vector<std::string>& args) {
    using namespace bang;
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    VM vm;
    vm.interrupt_flag=&interrupted;
    std::signal(SIGINT, stop_execution);
    std::string input, source, observation, output, project_path, import_root;
    std::optional<ProjectSource> linked_source;
    bool check_only = false, stdin_source = false, diagnostics_json = false, editor_diagnostics = false;
    bool project_tests = false, write_lock = false, profile_edits = false;
    EditProfile profile;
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
            else if (arg == "--project") project_path = argument(i);
            else if (arg == "--import-root") import_root = argument(i);
            else if (arg == "--test") project_tests = true;
            else if (arg == "--lock") write_lock = true;
            else if (arg == "--check") check_only = true;
            else if (arg == "--stdin") stdin_source = true;
            else if (arg == "--diagnostics-json") diagnostics_json = true;
            else if (arg == "--editor-diagnostics") editor_diagnostics = true;
            else if (arg == "--edit-stats") profile_edits = true;
            else if (arg == "--no-fs") vm.allow_fs = false;
            else if (arg == "--allow-env") vm.allow_env = true;
            else if (arg == "--allow-clock") vm.allow_clock = true;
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
                std::cout << "Bang native bytecode VM 0.3.2 (C++23, bytecode ABI 1)\n";
                return 0;
            } else if (arg == "--help" || arg == "-h") {
                std::cout << "Usage: bang-vm program.bang [--no-fs] [--allow-env] [--allow-clock] [--trace] [--max-call-depth N] [--no-regions] [--stats] [-- ARGS...]\n"
                             "       bang-vm program.bang --compile program.bbc\n"
                             "       bang-vm --bytecode program.bbc\n"
                             "       bang-vm --disassemble program.bbc\n"
                             "       bang-vm --check [--stdin] [--diagnostics-json] program.bang\n"
                             "       bang-vm --project DIR [--check | --test | --lock]\n"
                             "       bang-vm --project DIR --check [--stdin] [--diagnostics-json] file.bang\n"
                             "       bang-vm program.bang --edit-stats\n"
                             "       bang-vm --check --import-root DIR program.bang\n";
                return 0;
            } else if (arg == "--") {
                if (input.empty() && project_path.empty()) set_input(argument(i));
                else {
                    vm.program_args.insert(vm.program_args.end(), args.begin() + i + 1, args.end());
                    break;
                }
            }
            else if (arg.starts_with('-')) throw std::runtime_error("unknown option: " + arg);
            else if (input.empty()) set_input(arg);
            else vm.program_args.push_back(arg);
        }
        if ((stdin_source || diagnostics_json) && !check_only)
            throw std::runtime_error("--stdin and --diagnostics-json require --check");
        if (check_only && (!check || disassemble || tokens || ast || !output.empty() || bytecode))
            throw std::runtime_error("--check is a source-only check");
        if (stdin_source && input.empty()) throw std::runtime_error("--stdin requires a source path");
        if ((project_tests || write_lock) && project_path.empty())
            throw std::runtime_error("--test and --lock require --project");
        if ((project_tests || write_lock) && (check_only || !input.empty() || profile_edits))
            throw std::runtime_error("--test and --lock select the project files themselves");
        if (project_tests && write_lock) throw std::runtime_error("choose --test or --lock");
        if (!project_path.empty()) {
            if (bytecode || disassemble || !output.empty() || !observation.empty() || tokens || ast || !check)
                throw std::runtime_error("project mode expects Bang source");
            const auto requested = input.empty() ? std::filesystem::path{}
                : std::filesystem::weakly_canonical(std::filesystem::absolute(std::filesystem::u8path(input)));
            const std::optional<SourceFile> buffer = stdin_source
                ? std::optional<SourceFile>{{requested, read_buffer()}} : std::nullopt;
            Project project(std::filesystem::u8path(project_path), !write_lock);
            if (write_lock) {
                project.write_lock();
                std::cout << "Wrote " << path_utf8(project.root / "bang.lock") << '\n';
                return 0;
            }
            if (!check_only) std::filesystem::current_path(project.root);
            auto execute = [&](const std::filesystem::path& target) -> int {
                ProjectSource program;
                try {
                    program = project.link(target, buffer ? &*buffer : nullptr);
                    auto module = program.compile();
                    if (check_only) {
                        if (diagnostics_json) std::cout << "[]\n";
                        return 0;
                    }
                    VM instance;
                    instance.interrupt_flag = vm.interrupt_flag;
                    instance.allow_fs = vm.allow_fs;
                    instance.allow_env = vm.allow_env;
                    instance.allow_clock = vm.allow_clock;
                    instance.program_args = vm.program_args;
                    instance.trace_enabled = vm.trace_enabled;
                    instance.gc_stress = vm.gc_stress;
                    instance.specialize_regions = vm.specialize_regions;
                    instance.max_depth = vm.max_depth;
                    instance.load(module);
                    instance.run();
                    return 0;
                } catch (const ProgramExit& stop) {
                    return stop.code;
                } catch (const LocatedSourceFailure& error) {
                    report_error(error.file, error, diagnostics_json, true);
                    return error.status;
                } catch (const SourceFailure& error) {
                    auto [file, span] = program.locate(error.span);
                    report_error(file, SourceFailure(error.category, error.message, span, error.status,
                        error.single_column), diagnostics_json, true);
                    return error.status;
                } catch (const Failure& error) {
                    auto [file, span] = program.locate(error.span);
                    report_error(file, SourceFailure("EvaluatorError", error.message, span, 4), false, true);
                    return 4;
                }
            };
            if (project_tests) {
                if (project.tests.empty()) throw std::runtime_error("bang.json declares no tests");
                size_t passed = 0;
                for (const auto& test : project.tests) {
                    const int status = execute(test);
                    if (status == 0) ++passed;
                    std::cout << (status == 0 ? "PASS " : "FAIL ")
                        << path_utf8(test.lexically_relative(project.root)) << '\n';
                }
                std::cout << passed << '/' << project.tests.size() << " test files passed\n";
                return passed == project.tests.size() ? 0 : 1;
            }
            if (!requested.empty() && !check_only)
                throw std::runtime_error("select a project source file with --check");
            if (profile_edits) edit_profile = &profile;
            const int status = execute(requested.empty() ? project.entry : requested);
            edit_profile = nullptr;
            if (profile_edits && status == 0) profile.report(std::cerr);
            return status;
        }
        if (input.empty()) throw std::runtime_error("a Bang source file or bytecode module is required");
        const auto path = std::filesystem::u8path(input);
        auto started = std::chrono::steady_clock::now();
        if (bytecode) vm.load(path);
        else {
            if (stdin_source) source = read_buffer();
            else {
                errno = 0;
                std::error_code ec;
                bool directory = std::filesystem::is_directory(path, ec);
                std::ifstream file(path, std::ios::binary);
                if (directory || !file) {
                    int error = directory ? EISDIR : errno;
                    auto message = std::string("[Errno ") + std::to_string(error) + "] "
                        + std::strerror(error) + ": " + py_quote(input);
                    if (diagnostics_json) {
                        report_error({path, {}}, SourceFailure("FileError", message, {1, 1, 2}, 1), true, false);
                    } else std::cerr << "[FileError] " << message << '\n';
                    return 1;
                }
                source.assign(std::istreambuf_iterator<char>(file), {});
            }
            const auto boundary = import_root.empty() ? std::filesystem::path{}
                : std::filesystem::weakly_canonical(std::filesystem::absolute(std::filesystem::u8path(import_root)));
            linked_source = link_imports(path, source, boundary);
            auto* token_output = tokens ? &std::cout : nullptr;
            auto* ast_output = ast ? &std::cout : nullptr;
            auto module = linked_source ? linked_source->compile(check, token_output, ast_output)
                : compile_source(source, check, token_output, ast_output);
            if (check_only) {
                if (diagnostics_json) std::cout << "[]\n";
                return 0;
            }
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
        if (profile_edits) edit_profile = &profile;
        int status = 0;
        try {
            vm.run();
        } catch (const ProgramExit& stop) {
            status = stop.code;
        }
        edit_profile = nullptr;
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
        if (profile_edits) profile.report(std::cerr);
        return status;
    } catch (const Interrupted& error) {
        edit_profile = nullptr;
        if (!observation.empty() && !vm.frames.empty())
            vm.write_observation(std::filesystem::u8path(observation));
        std::cerr << "[NativeError] " << error.what() << '\n';
        return 130;
    } catch (const LocatedSourceFailure& error) {
        edit_profile = nullptr;
        const bool dependency = !input.empty() && error.file.path !=
            std::filesystem::weakly_canonical(std::filesystem::absolute(std::filesystem::u8path(input)));
        report_error(error.file, error, diagnostics_json,
            editor_diagnostics || dependency || !project_path.empty() || error.category == "ImportError");
        return error.status;
    } catch (const SourceFailure& error) {
        edit_profile = nullptr;
        if (linked_source) {
            auto [file, span] = linked_source->locate(error.span);
            report_error(file, SourceFailure(error.category, error.message, span, error.status,
                error.single_column), diagnostics_json, true);
        } else report_error({std::filesystem::absolute(std::filesystem::u8path(input)), source}, error,
                diagnostics_json, editor_diagnostics);
        return error.status;
    } catch (const Failure& error) {
        edit_profile = nullptr;
        if (linked_source) {
            auto [file, span] = linked_source->locate(error.span);
            report_error(file, SourceFailure("EvaluatorError", error.message, span, 4), false, true);
        } else if (editor_diagnostics && !bytecode)
            report_error({std::filesystem::absolute(std::filesystem::u8path(input)), source},
                SourceFailure("EvaluatorError", error.message, error.span, 4), false, true);
        else std::cerr << vm.render(error) << '\n';
        if (!observation.empty()) {
            try { vm.write_observation(std::filesystem::u8path(observation)); }
            catch (const std::exception&) {}
        }
        return 4;
    } catch (const std::bad_alloc&) {
        edit_profile = nullptr;
        std::cerr << "[NativeError] memory allocation failed\n";
        return 70;
    } catch (const std::exception& error) {
        edit_profile = nullptr;
        if (diagnostics_json) {
            const auto file = input.empty() ? project_path : input;
            report_error({std::filesystem::u8path(file), {}},
                SourceFailure("ProjectError", error.what(), {1, 1, 2}, 2), true, false);
        } else {
            std::cerr << (project_path.empty() ? "[BytecodeError] " : "[ProjectError] ")
                << error.what() << '\n';
        }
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
