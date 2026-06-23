import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def run(*args: str, env: dict[str, str]) -> str:
    cmd = [sys.executable, "-m", "codegraph_memory_mcp_lite.server", *args]
    return subprocess.check_output(cmd, cwd=ROOT, env=env, text=True)


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        env = os.environ.copy()
        env["CODEGRAPH_MEMORY_DB"] = str(Path(td) / "codegraph-memory.sqlite")
        indexed = json.loads(run("index", "examples/sample_repo", env=env))
        assert indexed["indexed_files"] >= 4, indexed
        assert indexed["symbols"] >= 4, indexed
        symbol = json.loads(run("symbol", "Trainer", env=env))
        assert symbol and symbol[0]["name"] == "Trainer", symbol
        graph = json.loads(run("graph", env=env))
        assert graph, graph
        context = json.loads(run("context", env=env))
        assert context["counts"]["files"] >= 4, context
    print("codegraph-memory smoke test passed")


if __name__ == "__main__":
    main()
