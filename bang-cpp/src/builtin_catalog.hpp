#pragma once
#include "builtin_specs.hpp"
#include "json.hpp"
#include <utility>

namespace bang {
// The frontend, bytecode validator and runtime share the generated schema.
// Decode it once. Calling a builtin only reads its immutable signature.
inline const Json& builtin_schema() {
    static const Json schema = Json::parse(builtin_specs_json);
    return schema;
}
inline const Json& builtin_binding_schema() {
    static const Json bindings = [] {
        Json schema = builtin_schema();
        for (auto& [name, row] : schema.object()) {
            row.object().erase("outside_edits");
            row.object().erase("result");
            row.object().erase("standard");
        }
        return schema;
    }();
    return bindings;
}
struct BuiltinSignature {
    std::vector<std::string> parameters, options, required, booleans, callbacks;
    std::vector<std::pair<std::string, std::string>> aliases;
    bool variadic, outside_edits, standard;
};
inline const auto& builtin_signatures() {
    static const auto catalog = [] {
        std::map<std::string, BuiltinSignature, std::less<>> result;
        auto strings = [](const Json& column) {
            std::vector<std::string> out;
            for (const auto& item : column.array()) out.push_back(item.string());
            return out;
        };
        for (const auto& [name, row] : builtin_schema().object()) {
            BuiltinSignature spec{strings(row.at("parameters")), strings(row.at("options")),
                strings(row.at("required")), strings(row.at("booleans")), strings(row.at("callbacks")),
                {}, row.at("variadic").boolean(), row.at("outside_edits").boolean(),
                row.at("standard").boolean()};
            for (const auto& alias : row.at("aliases").array())
                spec.aliases.emplace_back(alias[0].string(), alias[1].string());
            result.emplace(name, std::move(spec));
        }
        return result;
    }();
    return catalog;
}
}
