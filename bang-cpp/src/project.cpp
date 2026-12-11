#include "project.hpp"
#include <iterator>

namespace bang {
namespace fs = std::filesystem;

namespace {
constexpr std::array<uint32_t, 64> sha_constants{
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
};

std::string normalize_lines(std::string_view text) {
    std::string result;
    result.reserve(text.size());
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] == '\r') {
            result += '\n';
            if (i + 1 < text.size() && text[i + 1] == '\n') ++i;
        } else result += text[i];
    }
    return result;
}

bool identifier(std::string_view text) {
    auto initial = [](char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_'; };
    if (text.empty() || !initial(text.front())) return false;
    for (char c : text.substr(1))
        if (!initial(c) && !(c >= '0' && c <= '9')) return false;
    constexpr std::string_view reserved[]{
        "if","elif","else","for","while","break","continue","return","end",
        "fn","data","edit","in","error","true","false","none",
    };
    return std::find(std::begin(reserved), std::end(reserved), text) == std::end(reserved);
}

std::vector<std::string> strings(const Json& object, std::string_view key) {
    auto it = object.object().find(key);
    if (it == object.object().end()) return {};
    std::vector<std::string> result;
    std::set<std::string> seen;
    for (const auto& item : it->second.array()) {
        if (!seen.insert(item.string()).second)
            throw std::runtime_error("duplicate value in " + std::string(key) + ": " + item.string());
        result.push_back(item.string());
    }
    return result;
}

void identifiers(const std::vector<std::string>& names) {
    for (const auto& name : names)
        if (!identifier(name)) throw std::runtime_error("invalid module or export name: " + name);
}

std::string join(const std::vector<std::string>& values) {
    std::string result;
    for (const auto& value : values) {
        if (!result.empty()) result += ", ";
        result += value;
    }
    return result;
}

Json::Array json_strings(const std::vector<std::string>& values) {
    Json::Array result;
    for (const auto& value : values) result.emplace_back(value);
    return result;
}

void emit(ProjectSource& source, size_t file, int row, std::string_view text) {
    source.text += text;
    source.text += '\n';
    source.lines.push_back({file, row});
}

int emit_file(ProjectSource& source, size_t file, std::string_view text,
              const std::vector<Span>& implied_ends) {
    int row = 1;
    auto ending = implied_ends.begin();
    while (!text.empty()) {
        const auto newline = text.find('\n');
        auto line = text.substr(0, newline);
        if (ending == implied_ends.end() || ending->row != row) {
            emit(source, file, row, line);
        } else {
            // A continued expression can end before a dedented statement on this same line.
            // Pad each piece to keep its original character columns in the source map.
            const auto offsets = utf8_offsets(line);
            size_t start = 0;
            auto piece = [&](size_t stop) {
                auto part = line.substr(offsets[start], offsets[stop] - offsets[start]);
                if (part.find_first_not_of(" \t") != part.npos)
                    emit(source, file, row, std::string(start, ' ') + std::string(part));
                start = stop;
            };
            while (ending != implied_ends.end() && ending->row == row) {
                piece(size_t(ending->start - 1));
                emit(source, file, row, "end");
                ++ending;
            }
            piece(offsets.size() - 1);
        }
        ++row;
        if (newline == text.npos) break;
        text.remove_prefix(newline + 1);
    }
    const int last = std::max(1, row - 1);
    for (; ending != implied_ends.end(); ++ending) emit(source, file, last, "end");
    return last;
}
}

std::string sha256(std::string_view bytes) {
    std::array<uint32_t, 8> state{
        0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19,
    };
    std::string padded(bytes);
    padded += char(0x80);
    while (padded.size() % 64 != 56) padded += '\0';
    const uint64_t bits = uint64_t(bytes.size()) * 8;
    for (int shift = 56; shift >= 0; shift -= 8) padded += char((bits >> shift) & 0xff);

    for (size_t offset = 0; offset < padded.size(); offset += 64) {
        std::array<uint32_t, 64> words{};
        for (size_t i = 0; i < 16; ++i)
            for (size_t byte = 0; byte < 4; ++byte)
                words[i] = (words[i] << 8) | uint8_t(padded[offset + i * 4 + byte]);
        for (size_t i = 16; i < 64; ++i) {
            const uint32_t x = words[i - 15], y = words[i - 2];
            const uint32_t low = std::rotr(x, 7) ^ std::rotr(x, 18) ^ (x >> 3);
            const uint32_t high = std::rotr(y, 17) ^ std::rotr(y, 19) ^ (y >> 10);
            words[i] = words[i - 16] + low + words[i - 7] + high;
        }
        auto [a,b,c,d,e,f,g,h] = state;
        for (size_t i = 0; i < 64; ++i) {
            const uint32_t upper = std::rotr(e, 6) ^ std::rotr(e, 11) ^ std::rotr(e, 25);
            const uint32_t choose = (e & f) ^ (~e & g);
            const uint32_t first = h + upper + choose + sha_constants[i] + words[i];
            const uint32_t lower = std::rotr(a, 2) ^ std::rotr(a, 13) ^ std::rotr(a, 22);
            const uint32_t majority = (a & b) ^ (a & c) ^ (b & c);
            h = g; g = f; f = e; e = d + first; d = c; c = b; b = a; a = first + lower + majority;
        }
        const std::array<uint32_t, 8> block{a,b,c,d,e,f,g,h};
        for (size_t i = 0; i < state.size(); ++i) state[i] += block[i];
    }
    std::string digest;
    for (uint32_t word : state)
        for (int shift = 28; shift >= 0; shift -= 4) digest += "0123456789abcdef"[(word >> shift) & 15];
    return digest;
}

std::string path_utf8(const fs::path& path) {
    const auto bytes = path.generic_u8string();
    return {bytes.begin(), bytes.end()};
}

std::string read_source(const fs::path& path) {
    if (!fs::is_regular_file(path)) throw std::runtime_error("cannot read " + path_utf8(path));
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot read " + path_utf8(path));
    return {std::istreambuf_iterator<char>(input), {}};
}

Json ProjectSource::compile(bool check, std::ostream* tokens, std::ostream* ast) const {
    auto module = compile_source(text, check, tokens, ast);
    // Schema names are used for display. Bytecode binds them with separate name operands.
    for (auto& schema : module.at("schemas").array()) {
        const auto label = namespace_labels.find(schema[0].string());
        if (label != namespace_labels.end()) schema[0] = label->second;
    }
    return module;
}

std::pair<const SourceFile&, Span> ProjectSource::locate(Span span) const {
    if (span.row > 0 && size_t(span.row) <= lines.size()) {
        const auto line = lines[size_t(span.row) - 1];
        span.row = line.row;
        return {files[line.file], span};
    }
    return {files.back(), {1, 1, 2}};
}

namespace {
struct ModuleEdge {
    std::string alias;
    fs::path path;
    Span span;
};

struct LinkedFile {
    enum class Visit { New, Active, Complete };
    SourceFile source;
    SourceInterface syntax;
    std::vector<ModuleEdge> uses;
    std::vector<std::string> exports;
    std::map<std::string, fs::path> resolved_imports;
    Visit visit = Visit::New;
};

bool inside(const fs::path& root, const fs::path& path) {
    if (root.empty()) return true;
    const auto relative = path.lexically_relative(root);
    return !relative.empty() && relative != "." && *relative.begin() != "..";
}

[[noreturn]] void module_failure(const SourceFile& file, Span span, std::string message) {
    throw LocatedSourceFailure(file, SourceFailure("ImportError", std::move(message), span, 3));
}

class SourceGraph {
    using Read = std::function<SourceFile(const fs::path&)>;
    using Configuration = std::function<SourceNamespace(const fs::path&)>;
    fs::path root;
    Read read;
    Configuration configure;
    std::map<fs::path, LinkedFile> units;
    std::vector<const LinkedFile*> order;

    fs::path resolve(const SourceFile& file, const SourceImport& import) const {
        if (import.path.find_first_of("\n\r") != std::string::npos)
            module_failure(file, import.path_span, "import paths must stay on one line");
        const auto relative = fs::u8path(import.path);
        if (relative.has_root_path() || relative.extension() != ".bang")
            module_failure(file, import.path_span, "import expects a relative .bang path");
        std::error_code error;
        auto target = fs::weakly_canonical(file.path.parent_path() / relative, error);
        if (error || !fs::is_regular_file(target, error))
            module_failure(file, import.path_span, "cannot import " + py_quote(import.path));
        if (target.extension() != ".bang" || !inside(root, target))
            module_failure(file, import.path_span, "import must resolve to a .bang file inside the source root");
        return target;
    }

    LinkedFile& get(const fs::path& path) {
        if (auto found = units.find(path); found != units.end()) return found->second;
        auto file = read(path);
        file.text = normalize_lines(file.text);
        SourceInterface syntax;
        try { syntax = front::inspect_module(file.text); }
        catch (const SourceFailure& error) { throw LocatedSourceFailure(file, error); }

        const auto manifest = configure(path);
        std::vector<ModuleEdge> imports;
        std::map<std::string, fs::path> aliases;
        for (const auto& [name, target] : manifest.imports) {
            aliases.emplace(name, target);
            imports.push_back({name, target, {1, 1, 2}});
        }
        std::set<std::string> declared_aliases;
        std::map<std::string, fs::path> resolved;
        for (const auto& import : syntax.imports) {
            const auto target = manifest.pinned_imports
                ? manifest.pinned_imports->at(import.path) : resolve(file, import);
            resolved.emplace(import.path, target);
            const auto alias = import.alias.name.empty()
                ? path_utf8(fs::u8path(import.path).stem()) : import.alias.name;
            if (!front::module_identifier(alias))
                module_failure(file, import.alias.span, "use 'as name' to give this import a valid alias");
            if (!declared_aliases.insert(alias).second)
                module_failure(file, import.alias.span, "duplicate import alias " + py_quote(alias));
            auto [binding, inserted] = aliases.emplace(alias, target);
            if (!inserted && binding->second != target)
                module_failure(file, import.alias.span, "duplicate import alias " + py_quote(alias));
            if (inserted) imports.push_back({alias, target, import.path_span});
        }

        std::vector<std::string> exports;
        if (!syntax.exports.empty()) {
            std::set<std::string> defined, exposed;
            for (const auto& binding : syntax.bindings) defined.insert(binding.name);
            for (const auto& [alias, _] : aliases) defined.insert(alias);
            for (const auto& name : syntax.exports) {
                if (!defined.contains(name.name))
                    module_failure(file, name.span, "exported name is not defined: " + name.name);
                if (!exposed.insert(name.name).second)
                    module_failure(file, name.span, "duplicate export " + py_quote(name.name));
                exports.push_back(name.name);
            }
        } else if (manifest.exports) exports = *manifest.exports;
        else {
            for (const auto& binding : syntax.bindings)
                if (!binding.name.starts_with('_')) exports.push_back(binding.name);
        }
        return units.emplace(path, LinkedFile{
            std::move(file), std::move(syntax), std::move(imports), std::move(exports), std::move(resolved)
        }).first->second;
    }

public:
    SourceGraph(fs::path root, Read read, Configuration configure)
        : root(std::move(root)), read(std::move(read)), configure(std::move(configure)) {}

    const LinkedFile& visit(const fs::path& path) {
        auto& first = get(path);
        if (first.visit == LinkedFile::Visit::Complete) return first;
        std::vector<std::pair<LinkedFile*, size_t>> pending{{&first, 0}};
        first.visit = LinkedFile::Visit::Active;
        while (!pending.empty()) {
            auto& [file, index] = pending.back();
            if (index == file->uses.size()) {
                file->visit = LinkedFile::Visit::Complete;
                order.push_back(file);
                pending.pop_back();
                continue;
            }
            const auto& edge = file->uses[index++];
            LinkedFile* target = nullptr;
            try { target = &get(edge.path); }
            catch (const LocatedSourceFailure&) { throw; }
            catch (const std::runtime_error& error) {
                module_failure(file->source, edge.span, error.what());
            }
            if (target->visit == LinkedFile::Visit::Active)
                module_failure(file->source, edge.span, "import cycle through " + path_utf8(edge.path));
            if (target->visit == LinkedFile::Visit::New) {
                target->visit = LinkedFile::Visit::Active;
                pending.emplace_back(target, 0);
            }
        }
        return first;
    }

    const auto& files() const { return order; }

    ProjectSource render(bool executable) const {
        ProjectSource program;
        std::string prefix = "__bang_project_";
        while (std::ranges::any_of(order, [&](const auto* file) {
            return file->source.text.find(prefix) != std::string::npos ||
                std::ranges::any_of(file->uses, [&](const auto& use) { return use.alias.starts_with(prefix); });
        })) prefix += '_';

        const auto display_root = root.empty() ? order.back()->source.path.parent_path() : root;
        std::map<fs::path, std::string> values;
        for (const auto* file : order) {
            const auto i = program.files.size();
            program.files.push_back(file->source);
            const bool entry = executable && file == order.back();
            const auto suffix = std::to_string(i);
            const auto init = prefix + (entry ? "entry" : "init_" + suffix);
            std::vector<std::string> parameters, arguments;
            for (const auto& use : file->uses) {
                parameters.push_back(use.alias);
                arguments.push_back(values.at(use.path));
            }
            emit(program, i, 1, "fn " + init + " {" + join(parameters) + "}");
            const int last = emit_file(program, i, file->syntax.body, file->syntax.implied_ends);
            if (!entry) {
                const auto schema = prefix + "exports_" + suffix;
                const auto& path = file->source.path;
                const auto relative = path.lexically_relative(display_root);
                program.namespace_labels.emplace(schema,
                    "module " + py_quote(path_utf8(relative.empty() ? path : relative)));
                const auto fields = join(file->exports);
                emit(program, i, last, "data " + schema + " [" + fields + "]");
                emit(program, i, last, "return " + schema + "{" + fields + "}");
            }
            emit(program, i, last, "end");
            const auto call = init + "{" + join(arguments) + "}";
            if (entry) emit(program, i, 1, call);
            else {
                auto value = prefix + "value_" + suffix;
                emit(program, i, 1, value + " = " + call);
                values.emplace(file->source.path, std::move(value));
            }
        }
        return program;
    }
};
}

std::optional<ProjectSource> link_imports(const fs::path& file, std::string_view text,
                                         const fs::path& import_root) {
    if (text.find("import") == text.npos && text.find("export") == text.npos)
        return std::nullopt;
    auto entry = fs::weakly_canonical(fs::absolute(file));
    SourceGraph graph(import_root, [&](const auto& path) {
        return SourceFile{path, path == entry ? std::string(text) : read_source(path)};
    }, [](const auto&) { return SourceNamespace{}; });
    const auto& root_file = graph.visit(entry);
    if (root_file.syntax.imports.empty() && root_file.syntax.exports.empty()) return std::nullopt;
    return graph.render(true);
}

fs::path Project::local_file(std::string_view name, bool source) const {
    if (name.empty() || name.find('\0') != name.npos) throw std::runtime_error("invalid project path");
    auto relative = fs::u8path(name);
    if (relative.has_root_path()) throw std::runtime_error("project path must be relative: " + std::string(name));
    auto path = fs::weakly_canonical(root / relative);
    if (!inside(root, path))
        throw std::runtime_error("path must stay inside the project: " + std::string(name));
    if (source && path.extension() != ".bang") throw std::runtime_error("expected a .bang file: " + std::string(name));
    return path;
}

Project::Project(const fs::path& path, bool verify_lock) {
    manifest = fs::weakly_canonical(fs::is_directory(path) ? path / "bang.json" : path);
    root = manifest.parent_path();
    try {
        const auto config = Json::parse(read_source(manifest));
        if (config.at("version").integer() != 1) throw std::runtime_error("expected bang.json version 1");
        entry = local_file(config.at("entry").string());
        uses = strings(config, "uses");
        dependencies = strings(config, "dependencies");
        std::set<fs::path> paths{entry};
        for (const auto& test : strings(config, "tests")) {
            auto file = local_file(test);
            if (!paths.insert(file).second) throw std::runtime_error("duplicate project file: " + test);
            tests.push_back(std::move(file));
        }
        if (auto it = config.object().find("modules"); it != config.object().end()) {
            for (const auto& [name, value] : it->second.object()) {
                if (!identifier(name)) throw std::runtime_error("invalid module name: " + name);
                auto file = local_file(value.at("file").string());
                if (!paths.insert(file).second) throw std::runtime_error("duplicate module path: " + path_utf8(file));
                auto exports = strings(value, "exports");
                identifiers(exports);
                modules.emplace(name, ModuleSource{std::move(file), strings(value, "uses"), std::move(exports)});
            }
        }
        std::vector<std::string> roots = uses;
        for (const auto& [name, module] : modules) roots.push_back(name);
        (void)module_order(roots);
        if (!dependencies.empty()) {
            SourceGraph pinned(root, [](const auto& path) { return SourceFile{path, read_source(path)}; },
                [&](const auto& path) { return source_namespace(path); });
            for (const auto& dependency : dependencies) {
                auto found = modules.find(dependency);
                pinned.visit(found == modules.end() ? local_file(dependency) : found->second.file);
            }
            for (const auto* file : pinned.files()) {
                pinned_sources.emplace(file->source.path, file->source.text);
                if (!file->resolved_imports.empty())
                    pinned_imports.emplace(file->source.path, file->resolved_imports);
            }
        }
        if (verify_lock && !dependencies.empty()) {
            const auto lock = local_file("bang.lock", false);
            if (!fs::is_regular_file(lock) || Json::parse(read_source(lock)) != locked_dependencies())
                throw std::runtime_error("dependency lock is missing or changed; review dependencies and run --lock");
        }
    } catch (const std::bad_variant_access&) {
        throw std::runtime_error("invalid field type in bang.json");
    } catch (const std::out_of_range&) {
        throw std::runtime_error("bang.json requires version and entry, and every module requires file");
    }
}

std::vector<std::string> Project::module_order(const std::vector<std::string>& roots) const {
    enum class Visit { Active, Complete };
    std::map<std::string, Visit> visits;
    std::vector<std::string> order;
    std::vector<std::pair<std::string, size_t>> pending;
    auto visit = [&](const std::string& name) {
        if (!modules.contains(name)) throw std::runtime_error("unknown module: " + name);
        auto [it, inserted] = visits.emplace(name, Visit::Active);
        if (inserted) pending.emplace_back(name, 0);
        else if (it->second == Visit::Active) throw std::runtime_error("module import cycle at " + name);
    };
    for (const auto& name : roots) {
        visit(name);
        while (!pending.empty()) {
            auto& [current, index] = pending.back();
            const auto& imports = modules.at(current).uses;
            if (index < imports.size()) visit(imports[index++]);
            else {
                visits.at(current) = Visit::Complete;
                order.push_back(current);
                pending.pop_back();
            }
        }
    }
    return order;
}

Json Project::locked_dependencies() const {
    Json::Object pinned;
    std::set<fs::path> named_paths;
    for (const auto& [name, module] : modules) {
        if (!pinned_sources.contains(module.file)) continue;
        named_paths.insert(module.file);
        pinned.emplace(name, Json::Object{
            {"file", path_utf8(module.file.lexically_relative(root))},
            {"sha256", sha256(pinned_sources.at(module.file))},
            {"uses", json_strings(module.uses)},
            {"exports", json_strings(module.exports)},
        });
    }
    Json::Object sources;
    for (const auto& [file, contents] : pinned_sources)
        if (!named_paths.contains(file))
            sources.emplace(path_utf8(file.lexically_relative(root)), sha256(contents));
    Json::Object lock{{"version", 1}, {"dependencies", std::move(pinned)}};
    if (!sources.empty()) lock.emplace("sources", std::move(sources));
    if (!pinned_imports.empty()) {
        Json::Object aliases;
        for (const auto& [file, imports] : pinned_imports) {
            Json::Object paths;
            for (const auto& [name, target] : imports)
                paths.emplace(name, path_utf8(target.lexically_relative(root)));
            aliases.emplace(path_utf8(file.lexically_relative(root)), std::move(paths));
        }
        lock.emplace("imports", std::move(aliases));
    }
    return lock;
}

void Project::write_lock() const {
    const auto lock = local_file("bang.lock", false);
    auto temp = lock;
    temp += ".tmp";
    if (fs::exists(temp) || fs::is_symlink(temp)) throw std::runtime_error("temporary lockfile already exists");
    const auto data = locked_dependencies().dump();
    try {
        std::ofstream output(temp, std::ios::binary);
        output << data << '\n';
        output.close();
        if (!output) throw std::runtime_error("cannot write dependency lock");
        fs::rename(temp, lock);
    } catch (...) {
        std::error_code ignored;
        fs::remove(temp, ignored);
        throw;
    }
}

SourceNamespace Project::source_namespace(const fs::path& file) const {
    SourceNamespace result;
    if (auto locked = pinned_imports.find(file); locked != pinned_imports.end())
        result.pinned_imports = locked->second;
    auto found = std::ranges::find_if(modules, [&](const auto& item) { return item.second.file == file; });
    const auto* names = &uses;
    if (found != modules.end()) {
        names = &found->second.uses;
        result.exports = found->second.exports;
    } else if (file != entry && std::ranges::find(tests, file) == tests.end()) return result;
    for (const auto& name : *names) result.imports.emplace_back(name, modules.at(name).file);
    return result;
}

ProjectSource Project::link(const fs::path& target, const SourceFile* buffer) const {
    const auto focus = fs::weakly_canonical(target);
    if (!inside(root, focus) || focus.extension() != ".bang")
        throw std::runtime_error("project source file must be a .bang file inside the project");
    const bool executable = focus == entry || std::ranges::find(tests, focus) != tests.end();
    SourceGraph graph(root, [&](const auto& path) {
        if (buffer && buffer->path == path) return *buffer;
        auto locked = pinned_sources.find(path);
        return SourceFile{path, locked != pinned_sources.end() ? locked->second : read_source(path)};
    }, [&](const auto& path) {
        auto names = source_namespace(path);
        if (buffer && buffer->path == path) names.pinned_imports.reset();
        return names;
    });
    graph.visit(focus);
    return graph.render(executable);
}
}
