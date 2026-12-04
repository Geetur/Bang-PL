#include "frontend_ast.hpp"
#include <cstring>

namespace bang {
Json compile_source(std::string source, bool check, std::ostream* tokens, std::ostream* ast_output) {
    auto ast = front::parse_source(std::move(source), tokens);
    if (ast_output) {
        // A flat table preserves the structure of deep expression trees.
        std::unordered_map<const front::Node*, int> indexes;
        for (size_t i = 0; i < ast.arena.size(); ++i) indexes[ast.arena[i].get()] = int(i);
        auto id = [&](const front::Node* node) { return node ? indexes.at(node) : -1; };
        auto ids = [&](const std::vector<front::Node*>& nodes) {
            Json::Array result;
            for (auto* node : nodes) result.emplace_back(id(node));
            return result;
        };
        constexpr std::string_view kinds[]{"integer","float","string","boolean","none",
            "error","identifier","expression","binary","unary","array","slice","index","field",
            "call","interpolation","function","assignment","if","elif","else","for","while",
            "break","continue","return","end","data","edit"};
        Json::Array entries;
        for (auto& node : ast.arena) {
            Json::Array labels, params;
            for (auto& label : node->labels) labels.emplace_back(label);
            for (auto& p : node->params) params.emplace_back(Json::Array{p.name,id(p.value)});
            entries.emplace_back(Json::Object{
                {"kind",std::string(kinds[size_t(node->kind)])},{"text",node->text},{"operator",node->op},
                {"span",Json::Array{node->span.row,node->span.start,node->span.end}},
                {"left",id(node->a)},{"right",id(node->b)},{"items",ids(node->items)},
                {"body",ids(node->body)},{"elif",ids(node->elifs)},{"else",ids(node->elses)},
                {"labels",std::move(labels)},{"parameters",std::move(params)},
                {"variadic",node->variadic},{"return_edit",node->return_edit},
            });
        }
        *ast_output << Json(Json::Object{{"roots",ids(ast.roots)},{"nodes",std::move(entries)}}).dump() << '\n';
    }
    if (check) front::analyze(ast);
    return front::emit_module(ast);
}

std::string render_source_error(const std::string& text, const SourceFailure& error) {
    VM formatter;
    if (error.message != "source must be valid UTF-8") {
        formatter.module.source = text;
        if (!text.empty() && text.back() == '\0') formatter.module.source.pop_back();
    }
    std::string message = formatter.render(error);
    message.replace(1, 14, error.category);
    if (error.single_column) {
        size_t column_end = message.find(':');
        size_t range_start = message.rfind('-', column_end);
        if (range_start != std::string::npos) message.erase(range_start, column_end - range_start);
    }
    return message;
}

void save_bytecode(const Json& module, const std::filesystem::path& path) {
    auto content = module.dump();
    std::array<char, 16> header{};
    std::memcpy(header.data(), "BANGBC01", 8);
    for (unsigned i = 0; i < 8; ++i)
        header[8 + i] = static_cast<char>((uint64_t(content.size()) >> (8 * i)) & 255);
    std::ofstream output(path, std::ios::binary | std::ios::trunc);
    output.write(header.data(), static_cast<std::streamsize>(header.size()));
    output.write(content.data(), static_cast<std::streamsize>(content.size()));
    output.close();
    if (!output) throw std::runtime_error("cannot write bytecode module");
}
}
