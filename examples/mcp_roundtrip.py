"""Send JSON-RPC requests to an in-process MCP server and run observe + get_device_info."""

import json

from _example_transport import example_device

from harmony_use.mcp.server import MCPServer


def main():
    device, _ = example_device(__doc__)
    server = MCPServer(device=device, dry_run=True)

    def request(number, method, params):
        reply = server.handle(
            {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        )
        if "error" in reply or reply["result"].get("isError"):
            raise SystemExit(f"{method} failed")
        return reply["result"]

    hello = request(1, "initialize", {"protocolVersion": "2025-03-26"})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    print("Server", hello["serverInfo"]["version"])
    tools = request(2, "tools/list", {})["tools"]
    print("Tools", len(tools))
    obs = request(3, "tools/call", {"name": "observe", "arguments": {"include_screenshot": False}})
    print("Observed elements", json.loads(obs["content"][0]["text"])["element_count"])
    result = request(4, "tools/call", {"name": "get_device_info", "arguments": {}})
    print("Model", json.loads(result["content"][0]["text"])["device"]["model"])


if __name__ == "__main__":
    main()
