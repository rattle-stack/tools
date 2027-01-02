"""Read and compare Rattle function headers without running any source."""

from __future__ import annotations

import argparse
import json
import re
import sys
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from difflib import SequenceMatcher
from functools import cached_property
from pathlib import Path
from typing import NoReturn


class ContractError(ValueError):
    """The input falls outside the supported declaration syntax."""


@dataclass(frozen=True)
class Position:
    line: int
    column: int
    offset: int


@dataclass(frozen=True)
class Span:
    """Half-open range of Unicode code points in the original source."""

    start: Position
    end: Position


@dataclass(frozen=True)
class Parameter:
    name: str
    type: str


@dataclass(frozen=True)
class Signature:
    public: bool
    attributes: tuple[str, ...]
    parameters: tuple[Parameter, ...]
    return_type: str | None
    text: str = field(compare=False)
    span: Span = field(compare=False)


@dataclass(frozen=True)
class Clause:
    kind: str
    label: str | None
    expression: str = field(compare=False)
    text: str = field(compare=False)
    span: Span = field(compare=False)
    _tokens: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class CrateAttribute:
    name: str
    text: str = field(compare=False)
    span: Span = field(compare=False)


@dataclass(frozen=True)
class GhostImport:
    module: str
    names: tuple[str, ...]
    text: str = field(compare=False)
    span: Span = field(compare=False)


@dataclass(frozen=True)
class Function:
    name: str
    signature: Signature
    clauses: tuple[Clause, ...]
    stub: bool = field(compare=False)
    text: str = field(compare=False)
    span: Span = field(compare=False)
    crate_attributes: tuple[CrateAttribute, ...] = ()
    ghost_imports: tuple[GhostImport, ...] = ()

    def as_stub(self) -> str:
        """Include file-level contract context without changing the original header span."""
        prefix = [item.text for item in (*self.crate_attributes, *self.ghost_imports)]
        return "\n".join([*prefix, self.text + ";"])


@dataclass(frozen=True)
class Change:
    name: str
    kind: str
    fields: tuple[str, ...]
    before: Function | None
    after: Function | None


@dataclass(frozen=True)
class _Token:
    value: str
    start: int
    end: int


# Keep compound operators, identifiers and literals atomic. For example, a
# comment between two names must never collapse them into one identifier.
_TOKEN = re.compile(
    r"(?P<trivia>\s+|//[^\r\n]*)"
    r"|(?P<block>/\*)|\*/"
    r'|(?P<raw>r#*")'
    r'|"(?:[^"\\]|\\[\s\S])*"'
    r"|'(?:[^'\\\r\n]|\\u\{[0-9A-Fa-f_]+\}|\\x[0-9A-Fa-f]{2}|\\[^\r\n])'"
    r"|\w+|::|->|=>|==|!=|<=|>=|&&|\|\||\.\.=|\.\.|<<|>>|[^\s]"
)
_COMMENT = re.compile(r"/\*|\*/")
_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_PAIRS = {"(": ")", "{": "}", "[": "]"}
_KEYWORDS = {"fn", "pub", "use", "requires", "ensures", "ghost"}
_IMPORT_SCOPE = (
    "Ghost imports are compared by module and names. "
    "Ordinary use imports and imported definitions are not compared."
)
_BODY_SCOPE = (
    "Function bodies are not compared, including any closures or nested functions "
    "in them that have contracts."
)


class _Parser:
    def __init__(self, source: str, path: str):
        self.source = source
        self.path = path
        self.lines = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", source))]
        invalid = re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", source)
        if invalid:
            self.fail("unsupported control character", invalid.start())
        self.index = 0

    @cached_property
    def tokens(self) -> list[_Token]:
        """Run the selected reader only after its initialization has finished."""
        return list(self.lex())

    def position(self, offset: int) -> Position:
        line = bisect_right(self.lines, offset)
        return Position(line, offset - self.lines[line - 1] + 1, offset)

    def fail(self, message: str, offset: int | None = None) -> NoReturn:
        pos = self.position(self.current.start if offset is None else offset)
        raise ContractError(f"{self.path}:{pos.line}:{pos.column}: {message}")

    def lex(self) -> Iterator[_Token]:
        source = self.source
        i = 0
        while i < len(source):
            match = _TOKEN.match(source, i)
            assert match is not None
            value = match.group()
            end = match.end()
            if match.lastgroup == "block":
                depth = 1
                for marker in _COMMENT.finditer(source, end):
                    depth += 1 if marker.group() == "/*" else -1
                    if not depth:
                        end = marker.end()
                        break
                else:
                    self.fail("unclosed block comment", i)
            elif match.lastgroup == "raw":
                terminator = '"' + value[1:-1]
                close = source.find(terminator, end)
                if close < 0:
                    self.fail("unclosed raw string", i)
                end = close + len(terminator)
                yield _Token(source[i:end], i, end)
            elif value == "*/":
                self.fail("unexpected block comment terminator", i)
            elif value in {'"', "'"}:
                self.fail("unclosed or unsupported quoted literal", i)
            elif match.lastgroup != "trivia":
                yield _Token(value, i, end)
            i = end
        yield _Token("", i, i)

    @property
    def current(self) -> _Token:
        return self.tokens[self.index]

    def accept(self, value: str) -> bool:
        if self.current.value != value:
            return False
        self.index += 1
        return True

    def expect(self, value: str) -> None:
        if not self.accept(value):
            self.fail(f"expected {value!r}, found {self.current.value!r}")

    def name(self, context: str) -> str:
        value = self.current.value
        if not _NAME.fullmatch(value) or value in _KEYWORDS:
            self.fail(f"expected {context}, found {value!r}")
        self.index += 1
        return value

    def excerpt(self, start: int) -> tuple[str, Span]:
        end = self.tokens[self.index - 1].end
        return self.source[start:end], Span(self.position(start), self.position(end))

    def group(self) -> None:
        """Consume a balanced group without recursively interpreting its contents."""
        stack = [self.current]
        self.index += 1
        while stack:
            token = self.current
            if not token.value:
                self.fail(f"unclosed {stack[-1].value!r}", stack[-1].start)
            if token.value in _PAIRS:
                stack.append(token)
            elif token.value in _PAIRS.values():
                expected = _PAIRS[stack.pop().value]
                if token.value != expected:
                    self.fail(f"expected {expected!r}, found {token.value!r}")
            self.index += 1

    def use(self) -> None:
        self.name("import name")
        while self.accept("::"):
            if self.accept("{"):
                self.name("import name")
                while self.accept(",") and self.current.value != "}":
                    self.name("import name")
                self.expect("}")
                break
            self.name("import name")
        self.expect(";")

    def ghost_import(self, bound: set[str]) -> GhostImport:
        """Only accept an explicit list of names from one dotted module."""
        start = self.current.start
        self.expect("ghost")
        self.expect("{")
        self.expect("from")
        module = self.name("ghost module name")
        while self.accept("."):
            module += "." + self.name("ghost module name")
        self.expect("use")
        names = []
        while True:
            token = self.current
            name = self.name("ghost import name")
            if name in bound:
                self.fail(f"duplicate ghost import {name!r}", token.start)
            bound.add(name)
            names.append(name)
            if not self.accept(","):
                break
        self.expect("}")
        self.expect(";")
        return GhostImport(module, tuple(names), *self.excerpt(start))

    def type_name(self, depth: int = 0) -> str:
        if depth > 64:
            self.fail("type nesting exceeds 64 levels")
        if self.accept("("):
            items = []
            while self.current.value != ")":
                items.append(self.type_name(depth + 1))
                if not self.accept(","):
                    if len(items) == 1:
                        self.fail("expected ',' in single-element tuple type")
                    break
            self.expect(")")
            return "(" + ", ".join(items) + (",)" if len(items) == 1 else ")")
        name = self.name("type name")
        while self.accept("::"):
            name += "::" + self.name("type name")
        if name in {"MaybeNan", "core::num::MaybeNan"}:
            self.expect("<")
            if self.current.value not in {"f32", "f64"}:
                self.fail("expected f32 or f64 as the MaybeNan argument")
            name += f"<{self.current.value}>"
            self.index += 1
            self.expect(">")
        elif self.current.value == "<":
            self.fail(f"unsupported generic type {name!r}")
        return name

    def signature(self) -> tuple[str, Signature]:
        start = self.current.start
        attributes = []
        while self.accept("#"):
            self.expect("[")
            attributes.append(self.name("attribute name"))
            self.expect("]")
        public = self.accept("pub")
        self.expect("fn")
        name = self.name("function name")
        self.expect("(")
        parameters = []
        names = set()
        while self.current.value != ")":
            token = self.current
            param = self.name("parameter name")
            if param in names:
                self.fail(f"duplicate parameter {param!r}", token.start)
            names.add(param)
            self.expect(":")
            parameters.append(Parameter(param, self.type_name()))
            if not self.accept(","):
                break
        self.expect(")")
        result = self.type_name() if self.accept("->") else None
        return name, Signature(
            public, tuple(attributes), tuple(parameters), result, *self.excerpt(start)
        )

    def clause(self) -> Clause:
        keyword = self.current
        self.index += 1
        label = None if self.current.value == "{" else self.name("clause label or '{'")
        opening = self.current
        if opening.value != "{":
            self.fail(f"expected '{{' after {keyword.value} clause label")
        first = self.index + 1
        self.group()
        if first == self.index - 1:
            self.fail(f"empty {keyword.value} clause", opening.start)
        terms = tuple(t.value for t in self.tokens[first : self.index - 1])
        expr = self.source[opening.end : self.tokens[self.index - 1].start].strip()
        return Clause(keyword.value, label, expr, *self.excerpt(keyword.start), terms)

    def function(
        self, attributes: tuple[CrateAttribute, ...], imports: tuple[GhostImport, ...]
    ) -> Function:
        start = self.current.start
        name, signature = self.signature()
        clauses = []
        labels = set()
        while self.current.value in {"requires", "ensures"}:
            clause = self.clause()
            if clause.label:
                key = clause.kind, clause.label
                if key in labels:
                    self.fail(
                        f"duplicate {clause.kind} label {clause.label!r}", clause.span.start.offset
                    )
                labels.add(key)
            clauses.append(clause)
        text, span = self.excerpt(start)
        stub = self.accept(";")
        if not stub:
            if self.current.value != "{":
                self.fail("expected a clause, function body '{...}' or provider stub ';'")
            self.group()
        return Function(name, signature, tuple(clauses), stub, text, span, attributes, imports)

    def parse(self) -> tuple[Function, ...]:
        functions = {}
        attributes = ()
        imports = []
        bound = set()
        while self.current.value:
            if self.current.value == "#" and self.tokens[self.index + 1].value == "!":
                if self.index:
                    self.fail("crate attribute must be first and appear only once")
                start = self.current.start
                for token in ("#", "!", "[", "total", "]"):
                    self.expect(token)
                attributes = (CrateAttribute("total", *self.excerpt(start)),)
                continue
            if self.accept("use"):
                self.use()
                continue
            if self.current.value == "ghost":
                if functions:
                    self.fail("ghost imports must precede function declarations")
                imports.append(self.ghost_import(bound))
                continue
            if self.current.value not in {"#", "pub", "fn"}:
                self.fail(f"unsupported top-level item {self.current.value!r}")
            function = self.function(attributes, tuple(imports))
            if function.name in functions:
                self.fail(f"duplicate function {function.name!r}", function.span.start.offset)
            functions[function.name] = function
        if not functions:
            self.fail("expected at least one function declaration")
        return tuple(functions.values())


def parse(source: str, path: str = "<input>") -> tuple[Function, ...]:
    """Read a complete Rattle source file or semicolon-terminated provider stubs."""
    return _Parser(source, path).parse()


@dataclass(frozen=True)
class Declaration:
    """An item other than a function. Its tokens are compared, never interpreted."""

    name: str
    kind: str
    text: str = field(compare=False)
    span: Span = field(compare=False)
    _tokens: tuple[str, ...] = field(repr=False)


# Rust-side tokens. Byte and character literals come before lifetimes.
_FILE_TOKEN = re.compile(
    r"(?P<trivia>\s+|//[^\r\n]*)"
    r"|(?P<block>/\*)"
    r'|(?P<raw>(?:br|cr|r)#*")'
    r'|[bc]?"(?:[^"\\]|\\[\s\S])*"'
    r"|b?'(?:[^'\\\r\n]|\\u\{[0-9A-Fa-f_]+\}|\\x[0-9A-Fa-f]{2}|\\[^\r\n])'"
    r"|'\w+"
    r"|r#\w+|\w+|::|->|=>|==|!=|<=|>=|&&|\|\||\.\.=|\.\.|[^\s]"
)
# AnTT text has its own comments and strings, and primes are part of its names.
_ANTT_TOKEN = re.compile(
    r"(?P<trivia>\s+|--[^\r\n]*)"
    r"|(?P<block>\{-)"
    r'|"(?:[^"\\\r\n]|\\[^\r\n])*"'
    r"|«[^»\r\n]*»"
    r"|b'(?:[^'\\\r\n]|\\.)'(?=[\s(){}.;,@\"«»⦃⦄]|$)"
    r'|[(){};,@⦃⦄]|(?:(?!\{-)[^\s(){};,@"«»⦃⦄])+|[^\s]'
)
_ANTT_COMMENT = re.compile(r"\{-|-\}")
_CLAUSE_WORDS = {"always", "canceled", "panics_only_if", "spec", "total_if"}
_ITEM_WORDS = {
    "const", "enum", "extern", "fn", "ghost", "impl", "mod",
    "static", "struct", "trait", "type", "use",
}  # fmt: skip


class _FileParser(_Parser):
    """Outline a whole source file. Types stay opaque, and nothing is skipped silently."""

    def lex(self) -> Iterator[_Token]:
        source = self.source
        recent: list[str] = [""] * 4
        i = 0
        while i < len(source):
            if source[i] == "{" and self.opens_antt(recent):
                end = self.antt_end(i)
                yield _Token(source[i:end], i, end)
                recent = [*recent[1:], "{antt}"]
                i = end
                continue
            match = _FILE_TOKEN.match(source, i)
            assert match is not None
            value, end = match.group(), match.end()
            if match.lastgroup == "block":
                end = self.comment_end(_COMMENT, "/*", i, end)
            elif match.lastgroup == "raw":
                terminator = '"' + "#" * value.count("#")
                close = source.find(terminator, end)
                if close < 0:
                    self.fail("unclosed raw string", i)
                end = close + len(terminator)
            elif value == '"':
                self.fail("unclosed string", i)
            if match.lastgroup not in {"trivia", "block"}:
                yield _Token(source[i:end], i, end)
                recent = [*recent[1:], source[i:end]]
            i = end
        yield _Token("", i, i)

    @staticmethod
    def opens_antt(recent: list[str]) -> bool:
        """Follow the compiler's list of places where a brace starts AnTT text."""
        first, second, third, last = recent
        if last == "ghost" or (third == "ghost" and _NAME.fullmatch(last)):
            return True
        if last in {":", "="} and second == "ghost":
            return True
        if last.startswith('"') and third == "for":
            return True
        words = [last, third if _NAME.fullmatch(last) or last == "*" else ""]
        if _NAME.fullmatch(last) and third == "*":
            words.append(second)
        if {"requires", "ensures"}.intersection(words):
            return True
        # The other clause words are ordinary names elsewhere, as in `match spec {`.
        if not _NAME.fullmatch(last):
            return False
        before = third if last in _CLAUSE_WORDS else second
        word = last if last in _CLAUSE_WORDS else third
        return word in _CLAUSE_WORDS and (
            before in {")", "]", ">", "|", "{antt}"}
            or bool(_NAME.fullmatch(before) and before not in {"if", "in", "match", "while"})
        )

    def comment_end(self, markers: re.Pattern, opening: str, start: int, end: int) -> int:
        depth = 1
        for marker in markers.finditer(self.source, end):
            depth += 1 if marker.group() == opening else -1
            if not depth:
                return marker.end()
        self.fail("unclosed block comment", start)

    def antt_tokens(self, start: int, stop: int | None = None) -> Iterator[_Token]:
        stop = len(self.source) if stop is None else stop
        while start < stop:
            match = _ANTT_TOKEN.match(self.source, start, stop)
            assert match is not None
            end = match.end()
            if match.lastgroup == "block":
                end = self.comment_end(_ANTT_COMMENT, "{-", start, end)
            elif match.lastgroup != "trivia":
                yield _Token(match.group(), start, end)
            start = end

    def antt_end(self, start: int) -> int:
        depth = 0
        for token in self.antt_tokens(start):
            depth += (token.value == "{") - (token.value == "}")
            if not depth:
                return token.end
        self.fail("unclosed '{'", start)

    def words(self, first: int, last: int) -> tuple[str, ...]:
        """Tokens in a range, with the comments inside AnTT text left out."""
        result = []
        for token in self.tokens[first:last]:
            if token.value.startswith("{") and len(token.value) > 1:
                result.extend(t.value for t in self.antt_tokens(token.start, token.end))
            else:
                result.append(token.value)
        return tuple(result)

    def opaque(self, first: int, last: int) -> str:
        return _joined(self.words(first, last))

    def skip(self) -> None:
        if not self.current.value:
            self.fail("unexpected end of file")
        if self.current.value in _PAIRS:
            self.group()
        elif self.current.value in _PAIRS.values():
            self.fail(f"unexpected {self.current.value!r}")
        else:
            self.index += 1

    def angles(self) -> None:
        """Consume generics. `->` and `=>` are single tokens, so each `>` closes one level."""
        opening = self.current.start
        depth = 0
        while True:
            value = self.current.value
            if value in {"", ";"}:
                self.fail("unclosed '<'", opening)
            depth += (value == "<") - (value == ">")
            if value == ">=":  # as in `<T = Vec<u8>=`, which no declaration needs
                self.fail("unsupported generics", opening)
            self.skip()
            if not depth:
                return

    def at_clause(self) -> bool:
        value = self.current.value
        following = self.tokens[self.index + 1].value if value else ""
        if value in {"requires", "ensures", "ghost"}:
            return True
        if value == "for":
            return following.startswith('"')
        return value in _CLAUSE_WORDS and (
            following.startswith("{") or bool(_NAME.fullmatch(following))
        )

    def clause(self) -> Clause:
        first = self.index
        start = self.current.start
        kind = self.current.value
        self.index += 1
        if self.accept("*"):
            kind += "*"
        label = None
        if not self.current.value.startswith("{"):
            label = self.current.value
            self.index += 1
            if label == "io" or kind in _CLAUSE_WORDS:
                kind, label = f"{kind} {label}", None
        if kind == "ghost":
            self.expect(":")
        block = self.current
        if not block.value.startswith("{"):
            self.fail(f"expected '{{' in {self.tokens[first].value} clause")
        self.skip()
        end = self.tokens[self.index - 1].end
        terms = tuple(t.value for t in self.antt_tokens(block.start + 1, end - 1))
        expression = self.source[block.start + 1 : end - 1].strip()
        return Clause(kind, label, expression, *self.excerpt(start), terms)

    def parameters(self) -> tuple[Parameter, ...]:
        self.expect("(")
        items = []
        while not self.accept(")"):
            first = self.index
            colon = None
            while self.current.value not in {",", ")"}:
                if self.current.value == ":" and colon is None:
                    colon = self.index
                self.angles() if self.current.value == "<" else self.skip()
            split = self.index if colon is None else colon
            items.append(Parameter(self.opaque(first, split), self.opaque(split + 1, self.index)))
            self.accept(",")
        return tuple(items)

    def whole_function(self, start: int, attributes: tuple[str, ...], first: int, prefix: str):
        public = self.tokens[first].value == "pub"
        modifiers = self.opaque(first, self.index)
        if modifiers and modifiers != "pub":
            attributes = (*attributes, modifiers)
        self.expect("fn")
        name = self.current.value
        if not name:
            self.fail("expected a function name after 'fn'")
        self.index += 1
        generics = self.index
        if self.current.value == "<":
            self.angles()
        generic = self.opaque(generics, self.index)
        parameters = self.parameters()
        result = None
        if self.accept("->"):
            begin = self.index
            while not self.at_header_end():
                self.angles() if self.current.value == "<" else self.skip()
            result = self.opaque(begin, self.index)
        begin = self.index
        while not (self.at_clause() or self.at_body() or self.current.value in {"", ";", "="}):
            self.angles() if self.current.value == "<" else self.skip()
        bounds = self.opaque(begin, self.index)
        attributes += tuple(f"generics {part}" for part in (generic, bounds) if part)
        signature = Signature(public, attributes, parameters, result, *self.excerpt(start))
        clauses = []
        while self.at_clause():
            clauses.append(self.clause())
        text, span = self.excerpt(start)
        stub = self.accept(";")
        if not stub:
            if self.current.value != "{":
                self.fail("expected a clause, function body or ';'")
            self.group()
        return Function(prefix + name, signature, tuple(clauses), stub, text, span)

    def at_body(self) -> bool:
        """A brace after `>=` is a level, as in `where l >= { m + 1 }`."""
        return self.current.value == "{" and self.tokens[self.index - 1].value != ">="

    def at_header_end(self) -> bool:
        return (
            self.at_clause()
            or self.current.value in {"", ";", "{", "where"}
            or (self.current.value == "logic" and self.index > 0 and self.follows_name())
        )

    def follows_name(self) -> bool:
        return bool(_NAME.fullmatch(self.tokens[self.index + 1].value))

    def outline(self) -> tuple[tuple[Function, ...], tuple[Declaration, ...]]:
        functions: list[Function] = []
        others: list[Declaration] = []
        self.items("", functions, others)
        if self.current.value:
            self.fail(f"unexpected {self.current.value!r}")
        return _numbered(functions), _numbered(others)

    def items(self, prefix: str, functions: list, others: list) -> None:
        while self.current.value not in {"", "}"}:
            begin, start = self.index, self.current.start
            attributes = []
            while self.current.value == "#":
                first = self.index
                self.index += 1
                inner = self.accept("!")
                if self.current.value != "[":
                    self.fail("expected '[' in attribute")
                self.group()
                if inner:
                    text = self.opaque(first + 3, self.index - 1)
                    others.append(self.declaration(prefix + "#![" + text + "]", "mark", first))
                    begin, start = self.index, self.current.start
                else:
                    attributes.append(self.opaque(first + 2, self.index - 1))
            if self.current.value in {"", "}"}:
                return
            first = self.index
            self.modifiers()
            kind = self.current.value
            if kind == "fn":
                functions.append(self.whole_function(start, tuple(attributes), first, prefix))
            elif kind in {"impl", "trait", "mod", "extern"}:
                self.container(prefix, kind, begin, functions, others)
            else:
                self.other(prefix, kind, begin, others)

    def modifiers(self) -> None:
        if self.accept("pub") and self.current.value == "(":
            self.group()
        while True:
            value = self.current.value
            if value in {"", "}"}:
                self.fail("expected a declaration after a modifier")
            following = self.tokens[self.index + 1].value
            if value in {"async", "unsafe", "final", "safe", "asm"} or (
                value == "const" and following in {"fn", "async", "unsafe", "extern"}
            ):
                self.index += 1
            elif value == "extern" and following == "fn":
                self.index += 1
            elif value == "extern" and following and self.tokens[self.index + 2].value == "fn":
                self.index += 2
            else:
                return

    def container(self, prefix: str, kind: str, begin: int, functions: list, others: list) -> None:
        first = self.index
        while not self.at_body() and self.current.value not in {"", ";", "="}:
            self.angles() if self.current.value == "<" else self.skip()
        if kind in {"mod", "trait"}:
            name = self.tokens[first + 1].value
        else:
            name = self.opaque(first, self.index)
        if self.current.value != "{":
            while not self.accept(";"):
                self.skip()
            others.append(self.declaration(prefix + name, kind, begin))
            return
        others.append(self.declaration(prefix + name, kind, begin))
        self.index += 1
        inner = prefix if kind == "extern" else f"{prefix}{name}::"
        self.items(inner, functions, others)
        self.expect("}")

    def other(self, prefix: str, kind: str, begin: int, others: list) -> None:
        first = self.index
        ends_at_group = kind in {"struct", "enum", "ghost"} or kind not in _ITEM_WORDS
        if kind in _ITEM_WORDS:
            named = self.index + 1 + (self.tokens[self.index + 1].value == "mut")
            name = self.tokens[named].value
            if kind == "use" or name.startswith("{"):
                name = ""
        else:
            name, kind = kind + "!", "macro"
        while not self.accept(";"):
            closing = self.current.value.startswith("{") and ends_at_group
            self.angles() if self.current.value == "<" and kind in {"struct", "enum"} else (
                self.skip()
            )
            if closing:
                self.accept(";")
                break
        if not name:
            tokens = self.opaque(first + 1, self.index)
            name = tokens.removesuffix(" ;")
        others.append(self.declaration(prefix + name, kind, begin))

    def declaration(self, name: str, kind: str, begin: int) -> Declaration:
        excerpt = self.excerpt(self.tokens[begin].start)
        return Declaration(name, kind, *excerpt, self.words(begin, self.index))


def _joined(tokens: Sequence[str]) -> str:
    """Print a type or header the same way however its source was spaced."""
    text = previous = ""
    for token in tokens:
        spaced = {"+", "=", "->", "=>", ">=", "{", "}", "for", "where"}
        words = previous[-1:].isalnum() or previous[-1:] in {"_", ">", ")", "]"}
        starts_word = token[:1].isalnum() or token[:1] in {"_", "'", "&", "["}
        if text and (
            previous in {",", ":", *spaced}
            or token in spaced
            or (words and starts_word and not (token[:1] == "[" and previous[-1:] == "]"))
        ):
            text += " "
        text += token
        previous = token
    return text


def _numbered(items: Sequence) -> tuple:
    """Keep repeated names apart, as under different `cfg`s, by their order in the file."""
    seen: dict[tuple[str, str], int] = {}
    result = []
    for item in items:
        key = getattr(item, "kind", "fn"), item.name
        seen[key] = seen.get(key, 0) + 1
        result.append(item if seen[key] == 1 else replace(item, name=f"{item.name} #{seen[key]}"))
    return tuple(result)


def outline(
    source: str, path: str = "<input>"
) -> tuple[tuple[Function, ...], tuple[Declaration, ...]]:
    """Read every function in a source file, and list the items that are not functions."""
    return _FileParser(source, path).outline()


def compare_declarations(
    before: Sequence[Declaration], after: Sequence[Declaration]
) -> tuple[tuple[str, Declaration], ...]:
    """Report items other than functions whose tokens differ."""
    old = {(d.kind, d.name): d for d in before}
    new = {(d.kind, d.name): d for d in after}
    changes = []
    for key in sorted(old.keys() | new.keys()):
        if key not in new:
            changes.append(("removed", old[key]))
        elif key not in old:
            changes.append(("added", new[key]))
        elif old[key] != new[key]:
            changes.append(("modified", new[key]))
    return tuple(changes)



def _changed_fields(before: Function, after: Function) -> tuple[str, ...]:
    fields = [
        key
        for key in ("public", "attributes", "parameters", "return_type")
        if getattr(before.signature, key) != getattr(after.signature, key)
    ]
    if before.crate_attributes != after.crate_attributes:
        fields.append("crate_attributes")
    if before.ghost_imports != after.ghost_imports:
        fields.append("ghost_imports")
    if before.clauses != after.clauses:
        groups = [
            kind
            for kind in dict.fromkeys(
                ["requires", "ensures", *(c.kind for c in (*before.clauses, *after.clauses))]
            )
            if [c for c in before.clauses if c.kind == kind]
            != [c for c in after.clauses if c.kind == kind]
        ]
        fields.extend(groups or ["clause_order"])
    return tuple(fields)


def compare(before: Sequence[Function], after: Sequence[Function]) -> tuple[Change, ...]:
    """Match declarations by name. Preserve clause order and token boundaries."""
    old = {f.name: f for f in before}
    new = {f.name: f for f in after}
    if len(old) != len(before) or len(new) != len(after):
        raise ContractError("each comparison input must have unique function names")
    changes = []
    for name in sorted(old.keys() | new.keys()):
        left, right = old.get(name), new.get(name)
        if left == right:
            continue
        if left is None or right is None:
            kind = "added" if left is None else "removed"
            changes.append(Change(name, kind, (), left, right))
        else:
            changes.append(Change(name, "modified", _changed_fields(left, right), left, right))
    return tuple(changes)


def _summary(path: str, function: Function) -> str:
    sig = function.signature
    prefix = "".join(f"#![{attr.name}] " for attr in function.crate_attributes)
    prefix += "".join(f"#[{attr}] " for attr in sig.attributes)
    if sig.public:
        prefix += "pub "
    params = ", ".join(f"{p.name}: {p.type}" for p in sig.parameters)
    result = f" -> {sig.return_type}" if sig.return_type else ""
    requires = sum(c.kind == "requires" for c in function.clauses)
    ensures = sum(c.kind == "ensures" for c in function.clauses)
    others = len(function.clauses) - requires - ensures
    suffix = "  [stub]" if function.stub else ""
    if function.ghost_imports:
        suffix += f"  [ghost imports: {len(function.ghost_imports)}]"
    return (
        f"{path}:{function.span.start.line}  {prefix}fn {function.name}({params}){result}"
        f"  {requires} requires, {ensures} ensures"
        f"{f', {others} other' if others else ''}{suffix}"
    )


def _render_markdown(functions: Sequence[Function]) -> Iterator[str]:
    """Render the parsed header spans; never reopen the source or include a body."""
    yield "# Public function contracts"
    if not functions:
        yield ""
        yield "No public functions."
    for function in functions:
        # Whole-file mode can qualify a method with its enclosing type's source.
        name = " ".join(function.name.splitlines())
        fence = "`" * (1 + max(map(len, re.findall(r"`+", name)), default=0))
        padding = " " if "`" in name else ""
        yield ""
        yield f"## {fence}{padding}{name}{padding}{fence}"
        yield ""
        first, last = function.span.start.line, function.span.end.line
        yield f"Source line {first}." if first == last else f"Source lines {first}–{last}."
        yield ""
        # Indented code also handles comments containing Markdown fences.
        for line in function.text.splitlines():
            yield "    " + line if line else ""


def _marked(
    sign: str, fragment: CrateAttribute | GhostImport | Signature | Clause
) -> Iterator[str]:
    start = fragment.span.start
    for number, text in enumerate(fragment.text.splitlines(), start.line):
        if number > start.line:
            indent = min(start.column - 1, len(text) - len(text.lstrip(" \t")))
            text = text[indent:]
        yield f"{sign} {number:>4}  {text}"


def _fragments(
    function: Function | None,
) -> tuple[CrateAttribute | GhostImport | Signature | Clause, ...]:
    if function is None:
        return ()
    return (
        *function.crate_attributes,
        *function.ghost_imports,
        function.signature,
        *function.clauses,
    )


def _render_diff(old: str, new: str, changes: Sequence[Change]) -> Iterator[str]:
    if not changes:
        yield "No signature or contract changes."
        return
    yield f"--- {old}"
    yield f"+++ {new}"
    for change in changes:
        fields = f" ({', '.join(change.fields)})" if change.fields else ""
        yield f"@@ {change.name} {change.kind}{fields} @@"
        left, right = _fragments(change.before), _fragments(change.after)
        matcher = SequenceMatcher(None, left, right, autojunk=False)
        for tag, a, b, c, d in matcher.get_opcodes():
            if tag != "equal":
                for part in left[a:b]:
                    yield from _marked("-", part)
                for part in right[c:d]:
                    yield from _marked("+", part)


def _source(path: str) -> str:
    try:
        data = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ContractError(f"{path}: {error}") from error


def _read(
    path: str, public: bool, whole_file: bool
) -> tuple[tuple[Function, ...], tuple[Declaration, ...]]:
    source = _source(path)
    functions, others = outline(source, path) if whole_file else (parse(source, path), ())
    return tuple(f for f in functions if f.signature.public or not public), others


def _record(item: Function | Change | Declaration) -> dict:
    return asdict(
        item,
        dict_factory=lambda pairs: {key: value for key, value in pairs if not key.startswith("_")},
    )


def _run(args: argparse.Namespace) -> int:
    if args.command == "markdown":
        if args.json:
            raise ContractError("markdown produces Markdown; use list --public --json for JSON")
        functions, _ = _read(args.file, True, args.whole_file)
        print("\n".join(_render_markdown(functions)))
        return 0
    report = {"schema": "rattle-contracts/1", "command": args.command, "public": args.public}
    if args.command == "diff":
        if args.old == args.new == "-":
            raise ContractError("only one input can be stdin")
        old, old_others = _read(args.old, args.public, args.whole_file)
        new, new_others = _read(args.new, args.public, args.whole_file)
        changes = compare(old, new)
        declarations = compare_declarations(old_others, new_others)
        if args.json:
            report.update(
                old=args.old,
                new=args.new,
                import_scope=_IMPORT_SCOPE,
                count=len(changes),
                changes=[_record(c) for c in changes],
            )
            if args.whole_file:
                report["body_scope"] = _BODY_SCOPE
                report["declarations"] = [
                    {"change": change, **_record(item)} for change, item in declarations
                ]
        else:
            for line in _render_diff(args.old, args.new, changes):
                print(line)
            if declarations:
                print("Other declarations changed. Review them by hand:")
            for change, item in declarations:
                print(f"  {item.span.start.line:>4}  {item.kind} {item.name} {change}")
            if args.whole_file:
                print(_BODY_SCOPE)
            if any(fn.ghost_imports for fn in (*old, *new)):
                print(_IMPORT_SCOPE)
        status = int(bool(changes or declarations))
    else:
        functions, others = _read(args.file, args.public, args.whole_file)
        if args.command == "show":
            functions = tuple(f for f in functions if f.name == args.name)
            if not functions:
                raise ContractError(f"{args.file}: no matching function {args.name!r}")
        if args.json:
            report.update(
                path=args.file, count=len(functions), functions=[_record(f) for f in functions]
            )
        elif args.command == "show":
            print(functions[0].as_stub())
        else:
            for function in functions:
                print(_summary(args.file, function))
            if not functions:
                print("No public functions." if args.public else "No functions.")
            if others:
                print(f"{len(others)} other declarations are not shown. A diff compares them.")
        status = 0
    if args.whole_file:
        report["whole_file"] = True
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    return status


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rattle-contracts",
        description="Inspect Rattle signatures and clauses offline. Use - to read stdin.",
        epilog="Diff exits 1 for syntactic changes. All commands exit 2 on errors.",
    )
    parser.set_defaults(json=False, public=False, whole_file=False)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="list functions with clause counts")
    show = commands.add_parser("show", help="print one function as a provider stub")
    markdown = commands.add_parser("markdown", help="write a Markdown reference of public functions")
    diff = commands.add_parser(
        "diff", help="compare headers by name, ignoring bodies", epilog=_IMPORT_SCOPE
    )
    for command in (parser, listing, show, diff):
        command.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="print a versioned JSON report",
        )
        command.add_argument(
            "--public",
            action="store_true",
            default=argparse.SUPPRESS,
            help="include only pub fn declarations",
        )
    for command in (parser, listing, show, diff, markdown):
        command.add_argument(
            "--whole-file",
            action="store_true",
            default=argparse.SUPPRESS,
            help="read complete source files, including methods, generics and modules",
        )
    for command in (listing, show, markdown):
        command.add_argument("file", metavar="FILE", help="Rattle source, provider stubs or -")
    show.add_argument("name", metavar="NAME", help="exact function name")
    diff.add_argument("old", metavar="OLD", help="original file or -")
    diff.add_argument("new", metavar="NEW", help="revised file or -")
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except ContractError as error:
        print(f"rattle-contracts: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
