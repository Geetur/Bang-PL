#pragma once
#include "frontend.hpp"

namespace bang::front {
enum class Kind { Integer, Float, String, Boolean, None, Error, Identifier,
    Expression, Binary, Unary, Array, Slice, Index, Field, Call, Interpolation,
    Function, Assignment, If, Elif, Else, For, While, Break, Continue, Return,
    End, Data, Edit };
struct Token {
    int type = 0;
    std::string text;
    Span span;
    size_t offset = 0, end = 0;
    struct Part { bool field; std::string text; size_t start = 0, end = 0; };
    std::vector<Part> parts;
};
struct Node {
    Kind kind;
    Span span;
    std::string text, op, variadic;
    Node *a = nullptr, *b = nullptr, *c = nullptr;
    std::vector<Node*> items, body, elifs, elses;
    std::vector<std::string> labels;
    std::vector<Span> locations;
    struct Parameter { std::string name; Node* value; Span span; };
    std::vector<Parameter> params;
    bool declared = false, return_edit = false, closed = false;
    explicit Node(Kind type, Span pos) : kind(type), span(pos) {}
};
struct AST {
    std::string source;
    std::vector<std::unique_ptr<Node>> arena;
    std::vector<Node*> roots;
    Node* make(Kind kind, Span span) {
        auto n = std::make_unique<Node>(kind, span);
        auto* result = n.get(); arena.push_back(std::move(n)); return result;
    }
};
inline Node* unbox(Node* n) { return n && n->kind == Kind::Expression ? n->a : n; }
AST parse_source(std::string, std::ostream* tokens);
Json emit_module(const AST&);
void analyze(const AST&);
}
