# Protocol Notes

This project implements the small subset of JSON-RPC behavior needed by common MCP clients:

- `initialize`
- `tools/list`
- `tools/call`

Manual smoke test:

```bash
printf '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}\n' | \
  python3 -m codegraph_memory_mcp_lite.server serve
```
