from __future__ import annotations

import argparse
import ast
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_DB = Path(os.environ.get("CODEGRAPH_MEMORY_DB", ".codegraph-memory.sqlite"))
TEXT_SUFFIXES = {".py", ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".sh"}
IGNORE_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", "dist", "build", ".mypy_cache", ".pytest_cache"}


@dataclass
class FileDoc:
    path: str
    relpath: str
    kind: str
    text: str
    mtime: float


def connect(db_path: Path = DEFAULT_DB) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            relpath TEXT NOT NULL,
            kind TEXT NOT NULL,
            text TEXT NOT NULL,
            mtime REAL NOT NULL,
            indexed_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(path, relpath, kind, text)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS symbols (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            symbol_type TEXT NOT NULL,
            path TEXT NOT NULL,
            relpath TEXT NOT NULL,
            line INTEGER NOT NULL,
            signature TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS imports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_path TEXT NOT NULL,
            source_relpath TEXT NOT NULL,
            imported TEXT NOT NULL
        )
        """
    )
    return conn


def should_skip(path: Path) -> bool:
    return any(part in IGNORE_DIRS for part in path.parts)


def infer_kind(path: Path) -> str:
    if path.name.lower() == "readme.md":
        return "readme"
    if path.suffix == ".py":
        return "python"
    if path.suffix in {".yaml", ".yml", ".toml", ".json", ".cfg", ".ini"}:
        return "config"
    if path.suffix == ".sh":
        return "script"
    return "text"


def read_file(root: Path, path: Path) -> FileDoc | None:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    return FileDoc(
        path=str(path.resolve()),
        relpath=str(path.resolve().relative_to(root)),
        kind=infer_kind(path),
        text=text,
        mtime=path.stat().st_mtime,
    )


def signature_for(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        args = [arg.arg for arg in node.args.args]
        return f"{node.name}({', '.join(args)})"
    if isinstance(node, ast.ClassDef):
        return f"class {node.name}"
    return ""


def extract_python_symbols(doc: FileDoc) -> tuple[list[dict[str, Any]], list[str]]:
    try:
        tree = ast.parse(doc.text)
    except SyntaxError:
        return [], []
    symbols: list[dict[str, Any]] = []
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            symbols.append({"name": node.name, "symbol_type": "class", "line": node.lineno, "signature": signature_for(node)})
        elif isinstance(node, ast.FunctionDef):
            symbols.append({"name": node.name, "symbol_type": "function", "line": node.lineno, "signature": signature_for(node)})
        elif isinstance(node, ast.AsyncFunctionDef):
            symbols.append({"name": node.name, "symbol_type": "async-function", "line": node.lineno, "signature": signature_for(node)})
        elif isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                imports.append(f"{module}.{alias.name}".strip("."))
    return symbols, imports


def upsert_file(conn: sqlite3.Connection, doc: FileDoc) -> None:
    conn.execute(
        """
        INSERT INTO files(path, relpath, kind, text, mtime, indexed_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            relpath=excluded.relpath,
            kind=excluded.kind,
            text=excluded.text,
            mtime=excluded.mtime,
            indexed_at=excluded.indexed_at
        """,
        (doc.path, doc.relpath, doc.kind, doc.text, doc.mtime, time.time()),
    )
    conn.execute("DELETE FROM files_fts WHERE path = ?", (doc.path,))
    conn.execute("INSERT INTO files_fts(path, relpath, kind, text) VALUES (?, ?, ?, ?)", (doc.path, doc.relpath, doc.kind, doc.text))
    conn.execute("DELETE FROM symbols WHERE path = ?", (doc.path,))
    conn.execute("DELETE FROM imports WHERE source_path = ?", (doc.path,))
    if doc.kind == "python":
        symbols, imports = extract_python_symbols(doc)
        conn.executemany(
            "INSERT INTO symbols(name, symbol_type, path, relpath, line, signature) VALUES (?, ?, ?, ?, ?, ?)",
            [(s["name"], s["symbol_type"], doc.path, doc.relpath, s["line"], s["signature"]) for s in symbols],
        )
        conn.executemany(
            "INSERT INTO imports(source_path, source_relpath, imported) VALUES (?, ?, ?)",
            [(doc.path, doc.relpath, imported) for imported in imports],
        )


def index_codebase(folder: str, db_path: Path = DEFAULT_DB) -> dict[str, Any]:
    root = Path(folder).expanduser().resolve()
    conn = connect(db_path)
    files = 0
    skipped = 0
    for path in root.rglob("*"):
        if not path.is_file() or should_skip(path):
            continue
        doc = read_file(root, path)
        if doc is None:
            skipped += 1
            continue
        upsert_file(conn, doc)
        files += 1
    symbol_count = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
    import_count = conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0]
    conn.commit()
    conn.close()
    return {"indexed_files": files, "skipped_files": skipped, "symbols": symbol_count, "imports": import_count, "folder": str(root), "database": str(db_path.resolve())}


def search_code_memory(query: str, limit: int = 8, db_path: Path = DEFAULT_DB) -> list[dict[str, Any]]:
    conn = connect(db_path)
    rows = conn.execute(
        """
        SELECT relpath, kind, snippet(files_fts, 3, '[', ']', ' ... ', 24) AS snippet
        FROM files_fts
        WHERE files_fts MATCH ?
        ORDER BY bm25(files_fts)
        LIMIT ?
        """,
        (query, limit),
    ).fetchall()
    conn.close()
    return [{"relpath": relpath, "kind": kind, "snippet": snippet} for relpath, kind, snippet in rows]


def find_symbol(name: str, limit: int = 12, db_path: Path = DEFAULT_DB) -> list[dict[str, Any]]:
    conn = connect(db_path)
    rows = conn.execute(
        """
        SELECT name, symbol_type, relpath, line, signature
        FROM symbols
        WHERE name LIKE ?
        ORDER BY relpath, line
        LIMIT ?
        """,
        (f"%{name}%", limit),
    ).fetchall()
    conn.close()
    return [{"name": n, "type": t, "relpath": p, "line": line, "signature": sig} for n, t, p, line, sig in rows]


def dependency_graph(limit: int = 50, db_path: Path = DEFAULT_DB) -> list[dict[str, str]]:
    conn = connect(db_path)
    rows = conn.execute(
        """
        SELECT source_relpath, imported
        FROM imports
        ORDER BY source_relpath, imported
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    conn.close()
    return [{"source": source, "imports": imported} for source, imported in rows]


def summarize_repo_context(limit: int = 12, db_path: Path = DEFAULT_DB) -> dict[str, Any]:
    conn = connect(db_path)
    file_rows = conn.execute("SELECT relpath, kind FROM files ORDER BY relpath LIMIT ?", (limit,)).fetchall()
    symbols = conn.execute("SELECT name, symbol_type, relpath, line FROM symbols ORDER BY relpath, line LIMIT ?", (limit,)).fetchall()
    counts = {
        "files": conn.execute("SELECT COUNT(*) FROM files").fetchone()[0],
        "symbols": conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
        "imports": conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0],
    }
    conn.close()
    return {
        "counts": counts,
        "files": [{"relpath": r, "kind": k} for r, k in file_rows],
        "symbols": [{"name": n, "type": t, "relpath": p, "line": line} for n, t, p, line in symbols],
    }


TOOLS = {
    "index_codebase": {"description": "Index a local codebase into SQLite FTS and a Python symbol graph.", "inputSchema": {"type": "object", "properties": {"folder": {"type": "string"}}, "required": ["folder"]}},
    "search_code_memory": {"description": "Search indexed code and docs.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["query"]}},
    "find_symbol": {"description": "Find Python classes and functions by name.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["name"]}},
    "get_dependency_graph": {"description": "Return lightweight import graph edges.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    "summarize_repo_context": {"description": "Return a compact repo context pack.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
}


def call_tool(name: str, args: dict[str, Any]) -> Any:
    if name == "index_codebase":
        return index_codebase(args["folder"])
    if name == "search_code_memory":
        return search_code_memory(args["query"], int(args.get("limit", 8)))
    if name == "find_symbol":
        return find_symbol(args["name"], int(args.get("limit", 12)))
    if name == "get_dependency_graph":
        return dependency_graph(int(args.get("limit", 50)))
    if name == "summarize_repo_context":
        return summarize_repo_context(int(args.get("limit", 12)))
    raise ValueError(f"unknown tool: {name}")


def serve() -> None:
    for line in sys.stdin:
        try:
            request = json.loads(line)
            method = request.get("method")
            request_id = request.get("id")
            if method == "initialize":
                result = {"protocolVersion": "2024-11-05", "serverInfo": {"name": "codegraph-memory-mcp-lite", "version": "0.1.0"}}
            elif method == "tools/list":
                result = {"tools": [{"name": name, **meta} for name, meta in TOOLS.items()]}
            elif method == "tools/call":
                params = request.get("params", {})
                result = {"content": [{"type": "text", "text": json.dumps(call_tool(params["name"], params.get("arguments", {})), ensure_ascii=False, indent=2)}]}
            else:
                raise ValueError(f"unsupported method: {method}")
            print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}, ensure_ascii=False), flush=True)
        except Exception as exc:
            print(json.dumps({"jsonrpc": "2.0", "id": request.get("id") if "request" in locals() else None, "error": {"code": -32000, "message": str(exc)}}), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Local-first codegraph memory MCP lite.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_index = sub.add_parser("index")
    p_index.add_argument("folder")
    p_search = sub.add_parser("search")
    p_search.add_argument("query")
    p_search.add_argument("--limit", type=int, default=8)
    p_symbol = sub.add_parser("symbol")
    p_symbol.add_argument("name")
    p_symbol.add_argument("--limit", type=int, default=12)
    p_graph = sub.add_parser("graph")
    p_graph.add_argument("--limit", type=int, default=50)
    p_context = sub.add_parser("context")
    p_context.add_argument("--limit", type=int, default=12)
    sub.add_parser("serve")
    args = parser.parse_args()

    if args.cmd == "index":
        print(json.dumps(index_codebase(args.folder), ensure_ascii=False, indent=2))
    elif args.cmd == "search":
        print(json.dumps(search_code_memory(args.query, args.limit), ensure_ascii=False, indent=2))
    elif args.cmd == "symbol":
        print(json.dumps(find_symbol(args.name, args.limit), ensure_ascii=False, indent=2))
    elif args.cmd == "graph":
        print(json.dumps(dependency_graph(args.limit), ensure_ascii=False, indent=2))
    elif args.cmd == "context":
        print(json.dumps(summarize_repo_context(args.limit), ensure_ascii=False, indent=2))
    elif args.cmd == "serve":
        serve()


if __name__ == "__main__":
    main()
