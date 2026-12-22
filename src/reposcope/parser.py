"""Parse one Python file into symbols (module / class / function / method) and graph edges.

Pure function of (path, source text): no I/O, no database. That keeps it fast to test and lets
the indexer cache results by file content (see docs/decisions/0002-content-addressed-index.md).

Edges are resolved *within the file* as far as static information allows:
  - imports and `from x import y as z` aliases are tracked, including relative imports
  - `self.m()` / `cls.m()` inside a class resolve to that class's method
  - anything else keeps its bare name (dst_qualname=None) and is resolved at query time
"""
from __future__ import annotations

from dataclasses import dataclass, field

import tree_sitter_python as tspython
from tree_sitter import Language, Node, Parser

PY_LANGUAGE = Language(tspython.language())
_PARSER = Parser(PY_LANGUAGE)

MAX_SOURCE_CHARS = 8000  # one huge generated function should not dominate the index


@dataclass(frozen=True)
class Symbol:
    qualname: str              # e.g. django.db.models.query.QuerySet.filter
    name: str                  # filter
    kind: str                  # module | class | function | method
    parent: str | None         # qualname of the enclosing symbol
    start_line: int            # 1-based, inclusive
    end_line: int
    signature: str
    docstring: str
    source: str                # text used for retrieval (see _class_text for classes)


@dataclass(frozen=True)
class Edge:
    src: str                   # qualname of the symbol the reference appears in
    kind: str                  # imports | calls | inherits
    dst_name: str              # last dotted segment, always present
    dst_qualname: str | None   # best static guess, None when unresolvable in-file


@dataclass
class ParsedFile:
    path: str
    module: str
    symbols: list[Symbol] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    error: bool = False        # tree-sitter found syntax errors (we still index what parsed)


def module_name(path: str) -> str:
    """'django/db/models/query.py' -> 'django.db.models.query'; '__init__.py' names the package."""
    p = path.replace("\\", "/")
    if p.startswith("src/"):
        p = p[4:]
    if p.endswith(".py"):
        p = p[:-3]
    parts = [x for x in p.split("/") if x]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _text(node: Node | None, src: bytes) -> str:
    if node is None:
        return ""
    return src[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _docstring(body: Node | None, src: bytes) -> str:
    if body is None:
        return ""
    for child in body.named_children:
        if child.type == "comment":
            continue
        if child.type == "expression_statement" and child.named_children \
                and child.named_children[0].type == "string":
            raw = _text(child.named_children[0], src)
            return raw.strip("rRbBuUfF").strip("\"'").strip()
        return ""
    return ""


def _dotted(node: Node, src: bytes) -> list[str] | None:
    """identifier / attribute chain -> ['a', 'b', 'c']; None if it contains calls, subscripts..."""
    if node.type == "identifier":
        return [_text(node, src)]
    if node.type == "attribute":
        obj = node.child_by_field_name("object")
        attr = node.child_by_field_name("attribute")
        if obj is None or attr is None:
            return None
        head = _dotted(obj, src)
        return None if head is None else [*head, _text(attr, src)]
    return None


class _FileVisitor:
    def __init__(self, path: str, src: bytes) -> None:
        self.src = src
        self.module = module_name(path)
        self.is_package = path.replace("\\", "/").endswith("__init__.py")
        self.out = ParsedFile(path=path, module=self.module)
        self.aliases: dict[str, str] = {}      # local name -> qualname, from imports
        self.top_level: dict[str, str] = {}    # local name -> qualname, from module-level defs

    # ---- imports -------------------------------------------------------------------------
    def _package(self, level: int) -> str:
        parts = self.module.split(".") if self.module else []
        if not self.is_package:
            parts = parts[:-1]
        if level > 1:
            parts = parts[: max(0, len(parts) - (level - 1))]
        return ".".join(parts)

    def _import(self, node: Node, scope: str) -> None:
        if node.type == "import_statement":
            for item in node.named_children:
                if item.type == "aliased_import":
                    target = _text(item.child_by_field_name("name"), self.src)
                    local = _text(item.child_by_field_name("alias"), self.src)
                else:
                    target = _text(item, self.src)
                    local = target.split(".")[0]
                    self.aliases.setdefault(local, local)
                    self._edge(scope, "imports", target)
                    continue
                self.aliases[local] = target
                self._edge(scope, "imports", target)
            return

        # import_from_statement
        mod_node = node.child_by_field_name("module_name")
        base = ""
        if mod_node is not None and mod_node.type == "relative_import":
            level = sum(1 for c in mod_node.children if c.type == "import_prefix" for _ in _text(c, self.src))
            dotted = next((c for c in mod_node.named_children if c.type == "dotted_name"), None)
            pkg = self._package(level)
            rest = _text(dotted, self.src) if dotted is not None else ""
            base = ".".join(x for x in (pkg, rest) if x)
        elif mod_node is not None:
            base = _text(mod_node, self.src)

        names = [c for c in node.children_by_field_name("name")]
        if not names and any(c.type == "wildcard_import" for c in node.children):
            self._edge(scope, "imports", base)
            return
        for item in names:
            if item.type == "aliased_import":
                name = _text(item.child_by_field_name("name"), self.src)
                local = _text(item.child_by_field_name("alias"), self.src)
            else:
                name = _text(item, self.src)
                local = name
            target = f"{base}.{name}" if base else name
            self.aliases[local] = target
            self._edge(scope, "imports", target)

    # ---- edges ---------------------------------------------------------------------------
    def _edge(self, src: str, kind: str, dst_qualname: str | None, dst_name: str | None = None) -> None:
        name = dst_name or (dst_qualname.rsplit(".", 1)[-1] if dst_qualname else "")
        if name:
            self.out.edges.append(Edge(src=src, kind=kind, dst_name=name, dst_qualname=dst_qualname))

    def _resolve(self, parts: list[str], cls: str | None) -> str | None:
        head, rest = parts[0], parts[1:]
        if head in ("self", "cls") and cls and len(rest) == 1:
            return f"{cls}.{rest[0]}"
        if head in self.aliases:
            return ".".join([self.aliases[head], *rest])
        if head in self.top_level:
            return ".".join([self.top_level[head], *rest])
        return None

    def _reference(self, node: Node, scope: str, cls: str | None, kind: str) -> None:
        parts = _dotted(node, self.src)
        if parts is None:
            # e.g. get_manager().filter(...): only the final attribute name is known
            if node.type == "attribute":
                attr = node.child_by_field_name("attribute")
                if attr is not None:
                    self._edge(scope, kind, None, _text(attr, self.src))
            return
        self._edge(scope, kind, self._resolve(parts, cls), parts[-1])

    def _calls_in(self, node: Node, scope: str, cls: str | None) -> None:
        """Collect calls in a subtree, not descending into nested defs (they are their own scope)."""
        stack = [node]
        while stack:
            n = stack.pop()
            if n.type == "call":
                fn = n.child_by_field_name("function")
                if fn is not None:
                    self._reference(fn, scope, cls, "calls")
            for child in n.named_children:
                if child.type in ("function_definition", "class_definition", "decorated_definition"):
                    continue
                stack.append(child)

    # ---- definitions ---------------------------------------------------------------------
    def visit(self, root: Node) -> ParsedFile:
        self.out.error = root.has_error
        lines = self.src.count(b"\n") + 1
        # pass 1: names defined at module level, so forward references resolve
        for child in root.named_children:
            d = child.child_by_field_name("definition") if child.type == "decorated_definition" else child
            if d is not None and d.type in ("function_definition", "class_definition"):
                name = _text(d.child_by_field_name("name"), self.src)
                self.top_level[name] = f"{self.module}.{name}" if self.module else name
        doc = _docstring(root, self.src)
        self.out.symbols.append(Symbol(
            qualname=self.module, name=self.module.rsplit(".", 1)[-1] if self.module else "",
            kind="module", parent=None, start_line=1, end_line=lines, signature="",
            docstring=doc, source=doc,
        ))
        self._block(root, scope=self.module, cls=None)
        return self.out

    def _block(self, block: Node, scope: str, cls: str | None) -> None:
        for child in block.named_children:
            if child.type in ("import_statement", "import_from_statement"):
                self._import(child, scope)
            elif child.type == "decorated_definition":
                d = child.child_by_field_name("definition")
                if d is not None:
                    self._calls_in_decorators(child, scope, cls)
                    self._definition(d, outer=child, scope=scope, cls=cls)
            elif child.type in ("function_definition", "class_definition"):
                self._definition(child, outer=child, scope=scope, cls=cls)
            elif child.type in ("if_statement", "try_statement", "with_statement"):
                # `try: import x / except ImportError` and `if TYPE_CHECKING:` blocks
                self._nested_blocks(child, scope, cls)
            else:
                self._calls_in(child, scope, cls)

    def _nested_blocks(self, node: Node, scope: str, cls: str | None) -> None:
        for child in node.named_children:
            if child.type == "block":
                self._block(child, scope, cls)
            elif child.type in ("else_clause", "elif_clause", "except_clause", "finally_clause"):
                self._nested_blocks(child, scope, cls)
            else:
                self._calls_in(child, scope, cls)

    def _calls_in_decorators(self, decorated: Node, scope: str, cls: str | None) -> None:
        for dec in decorated.named_children:
            if dec.type == "decorator":
                self._calls_in(dec, scope, cls)

    def _definition(self, node: Node, outer: Node, scope: str, cls: str | None) -> None:
        name = _text(node.child_by_field_name("name"), self.src)
        qual = f"{scope}.{name}" if scope else name
        body = node.child_by_field_name("body")
        doc = _docstring(body, self.src)
        header_end = body.start_byte if body is not None else node.end_byte
        header = self.src[node.start_byte:header_end].decode("utf-8", "replace")
        signature = " ".join(header.strip().rstrip(":").split())

        if node.type == "class_definition":
            supers = node.child_by_field_name("superclasses")
            if supers is not None:
                for arg in supers.named_children:
                    if arg.type in ("identifier", "attribute"):
                        self._reference(arg, qual, cls, "inherits")
            self.out.symbols.append(Symbol(
                qualname=qual, name=name, kind="class", parent=scope or None,
                start_line=outer.start_point[0] + 1, end_line=outer.end_point[0] + 1,
                signature=signature, docstring=doc, source=self._class_text(signature, doc, body),
            ))
            if body is not None:
                self._block(body, scope=qual, cls=qual)
            return

        kind = "method" if cls is not None and scope == cls else "function"
        self.out.symbols.append(Symbol(
            qualname=qual, name=name, kind=kind, parent=scope or None,
            start_line=outer.start_point[0] + 1, end_line=outer.end_point[0] + 1,
            signature=signature, docstring=doc, source=_text(outer, self.src)[:MAX_SOURCE_CHARS],
        ))
        if body is not None:
            # nested functions get their own symbols; `self` inside them still means the class
            self._block(body, scope=qual, cls=cls)

    def _class_text(self, signature: str, doc: str, body: Node | None) -> str:
        """Class retrieval text: header, docstring, member signatures (members are indexed on their own)."""
        lines = [signature]
        if doc:
            lines.append(doc)
        if body is not None:
            for child in body.named_children:
                d = child.child_by_field_name("definition") if child.type == "decorated_definition" else child
                if d is not None and d.type == "function_definition":
                    head_end = d.child_by_field_name("body")
                    end = head_end.start_byte if head_end is not None else d.end_byte
                    lines.append("    " + " ".join(self.src[d.start_byte:end].decode("utf-8", "replace")
                                                    .strip().rstrip(":").split()))
        return "\n".join(lines)[:MAX_SOURCE_CHARS]


def parse_file(path: str, source: str | bytes) -> ParsedFile:
    src = source.encode("utf-8") if isinstance(source, str) else source
    tree = _PARSER.parse(src)
    return _FileVisitor(path, src).visit(tree.root_node)
