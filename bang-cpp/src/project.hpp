#pragma once

#include "frontend.hpp"

namespace bang {
struct SourceFile {
    std::filesystem::path path;
    std::string text;
};

struct LocatedSourceFailure : SourceFailure {
    SourceFile file;
    LocatedSourceFailure(SourceFile file, const SourceFailure& error)
        : SourceFailure(error), file(std::move(file)) {}
};

struct SourceNamespace {
    std::vector<std::pair<std::string, std::filesystem::path>> imports;
    std::optional<std::vector<std::string>> exports;
    std::optional<std::map<std::string, std::filesystem::path>> pinned_imports;
};

struct ProjectSource {
    struct Line {
        size_t file;
        int row;
    };

    std::string text;
    std::vector<SourceFile> files;
    std::vector<Line> lines;
    std::map<std::string, std::string> namespace_labels;

    Json compile(bool check = true, std::ostream* tokens = nullptr, std::ostream* ast = nullptr) const;
    std::pair<const SourceFile&, Span> locate(Span span) const;
};

std::string path_utf8(const std::filesystem::path& path);
std::string read_source(const std::filesystem::path& path);
std::string sha256(std::string_view bytes);
std::optional<ProjectSource> link_imports(const std::filesystem::path& file, std::string_view text,
    const std::filesystem::path& import_root = {});

class Project {
    struct ModuleSource {
        std::filesystem::path file;
        std::vector<std::string> uses;
        std::vector<std::string> exports;
    };

    std::map<std::string, ModuleSource> modules;
    std::vector<std::string> uses;
    std::vector<std::string> dependencies;
    std::map<std::filesystem::path, std::string> pinned_sources;
    std::map<std::filesystem::path, std::map<std::string, std::filesystem::path>> pinned_imports;

    std::filesystem::path local_file(std::string_view name, bool source = true) const;
    std::vector<std::string> module_order(const std::vector<std::string>& roots) const;
    SourceNamespace source_namespace(const std::filesystem::path& file) const;
    Json locked_dependencies() const;

public:
    std::filesystem::path manifest;
    std::filesystem::path root;
    std::filesystem::path entry;
    std::vector<std::filesystem::path> tests;

    explicit Project(const std::filesystem::path& path, bool verify_lock = true);
    ProjectSource link(const std::filesystem::path& target, const SourceFile* buffer = nullptr) const;
    void write_lock() const;
};
}
