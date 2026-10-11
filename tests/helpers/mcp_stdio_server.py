from mcp.server import MCPServer

server = MCPServer("sdk-lifecycle-test")


@server.tool()
def sdk_echo(value: str) -> str:
    return f"mcp:{value}"


if __name__ == "__main__":
    server.run(transport="stdio")
