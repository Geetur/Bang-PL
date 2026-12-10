#include "frontend_ast.hpp"
#include "unicode.hpp"
#include <cctype>

namespace bang::front {
    namespace {
        enum T {
            Plus = 1, Minus, Star, Slash, Assign, Not, UPlus, UMinus, LP, RP, LC, RC, LB, RB, Comma, Semi, Dot, PlusEq, MinusEq, StarEq, SlashEq, Eq, Ne, Lt, Le, Gt, Ge, Div, Pow, And, Or, None, Int, Float, Bool, String, Ident, If, Elif, Else, For, While, Break, Continue, Return, End, Fn, In, Data, Colon, FString, Edit, Error, Mod, ModEq
        };
        const std::unordered_map<std::string, int> symbols = {
        {"+", Plus},{"-", Minus},{"*", Star},{"/", Slash},{"%", Mod},{"=", Assign},{"!", Not}, {"(", LP},{")", RP},{"{", LC},{"}", RC},{"[", LB},{"]", RB},{",", Comma},{";", Semi},{":", Colon}, {"+=", PlusEq},{"-=", MinusEq},{"*=", StarEq},{"/=", SlashEq},{"%=", ModEq}, {"==", Eq},{"!=", Ne},{"<", Lt},{"<=", Le},{">", Gt},{">=", Ge}, {"//", Div},{"**", Pow},{"&&", And},{"||", Or} };
        const std::unordered_map<std::string, int> keywords = {
        {"if", If},{"elif", Elif},{"else", Else},{"for", For},{"while", While}, {"break", Break},{"continue", Continue},{"return", Return},{"end", End}, {"fn", Fn},{"in", In},{"data", Data},{"edit", Edit},{"error", Error}, {"true", Bool},{"false", Bool},{"none", None} };
        int closer(int t) {
            return t == LP?RP:t == LC?RC:t == LB?RB:0;
        }
        bool closing(int t) {
            return t == RP || t == RC || t == RB;
        }
        bool assignment(int t) {
            return t == Assign || t == PlusEq || t == MinusEq || t == StarEq || t == SlashEq || t == ModEq;
        }
        bool unary(int t) {
            return t == UPlus || t == UMinus || t == Not;
        }
        int precedence(int t) {
            switch (t) {
                case Or:return 2;
                case And:return 3;
                case Eq:case Ne:case In:return 4;
                case Lt:case Le:case Gt:case Ge:return 5;
                case Plus:case Minus:return 6;
                case Star:case Slash:case Div:case Mod:return 7;
                case Pow:return 8;
                case UPlus:case UMinus:case Not:return 9;
                case Dot:return 10;
                default:return 0;
            }
        }
        Kind literal_kind(int t) {
            switch (t) {
                case Int:return Kind::Integer;
                case Float:return Kind::Float;
                case Bool:return Kind::Boolean;
                case None:return Kind::None;
                case Error:return Kind::Error;
                default:return Kind::String;
            }
        }
        bool literal(int t) {
            return t == Int || t == Float || t == Bool || t == None || t == Error || t == String;
        }
        std::string op_text(int t, std::string fallback) {
            return t == UPlus?"+u":t == UMinus?"-u":fallback;
        }
        uint32_t codepoint(std::string_view s, size_t p) {
            auto c = uint8_t(s[p]);
            if (c<128)return c;
            size_t n = c<224?2:c<240?3:4;
            uint32_t cp = c&((1u<<(7-n))-1);
            for (size_t i = 1; i<n; ++i)cp = (cp<<6)|(uint8_t(s[p+i])&63);
            return cp;
        }
        struct Lexer {
            AST& ast;
            std::vector<Span> coordinates;
            explicit Lexer(AST& tree):ast(tree) {
                try {
                    validate_utf8(ast.source);
                } catch (const std::invalid_argument&) {
                    throw SourceFailure("LexerError", "source must be valid UTF-8",{1, 1, 1}, 1, true);
                }
                coordinates.resize(ast.source.size()+1);
                int line = 1, col = 1;
                for (size_t p = 0; p<ast.source.size(); ) {
                    size_t len = uint8_t(ast.source[p])<128?1:uint8_t(ast.source[p])<224?2:uint8_t(ast.source[p])<240?3:4;
                    for (size_t j = 0; j<len; ++j)coordinates[p+j] = {line, col, col+1};
                    if (ast.source[p] == '\n') {
                        ++line;
                        col = 1;
                    } else ++col;
                    p += len;
                }
                coordinates.back() = {line, col, col+1};
                auto nul = ast.source.find('\0');
                if (nul != std::string::npos)fail("NUL characters are not allowed in source", nul);
            }
            [[noreturn]] void fail(std::string msg, size_t pos)const {
            throw SourceFailure("LexerError", std::move(msg), coordinates.at(pos), 1, true);
            }
            Token token(int type, std::string text, size_t start, size_t end)const {
            Token t; t.type = type; t.text = std::move(text); t.offset = start; t.end = end; t.span = coordinates[start];
            t.span.end = coordinates[end].start; return t;
            }
            size_t advance(size_t p)const { auto c = uint8_t(ast.source[p]); return p+(c<128?1:c<224?2:c<240?3:4); }
            size_t field_end(size_t start, size_t stop, unsigned depth) {
                std::vector<char> opens;
                size_t p = start;
                while (p<stop) {
                    char c = ast.source[p];
                    if (c == '\r' || c == '\n')fail("newline in string literal", start-1);
                    if (c == '#')fail("comments are not allowed in interpolation fields", p);
                    if (c == '\\')fail("backslash outside a string in interpolation field", p);
                    if (c == '"') {
                        p = read_string(p, stop, false, depth+1).end;
                        continue;
                    }
                    if (unicode_alpha(codepoint(ast.source, p)) || c == '_') {
                        size_t end = advance(p);
                        while (end<stop && (unicode_alnum(codepoint(ast.source, end)) || ast.source[end] == '_'))end = advance(end);
                        if (end-p == 1 && c == 'f' && end<stop && ast.source[end] == '"')p = read_string(p, stop, true, depth+1).end;
                        else p = end;
                        continue;
                    }
                    if (c == '(' || c == '[' || c == '{')opens.push_back(c == '('?')':c == '['?']':'}');
                    else if (c == ')' || c == ']' || c == '}') {
                        if (opens.empty()) {
                            if (c == '}')return p;
                            fail("mismatched interpolation delimiter", p);
                        }
                        if (opens.back() != c)fail("mismatched interpolation delimiter", p);
                        opens.pop_back();
                    }
                    p = advance(p);
                }
                fail("unterminated interpolation field", start-1);
            }
            Token read_string(size_t start, size_t stop, bool formatted, unsigned depth = 0) {
                if (depth >= 64)fail("string nesting exceeds the limit", start);
                size_t p = start+(formatted?2:1);
                std::string value;
                Token out;
                out.type = formatted?FString:String;
                while (p<stop) {
                    char c = ast.source[p];
                    if (c == '\r' || c == '\n')fail("newline in string literal", start);
                    if (c == '"') {
                        out.text = value;
                        out.offset = start;
                        out.end = p+1;
                        out.span = coordinates[start];
                        out.span.end = coordinates[p+1].start;
                        if (formatted && !value.empty())out.parts.push_back({false, std::move(value), 0, 0});
                        return out;
                    }
                    if (c == '\\') {
                        if (p+1 == stop)fail("unterminated string literal", start);
                        char next = ast.source[p+1];
                        if (next == '\n' || next == '\r')fail("newline in string literal", start);
                        switch (next) {
                            case 'n':value += '\n';
                            break;
                            case 'r':value += '\r';
                            break;
                            case 't':value += '\t';
                            break;
                            case 'b':value += '\b';
                            break;
                            case 'f':value += '\f';
                            break;
                            case 'v':value += '\v';
                            break;
                            case '"':case '\'':case '\\':value += next;
                            break;
                            default:fail("unknown escape sequence "+py_quote(ast.source.substr(p, advance(p+1)-p))+"; use '\\\\' for a literal backslash", p);
                        }
                        p += 2;
                        continue;
                    }
                    if (formatted && c == '{') {
                        if (p+1<stop && ast.source[p+1] == '{') {
                            value += '{';
                            p += 2;
                            continue;
                        }
                        if (!value.empty()) {
                            out.parts.push_back({false, std::move(value), 0, 0});
                            value.clear();
                        }
                        size_t end = field_end(p+1, stop, depth);
                        bool content = false;
                        for (size_t i = p+1; i<end; i = advance(i))if (!unicode_space(codepoint(ast.source, i))) {
                            content = true;
                            break;
                        }
                        if (!content)fail("empty interpolation field", p);
                        out.parts.push_back({true,{}, p+1, end});
                        p = end+1;
                        continue;
                    }
                    if (formatted && c == '}') {
                        if (p+1<stop && ast.source[p+1] == '}') {
                            value += '}';
                            p += 2;
                            continue;
                        }
                        fail("single '}' in interpolated string; use '}}' for a literal brace", p);
                    }
                    auto end = advance(p);
                    value.append(ast.source, p, end-p);
                    p = end;
                }
                fail("unterminated string literal", start);
            }
            std::vector<Token> lex(size_t start, size_t stop) {
                std::vector<Token> tokens;
                size_t p = start;
                while (p<stop) {
                    char c = ast.source[p];
                    if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
                        ++p;
                        continue;
                    }
                    if (c == '#') {
                        auto end = ast.source.find('\n', p+1);
                        p = end == std::string::npos?stop:std::min(stop, end);
                        continue;
                    }
                    if (c == 'f' && p+1<stop && ast.source[p+1] == '"') {
                        auto t = read_string(p, stop, true);
                        p = t.end;
                        tokens.push_back(std::move(t));
                        continue;
                    }
                    if (unicode_alpha(codepoint(ast.source, p)) || c == '_') {
                        size_t begin = p;
                        p = advance(p);
                        while (p<stop && (unicode_alnum(codepoint(ast.source, p)) || ast.source[p] == '_'))p = advance(p);
                        auto text = ast.source.substr(begin, p-begin);
                        auto k = keywords.find(text);
                        int type = k == keywords.end()?Ident:k->second;
                        tokens.push_back(token(type, std::move(text), begin, p));
                        continue;
                    }
                    if ((c >= '0' && c <= '9') || c == '.') {
                        size_t begin = p;
                        bool dot = false;
                        do{if (ast.source[p] == '.') {
                            if (dot)fail("too many decimals in float", p);
                            dot = true;
                        }
                        ++p; }
                        while (p<stop && ((ast.source[p] >= '0' && ast.source[p] <= '9') || ast.source[p] == '.'));
                        tokens.push_back(token(dot?(p == begin+1 && c == '.'?Dot:Float):Int, ast.source.substr(begin, p-begin), begin, p));
                        continue;
                    }
                    if (c == '"') {
                        auto t = read_string(p, stop, false);
                        p = t.end;
                        tokens.push_back(std::move(t));
                        continue;
                    }
                    auto two = symbols.find(ast.source.substr(p, std::min(size_t(2), stop-p)));
                    if (two != symbols.end()) {
                        size_t n = two->first.size();
                        tokens.push_back(token(two->second, two->first, p, p+n));
                        p += n;
                        continue;
                    }
                    auto one = symbols.find(std::string(1, c));
                    if (one != symbols.end()) {
                        tokens.push_back(token(one->second, one->first, p, p+1));
                        ++p;
                        continue;
                    }
                    fail("Token not recognized", p);
                }
                return tokens;
            }
        };
        using Tokens = std::span<const Token>;
        struct Parser {
            AST& ast;
            Lexer lexer;
            std::vector<Token> all;
            unsigned depth = 0;
            explicit Parser(AST& tree):ast(tree), lexer(ast), all(lexer.lex(0, ast.source.size())){}
            [[noreturn]] void fail(std::string message, const Token& t)const {fail(std::move(message), t.span); }
            [[noreturn]] void fail(std::string message, Span s)const {throw SourceFailure("ParserError", std::move(message), s, 2); }
            Token anchor()const{return all.empty()?Token{}:all.back(); }
            Node* node(Kind k, const Token& t) {
                return ast.make(k, t.span);
            }
            Node* box(Node* n, Span pos = {0, 0, 0}) {
                auto*b = ast.make(Kind::Expression, pos);
                b->a = n;
                return b;
            }
            Span span(Tokens ts)const{Span s = ts.front().span; for (auto&t:ts) {
                if (t.span.row != s.row)break;
                s.end = std::max(s.end, t.span.end);
            }
            return s; }
            std::pair<std::vector<Tokens>, size_t> pieces(Tokens ts, bool allow_empty) {
                std::vector<Tokens> result;
                std::vector<int> opens;
                size_t start = 1;
                for (size_t p = 1; p<ts.size(); ++p) {
                    int t = ts[p].type;
                    // Match the reference splitter: parentheses are handled by the
                    // expression stack; brace/bracket levels protect list separators.
                    if (t == LB || t == LC)opens.push_back(t);
                    else if (t == RB || t == RC) {
                        if (!opens.empty()) {
                            if (closer(opens.back()) != t)fail("mismatched brackets", ts[p]);
                            opens.pop_back();
                        }
                        else {
                            if (t != RC)fail("mismatched brackets", ts[p]);
                            if (p>start)result.push_back(ts.subspan(start, p-start));
                            return {result, p};
                        }
                    } else if (t == Comma && opens.empty()) {
                        if (p == start) {
                            if (!allow_empty)fail("empty parameter declaration", ts[p]);
                        }
                        else result.push_back(ts.subspan(start, p-start));
                        start = p+1;
                    }
                }
                fail("unterminated argument list", ts.front());
            }
            std::pair<Node*, size_t> signature(Tokens ts, bool anonymous) {
                size_t p = anonymous?1:2;
                if (!anonymous && (ts.size()<2 || ts[1].type != Ident))fail("expected a function name", ts.front());
                const std::string message = "expected a function signature with an argument-array name or {parameters}";
                if (p >= ts.size())fail(message, ts.front());
                auto*n = node(Kind::Function, ts.front());
                if (!anonymous)n->text = ts[1].text;
                if (ts[p].type == Ident)n->variadic = ts[p++].text;
                if (p<ts.size() && ts[p].type == LC) {
                    auto[list, end] = pieces(ts.subspan(p), false);
                    p += end+1;
                    n->declared = true;
                    std::unordered_set<std::string>seen;
                    if (!n->variadic.empty())seen.insert(n->variadic);
                    bool optional = false;
                    for (auto part:list) {
                        auto&t = part.front();
                        if (t.type != Ident)fail("parameter names must be identifiers", t);
                        if (!seen.insert(t.text).second)fail("duplicate parameter '"+t.text+"'", t);
                        Node*value = nullptr;
                        if (part.size() == 1) {
                            if (optional)fail("required parameters must precede defaults", t);
                        }
                        else if (part.size() >= 3 && part[1].type == Assign) {
                            value = expression(part.subspan(2));
                            optional = true;
                        }
                        else fail("expected a parameter name or name = expression", t);
                        n->params.push_back({t.text, value, t.span});
                    }
                } else if (n->variadic.empty())fail(message, ts.front());
                return {n, p};
            }
            Node* short_return(Tokens ts, size_t p) {
                if (p >= ts.size() || ts[p].type != Return)fail("short functions require 'return' before the body expression", p<ts.size()?ts[p]:ts.back());
                if (p+1 == ts.size())fail("short function requires a return expression", ts[p]);
                auto*n = node(Kind::Return, ts[p]);
                n->a = expression(ts.subspan(p+1));
                return n;
            }
            std::pair<Node*, size_t> array(Tokens ts) {
                auto*n = node(Kind::Array, ts.front());
                std::vector<int>opens;
                size_t start = 1;
                for (size_t p = 1; p<ts.size(); ++p) {
                    int t = ts[p].type;
                    if (t == LB || t == LC)opens.push_back(t);
                    else if (t == RB || t == RC) {
                        if (opens.empty()) {
                            if (t != closer(ts.front().type))fail("mismatched brackets", ts[p]);
                            if (p>start)n->items.push_back(expression(ts.subspan(start, p-start)));
                            return {n, p};
                        }
                        if (closer(opens.back()) != t)fail("mismatched brackets", ts[p]);
                        opens.pop_back();
                    } else if (t == Comma && opens.empty()) {
                        if (p>start)n->items.push_back(expression(ts.subspan(start, p-start)));
                        start = p+1;
                    }
                }
                fail("Unterminated "+ts.front().text, ts.front());
            }
            std::vector<Node*> selectors(Tokens ts, const Token& bracket) {
                if (ts.empty())fail("expected an expression", anchor());
                std::vector<size_t>commas, colons;
                std::vector<int>opens;
                for (size_t p = 0; p<ts.size(); ++p) {
                    int t = ts[p].type;
                    if (closer(t))opens.push_back(t);
                    else if (closing(t))opens.pop_back();
                    else if (opens.empty()) {
                        if (t == Comma)commas.push_back(p);
                        else if (t == Colon)colons.push_back(p);
                    }
                }
                auto located = [&](Tokens part) {
                    auto*n = expression(part);
                    n->span = span(part);
                    return n;
                };
                std::vector<Node*>out;
                if (!commas.empty()) {
                    if (!colons.empty())fail("comma indexing accepts ordinary indexes only; put slices in separate brackets", ts[colons.front()]);
                    commas.push_back(ts.size());
                    size_t start = 0;
                    for (size_t stop:commas) {
                        if (start == stop) {
                            if (stop == ts.size() && !out.empty())break;
                            fail("expected an index between commas", ts[stop]);
                        }
                        out.push_back(located(ts.subspan(start, stop-start)));
                        start = stop+1;
                    }
                    return out;
                }
                if (colons.empty()) {
                    out.push_back(located(ts));
                    return out;
                }
                if (colons.size()>2)fail("a slice allows at most two ':' separators", ts[colons[2]]);
                auto*n = node(Kind::Slice, bracket);
                colons.push_back(ts.size());
                size_t start = 0;
                for (size_t stop:colons) {
                    n->items.push_back(start<stop?located(ts.subspan(start, stop-start)):nullptr);
                    start = stop+1;
                }
                n->items.resize(3, nullptr);
                out.push_back(box(n, span(ts)));
                return out;
            }
            Node* expression(Tokens ts) {
                if (++depth>64) {
                    --depth;
                    fail("expression nesting exceeds the limit of 64", ts.empty()?anchor():ts.front());
                }
                struct Leave {
                    unsigned&d;
                    ~Leave() {
                        --d;
                    }
                }
                leave {
                    depth
                };
                if (ts.empty())fail("expected an expression", anchor());
                std::vector<Node*>out;
                std::vector<Token>ops;
                bool expect = true;
                auto apply = [&]() {
                    auto op = ops.back();
                    ops.pop_back();
                    size_t arity = unary(op.type)?1:2;
                    if (out.size()<arity)fail("operator is missing an operand", op);
                    auto*r = out.back();
                    out.pop_back();
                    if (arity == 1) {
                        auto*n = node(Kind::Unary, op);
                        n->op = op_text(op.type, op.text);
                        n->a = r;
                        out.push_back(n);
                    }
                    else {
                        auto*l = out.back();
                        out.pop_back();
                        if (op.type == Dot) {
                            if (r->kind != Kind::Identifier)fail("member access must be an identifier", op);
                            if (l->kind != Kind::Field) {
                                auto*n = node(Kind::Field, op);
                                n->a = l;
                                l = n;
                            }
                            l->labels.push_back(r->text);
                            l->locations.push_back(r->span);
                            out.push_back(l);
                        } else {
                            auto*n = node(Kind::Binary, op);
                            n->op = op.text;
                            n->a = l;
                            n->b = r;
                            out.push_back(n);
                        }
                    }
                };
                auto fields = [&]() {
                    while (!ops.empty() && ops.back().type == Dot)apply();
                };
                for (size_t p = 0; p<ts.size(); ++p) {
                    auto t = ts[p];
                    int k = t.type;
                    if ((k == Edit || k == Error) && p && ts[p-1].type == Dot)k = Ident;
                    if (expect && (k == Plus || k == Minus || k == Not))k = k == Plus?UPlus:k == Minus?UMinus:Not;
                    t.type = k;
                    if (expect && k == FString) {
                        auto*n = node(Kind::Interpolation, t);
                        for (auto&part:t.parts) {
                            if (part.field) {
                                auto tokens = lexer.lex(part.start, part.end);
                                if (tokens.empty())fail("empty interpolation field", t);
                                n->items.push_back(expression(tokens));
                                n->labels.emplace_back();
                            } else {
                                n->items.push_back(nullptr);
                                n->labels.push_back(part.text);
                            }
                        }
                        out.push_back(n);
                        expect = false;
                        continue;
                    }
                    if (expect && k == Fn) {
                        auto[n, start] = signature(ts.subspan(p), true);
                        size_t end = std::min(p+start+1, ts.size());
                        std::vector<int>opens;
                        for (; end<ts.size(); ++end) {
                            int q = ts[end].type;
                            if (opens.empty() && (closing(q) || q == Comma))break;
                            if (closer(q))opens.push_back(q);
                            else if (closing(q)) {
                                if (opens.empty() || closer(opens.back()) != q)fail("mismatched function-body delimiter", ts[end]);
                                opens.pop_back();
                            }
                        }
                        n->body.push_back(short_return(ts.subspan(p, end-p), start));
                        n->closed = true;
                        out.push_back(n);
                        p = end-1;
                        expect = false;
                        continue;
                    }
                    if (assignment(k))fail("assignment is only allowed as a statement", t);
                    bool can_start = literal(k) || k == Ident || k == LB || k == LP || unary(k);
                    bool can_follow = (precedence(k) && !unary(k)) || k == RP || k == RB || k == LB || k == LC || k == RC;
                    if (!can_start && !can_follow)fail("token not allowed in expressions", t);
                    if (k == RB || k == RC)fail("Mismatched grouping", t);
                    bool was_expect = expect;
                    if (expect) {
                        if (!can_start)fail("Token not allowed to follow to follow operator or start expression", t);
                        if (k != LB && k != LP && !unary(k))expect = false;
                    }
                    else {
                        if (!can_follow)fail("Token not allowed to follow operand", t);
                        if (k != LB && k != RP)expect = true;
                    }
                    if (literal(k)) {
                        auto*n = node(literal_kind(k), t);
                        n->text = t.text;
                        if (k == Int && t.text.size()>4300)fail("numeric literal is invalid or too large", t);
                        if (k == Float) {
                            char*end = nullptr;
                            double d = std::strtod(t.text.c_str(), &end);
                            if (!std::isfinite(d) || end != t.text.c_str()+t.text.size())fail("numeric literal is invalid or too large", t);
                        }
                        out.push_back(n);
                    }
                    else if (k == Ident) {
                        auto*n = node(Kind::Identifier, t);
                        n->text = t.text;
                        out.push_back(n);
                    }
                    else if (k == LB) {
                        if (was_expect) {
                            auto[n, end] = array(ts.subspan(p));
                            out.push_back(n);
                            p += end;
                        }
                        else {
                            fields();
                            auto*base = out.back();
                            out.pop_back();
                            if (base->kind == Kind::Integer || base->kind == Kind::Float || base->kind == Kind::Boolean || base->kind == Kind::None || base->kind == Kind::Error) {
                                std::string repr = base->kind == Kind::Integer?"IntegerLiteral("+base->text+")":base->kind == Kind::Float?"FloatLiteral("+base->text+")":base->kind == Kind::Boolean?"BooleanLiteral("+std::string(base->text == "true"?"True":"False")+")":base->text;
                                fail("Can't index into "+repr, base->span);
                            }
                            size_t end = p+1;
                            int nesting = 1;
                            for (; end<ts.size(); ++end) {
                                if (ts[end].type == LB)++nesting;
                                else if (ts[end].type == RB && !--nesting)break;
                            }
                            if (end == ts.size())fail("Mismatched brackets", base->span);
                            auto indexes = selectors(ts.subspan(p+1, end-p-1), t);
                            if (base->kind != Kind::Index) {
                                auto*n = node(Kind::Index, t);
                                n->a = base;
                                base = n;
                            }
                            base->items.insert(base->items.end(), indexes.begin(), indexes.end());
                            out.push_back(base);
                            p = end;
                        }
                        expect = false;
                    } else if (k == LC) {
                        fields();
                        if (out.empty())fail("function call syntax is name{arguments}", t);
                        auto*callee = out.back();
                        out.pop_back();
                        if (callee->kind == Kind::Array)fail("function call syntax is name{arguments}", callee->span);
                        auto[list, end] = pieces(ts.subspan(p), true);
                        auto*n = ast.make(Kind::Call, callee->span);
                        n->a = callee;
                        bool named = false;
                        std::unordered_set<std::string>seen;
                        for (auto part:list) {
                            std::string label;
                            size_t start = 0;
                            if (part.size() >= 2 && (part[0].type == Ident || part[0].type == End) && part[1].type == Assign) {
                                label = part[0].text;
                                if (!seen.insert(label).second)fail("duplicate named argument '"+label+"'", part[0]);
                                named = true;
                                start = 2;
                            } else if (named)fail("positional arguments must precede named arguments", part[0]);
                            n->items.push_back(expression(part.subspan(start)));
                            n->labels.push_back(label);
                        }
                        if (!named)n->labels.clear();
                        out.push_back(n);
                        p += end;
                        expect = false;
                    } else if (precedence(k)) {
                        bool right = unary(k) || k == Pow;
                        while (!ops.empty() && precedence(ops.back().type) && ((!right && precedence(k) <= precedence(ops.back().type)) || (right && precedence(k)<precedence(ops.back().type))))apply();
                        ops.push_back(t);
                    } else if (k == LP)ops.push_back(t);
                    else if (k == RP) {
                        while (!ops.empty() && ops.back().type != LP)apply();
                        if (ops.empty())fail("Mismatched grouping", t);
                        ops.pop_back();
                    }
                }
                if (expect)fail("expected an operand after this token", ts.back());
                while (!ops.empty()) {
                    if (ops.back().type == LP || ops.back().type == RP)fail("Mismatched grouping", ops.back());
                    if (out.empty())fail("operator has no operand to bind to", ops.back());
                    apply();
                }
                if (out.size() != 1)fail("expected exactly one expression", ts.back());
                return box(out.back());
            }
            void validate(Node* target, const Token& token) {
                std::vector<Node*>pending{target};
                while (!pending.empty()) {
                    auto*n = unbox(pending.back());
                    pending.pop_back();
                    if (n->kind != Kind::Identifier && n->kind != Kind::Index && n->kind != Kind::Field && n->kind != Kind::Array)fail("invalid assignment target", token);
                    if (n->kind == Kind::Array)pending.insert(pending.end(), n->items.begin(), n->items.end());
                }
            }
            Node* edit(Tokens ts, Node* target = nullptr, std::string op = {}, bool ret = false) {
                if (ts.size() == 1)fail("edit requires at least one target", ts.front());
                auto*n = node(Kind::Edit, ts.front());
                n->a = target;
                n->op = std::move(op);
                n->return_edit = ret;
                size_t start = 1;
                int level = 0;
                for (size_t p = 1; p <= ts.size(); ++p) {
                    int k = p == ts.size()?Comma:ts[p].type;
                    if (closer(k))++level;
                    else if (closing(k))--level;
                    if (k == Comma && !level) {
                        if (p == start)fail("edit target list contains an empty target", ts.front());
                        auto*r = expression(ts.subspan(start, p-start));
                        r->span = span(ts.subspan(start, p-start));
                        n->items.push_back(r);
                        start = p+1;
                    }
                }
                return n;
            }
            Node* statement(Tokens ts) {
                auto&t = ts.front();
                int k = t.type;
                if (k == Edit)return edit(ts);
                if (k == Return && ts.size()>1 && ts[1].type == Edit)return edit(ts.subspan(1), nullptr,{}, true);
                if (k == If || k == Elif || k == While) {
                    if (ts.size()<2)fail(k == While?"while loop syntax is '[while][some expression]'":"if statement syntax is '[if][some expression]'", t);
                    auto*n = node(k == If?Kind::If:k == Elif?Kind::Elif:Kind::While, t);
                    n->a = expression(ts.subspan(1));
                    return n;
                }
                if (k == Else) {
                    if (ts.size() != 1)fail("else must appear alone in its statement", t);
                    return node(Kind::Else, t);
                }
                if (k == For) {
                    const std::string message = "for loop syntax is 'for name expression' or 'for [targets] expression'";
                    if (ts.size()<3)fail(message, t);
                    Node*target = nullptr;
                    size_t start = 2;
                    if (ts[1].type == Ident) {
                        target = node(Kind::Identifier, ts[1]);
                        target->text = ts[1].text;
                    } else if (ts[1].type == LB) {
                        auto[n, end] = array(ts.subspan(1));
                        target = n;
                        start = end+2;
                        validate(target, ts[1]);
                    } else fail(message, ts[1]);
                    if (start == ts.size())fail("for loop requires an iterable expression", ts.back());
                    auto*n = node(Kind::For, ts[1]);
                    n->a = target;
                    n->b = expression(ts.subspan(start));
                    return n;
                }
                if (k == End || k == Break || k == Continue) {
                    if (ts.size() != 1)fail(t.text+" token must exist solely                 (no other tokens allowed to exist on same line)", t);
                    return node(k == End?Kind::End:k == Break?Kind::Break:Kind::Continue, t);
                }
                if (k == Fn) {
                    auto[n, end] = signature(ts, false);
                    if (end != ts.size()) {
                        n->body.push_back(short_return(ts, end));
                        n->closed = true;
                    }
                    return n;
                }
                if (k == Data) {
                    if (ts.size() <= 2)fail("dataclass definition syntax is                 [data keyword][dataclass name][list of field names]", t);
                    if (ts[1].type != Ident)fail("dataclass name must be an identifier", t);
                    std::vector<Token>fields(ts.begin()+2, ts.end());
                    for (auto&f:fields)if (f.type == Edit || f.type == Error)f.type = Ident;
                    auto*list = unbox(expression(fields));
                    if (list->kind != Kind::Array)fail("list of field names must be a list of identifiers", t);
                    auto*n = node(Kind::Data, t);
                    n->text = ts[1].text;
                    for (auto*f:list->items) {
                        f = unbox(f);
                        if (f->kind != Kind::Identifier)fail("list of field names must be a list of identifiers", t);
                        n->labels.push_back(f->text);
                    }
                    return n;
                }
                if (k == Return) {
                    if (ts.size() == 1)fail("Return statement syntax is [return][expression]", t);
                    auto*n = node(Kind::Return, t);
                    n->a = expression(ts.subspan(1));
                    return n;
                }
                size_t assign = ts.size();
                int level = 0;
                for (size_t p = 0; p<ts.size(); ++p) {
                    if (closer(ts[p].type))++level;
                    else if (closing(ts[p].type))--level;
                    else if (!level && assignment(ts[p].type)) {
                        if (assign != ts.size())fail("chained assignment is not supported", ts[p]);
                        assign = p;
                    }
                }
                if (assign != ts.size()) {
                    if (!assign || assign+1 == ts.size())fail("assignment requires a target and a value", ts[assign]);
                    auto*left = unbox(expression(ts.first(assign)));
                    if (assign+1<ts.size() && ts[assign+1].type == Edit) {
                        validate(left, ts[assign]);
                        return edit(ts.subspan(assign+1), left, ts[assign].text);
                    }
                    if (left->kind != Kind::Identifier && left->kind != Kind::Index && left->kind != Kind::Field && left->kind != Kind::Array)fail("assignment statement syntax is [identifier][=][expression]", ts[assign]);
                    validate(left, ts[assign]);
                    auto*n = node(Kind::Assignment, ts[assign]);
                    n->a = left;
                    n->op = ts[assign].text;
                    n->b = expression(ts.subspan(assign+1));
                    return n;
                }
                return expression(ts);
            }
            static bool module_clause(Tokens line) {
                if (line.size() < 2 || line[0].type != Ident) return false;
                if (line[0].text == "export") return line[1].type == Ident;
                return line[0].text == "import" &&
                    (line[1].type == String || line[1].type == FString || line[1].type == Ident);
            }

            void read_module_clause(Tokens line, SourceInterface& unit) {
                if (line[0].text == "import") {
                    if (line[1].type != String) fail("import expects a quoted .bang path", line[1]);
                    SourceName alias{"", line[1].span};
                    if (line.size() != 2) {
                        if (line.size() != 4 || line[2].type != Ident || line[2].text != "as" ||
                            line[3].type != Ident)
                            fail("expected 'as name' after the import path", line[2]);
                        alias = {line[3].text, line[3].span};
                    }
                    unit.imports.push_back({line[1].text, line[1].span, std::move(alias)});
                    return;
                }
                for (size_t i = 1; i < line.size(); ++i) {
                    if (i % 2 == 0) {
                        if (line[i].type != Comma) fail("expected ',' between exported names", line[i]);
                    } else {
                        if (line[i].type != Ident) fail("export expects an identifier", line[i]);
                        unit.exports.push_back({line[i].text, line[i].span});
                    }
                }
                if (line.size() % 2 != 0) fail("expected a name after ','", line.back());
            }

            static std::string_view block_style(Tokens line) {
                if (line.size() < 2 || line[0].type != Ident || line[0].text != "use") return {};
                if (line[1].type == End) return "end";
                if (line[1].type == Ident && line[1].text == "indent") return "indent";
                return {};
            }

            static const char* block_name(Kind kind) {
                switch (kind) {
                    case Kind::If: return "if";
                    case Kind::For: return "for";
                    case Kind::While: return "while";
                    case Kind::Function: return "fn";
                    case Kind::Edit: return "edit";
                    default: return nullptr;
                }
            }

            std::string_view indentation_at(const Token& first) const {
                auto newline = first.offset ? ast.source.rfind('\n', first.offset - 1) : ast.source.npos;
                size_t start = newline == ast.source.npos ? 0 : newline + 1;
                size_t end = ast.source.find_first_not_of(" \t", start);
                return std::string_view(ast.source).substr(start, end - start);
            }

            std::vector<size_t> indentation_ends(const std::vector<Tokens>& lines,
                                                 const std::vector<Node*>& nodes) {
                struct Frame {
                    Kind kind;
                    std::string_view prefix;
                    Tokens header;
                    std::string_view body_prefix;
                };
                std::vector<Frame> blocks;
                std::vector<size_t> ends(lines.size() + 1, 0);
                auto missing_body = [&](const Frame& frame, const Token& location) {
                    const auto& header = frame.header.front();
                    std::string name = header.type == Elif || header.type == Else
                        ? header.text : block_name(frame.kind);
                    fail("expected an indented body after '" + name + "'", location);
                };
                for (size_t i = 0; i < lines.size(); ++i) {
                    auto line = lines[i];
                    const auto& first = line.front();
                    auto prefix = indentation_at(first);
                    auto* n = nodes[i];
                    bool branch = n && (n->kind == Kind::Elif || n->kind == Kind::Else);
                    if (!blocks.empty() && blocks.back().body_prefix.empty()) {
                        auto& frame = blocks.back();
                        if (first.span.row <= frame.header.back().span.row ||
                            prefix.size() <= frame.prefix.size() || !prefix.starts_with(frame.prefix))
                            missing_body(frame, first);
                        frame.body_prefix = prefix;
                    }
                    while (!blocks.empty()) {
                        auto& frame = blocks.back();
                        if ((branch && frame.kind == Kind::If && prefix == frame.prefix) ||
                            prefix.starts_with(frame.body_prefix)) break;
                        blocks.pop_back();
                        ++ends[i];
                    }
                    if (branch) {
                        if (blocks.empty() || blocks.back().kind != Kind::If || prefix != blocks.back().prefix)
                            fail("'" + first.text + "' must align with its 'if' in a 'use indent' file", first);
                        blocks.back().header = line;
                        blocks.back().body_prefix = {};
                        continue;
                    }
                    auto expected = blocks.empty() ? std::string_view{} : blocks.back().body_prefix;
                    if (prefix != expected)
                        fail(ends[i] ? "dedent does not match an enclosing indentation level" :
                            "unexpected indentation", first);
                    if (n && block_name(n->kind) && !n->closed)
                        blocks.push_back({n->kind, prefix, line, {}});
                }
                if (!blocks.empty() && blocks.back().body_prefix.empty())
                    missing_body(blocks.back(), blocks.back().header.front());
                ends.back() = blocks.size();
                return ends;
            }

            void parse(std::ostream* tokens, SourceInterface* unit = nullptr) {
                std::vector<Tokens>lines;
                std::vector<Token>opens;
                size_t start = 0;
                int last = 0;
                for (size_t p = 0; p<all.size(); ++p) {
                    auto&t = all[p];
                    if (t.span.row != last && opens.empty() && p>start) {
                        lines.emplace_back(all.data()+start, p-start);
                        start = p;
                    }
                    last = t.span.row;
                    if (t.type == Semi) {
                        if (!opens.empty())fail("';' is only allowed outside expression delimiters", t);
                        if (p>start)lines.emplace_back(all.data()+start, p-start);
                        start = p+1;
                        continue;
                    }
                    if (closer(t.type))opens.push_back(t);
                    else if (closing(t.type)) {
                        if (opens.empty())fail("unexpected closing delimiter "+py_quote(t.text), t);
                        if (closer(opens.back().type) != t.type) {
                            std::string expected = opens.back().type == LP?")":opens.back().type == LB?"]":"}";
                            fail("mismatched closing delimiter "+py_quote(t.text)+"; expected "+py_quote(expected)+" to close "+py_quote(opens.back().text)+" from line "+std::to_string(opens.back().span.row), t);
                        }
                        opens.pop_back();
                    }
                }
                if (!opens.empty()) {
                    auto&t = opens.back();
                    fail("unclosed delimiter "+py_quote(t.text)+"; expected "+py_quote(t.type == LP?")":t.type == LB?"]":"}"), t);
                }
                if (start<all.size())lines.emplace_back(all.data()+start, all.size()-start);
                Tokens directive;
                auto mode = lines.empty() ? std::string_view{} : block_style(lines.front());
                if (!mode.empty()) {
                    directive = lines.front();
                    const auto& first = directive.front();
                    if (directive.size() != 2 ||
                        size_t(first.span.start - 1) != indentation_at(first).size() ||
                        (lines.size() > 1 && lines[1].front().span.row == first.span.row))
                        fail("block style directive must be alone on its line", first);
                    lines.erase(lines.begin());
                }
                bool indent_mode = mode == "indent";
                if (tokens) {
                    Json::Array statements;
                    for (auto line:lines) {
                        Json::Array statement;
                        for (const auto& token:line) {
                            Json::Object entry{{"token", token.type},{"value", token.text}, {"span", Json::Array{token.span.row, token.span.start, token.span.end}}};
                            statement.emplace_back(std::move(entry));
                        }
                        statements.emplace_back(std::move(statement));
                    }
                    *tokens<<Json(std::move(statements)).dump()<<'\n';
                }
                std::vector<Node*>nodes;
                for (auto line : lines) {
                    const auto& first = line.front();
                    if (first.text == "use" && !block_style(line).empty())
                        fail("block style directive must be on the first code line", first);
                    if (indent_mode && first.type == End)
                        fail("unexpected 'end' in a 'use indent' file", first);
                    nodes.push_back(unit && module_clause(line) ? nullptr : statement(line));
                }
                auto ends = indent_mode ? indentation_ends(lines, nodes) : std::vector<size_t>{};
                struct Frame {
                    Node*owner;
                    std::vector<Node*>*body;
                };
                std::vector<Frame>stack;
                auto append = [&](Node*n) {
                    if (stack.empty())ast.roots.push_back(n);
                    else stack.back().body->push_back(n);
                };
                auto pop_block = [&] {
                    auto* owner = stack.back().owner;
                    stack.pop_back();
                    return owner;
                };
                auto close_implied = [&](size_t count, Span at) {
                    while (count) {
                        append(pop_block());
                        if (unit) unit->implied_ends.push_back(at);
                        --count;
                    }
                };
                size_t body_start = 0;
                auto blank_source = [&](Tokens line) {
                    size_t start_offset = line.front().offset, end_offset = line.back().end;
                    unit->body.append(ast.source, body_start, start_offset - body_start);
                    // Keep character columns stable when a Unicode path precedes a semicolon.
                    for (size_t p = start_offset; p < end_offset; p = lexer.advance(p))
                        unit->body += ' ';
                    body_start = end_offset;
                };
                if (unit && !directive.empty()) blank_source(directive);
                for (size_t i = 0; i < nodes.size(); ++i) {
                    auto line = lines[i];
                    if (indent_mode) close_implied(ends[i], line.front().span);
                    auto* n = nodes[i];
                    if (!n) {
                        if (!stack.empty()) fail(line.front().text + " is only valid at file scope", line.front());
                        read_module_clause(line, *unit);
                        blank_source(line);
                        continue;
                    }
                    Kind k = n->kind;
                    if (k == Kind::Elif || k == Kind::Else) {
                        std::string name = k == Kind::Else?"else":"elif";
                        if (stack.empty())fail("'"+name+"' has no matching open 'if'", n->span);
                        auto*owner = stack.back().owner;
                        if (owner->kind != Kind::If)fail("'"+name+"' requires the current open block to be 'if'; close the '"+std::string(block_name(owner->kind))+"' block first", n->span);
                        if (!owner->elses.empty())fail("else must be the last branch and may appear only once", n->span);
                        (k == Kind::Elif?owner->elifs:owner->elses).push_back(n);
                        stack.back().body = &n->body;
                        continue;
                    }
                    if (block_name(k)) {
                        if (k == Kind::Edit && n->return_edit && std::none_of(stack.begin(), stack.end(), [](auto&f) {
                            return f.owner->kind == Kind::Function;
                        }))fail("'return edit' is only valid inside a function", n->span);
                        if (stack.size() >= 64)fail("block nesting exceeds the limit of 64", n->span);
                        if (!n->closed) {
                            stack.push_back({n, &n->body});
                            continue;
                        }
                    }
                    if (k == Kind::End) {
                        if (stack.empty())fail("'end' has no matching open block", n->span);
                        n = pop_block();
                    }
                    else if (k == Kind::Return) {
                        Node*nearest = nullptr;
                        for (auto it = stack.rbegin(); it != stack.rend(); ++it)if (it->owner->kind == Kind::Function || it->owner->kind == Kind::Edit) {
                            nearest = it->owner;
                            break;
                        }
                        if (!nearest || nearest->kind != Kind::Function)fail(nearest?"'return' cannot leave an edit block":"'return' is only valid inside a function", n->span);
                    }
                    append(n);
                }
                if (indent_mode && ends.back())
                    close_implied(ends.back(), {lines.back().back().span.row + 1, 1, 2});
                if (!stack.empty())fail("missing 'end' for '"+std::string(block_name(stack.back().owner->kind))+"' block opened here", stack.back().owner->span);
                if (unit) unit->body.append(ast.source, body_start, ast.source.size() - body_start);
            }
        };
    }
    static AST parse_unit(std::string source, std::ostream* tokens, SourceInterface* unit = nullptr) {
        AST ast;
        for (size_t p = 0; p<source.size(); ++p) {
            if (source[p] == '\r') {
                ast.source += '\n';
                if (p+1<source.size() && source[p+1] == '\n')++p;
            } else ast.source += source[p];
        }
        Parser parser(ast);
        parser.parse(tokens, unit);
        return ast;
    }

    AST parse_source(std::string source, std::ostream* tokens) {
        return parse_unit(std::move(source), tokens);
    }

    bool module_identifier(std::string_view text) {
        if (text.empty() || keywords.contains(std::string(text))) return false;
        try { validate_utf8(text); }
        catch (const std::invalid_argument&) { return false; }
        for (size_t i = 0; i < text.size(); ) {
            const auto cp = codepoint(text, i);
            if (cp != '_' && !(i == 0 ? unicode_alpha(cp) : unicode_alnum(cp))) return false;
            i += cp < 128 ? 1 : cp < 2048 ? 2 : cp < 65536 ? 3 : 4;
        }
        return true;
    }

    SourceInterface inspect_module(std::string source) {
        SourceInterface unit;
        auto ast = parse_unit(std::move(source), nullptr, &unit);
        std::set<std::string> seen;
        auto binding = [&](const Node* node) {
            if (seen.insert(node->text).second) unit.bindings.push_back({node->text, node->span});
        };
        for (const auto* node : ast.roots) {
            if (node->kind == Kind::Data || (node->kind == Kind::Function && node->declared)) binding(node);
            else if ((node->kind == Kind::Assignment || node->kind == Kind::Edit) && node->a) {
                std::vector<Node*> pending{node->a};
                while (!pending.empty()) {
                    const auto* target = unbox(pending.back());
                    pending.pop_back();
                    if (target->kind == Kind::Identifier) binding(target);
                    else if (target->kind == Kind::Array)
                        pending.insert(pending.end(), target->items.rbegin(), target->items.rend());
                }
            }
        }
        return unit;
    }
}
