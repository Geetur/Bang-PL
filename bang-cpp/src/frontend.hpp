#pragma once
#include "runtime.hpp"

namespace bang {
struct SourceFailure : Failure {
    std::string category;
    int status;
    bool single_column;
    SourceFailure(std::string kind, std::string message, Span location,
                  int exit_status, bool single = false)
        : Failure(std::move(message), location), category(std::move(kind)),
          status(exit_status), single_column(single) {}
};
Json compile_source(std::string source, bool check = true,
                    std::ostream* tokens = nullptr, std::ostream* ast = nullptr);
std::string render_source_error(const std::string&, const SourceFailure&);
void save_bytecode(const Json&, const std::filesystem::path&);

struct SourceName {
    std::string name;
    Span span;
};

struct SourceImport {
    std::string path;
    Span path_span;
    SourceName alias;
};

struct SourceInterface {
    std::string body;
    std::vector<Span> implied_ends;
    std::vector<SourceImport> imports;
    std::vector<SourceName> exports;
    std::vector<SourceName> bindings;
};

namespace front {
bool module_identifier(std::string_view text);
SourceInterface inspect_module(std::string source);
}
}
