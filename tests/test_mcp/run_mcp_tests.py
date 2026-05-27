#!/usr/bin/env python3
"""
Standalone integration tests for MCP servers.

MCP servers are subprocesses — they don't integrate well with pytest-asyncio's
event-loop management. This script runs them directly.

Usage:
    PYTHONPATH=. uv run python tests/test_mcp/run_mcp_tests.py
"""

import asyncio
import json
import os
import sys
import tempfile

from core.mcp.client import MCPToolManager
from core.mcp.config import create_default_configs


async def run_tests():
    default_configs = create_default_configs(mode="sandbox")
    default_manager = MCPToolManager(default_configs)
    await default_manager.connect()

    default_names = [s["function"]["name"] for s in default_manager.get_schemas()]
    await default_manager.close()

    sandbox_configs = create_default_configs(
        servers=["safe", "filesystem", "bash"],
        mode="sandbox",
    )
    manager = MCPToolManager(sandbox_configs)
    await manager.connect()

    passed = 0
    total = 0

    def check(name, condition, msg=""):
        nonlocal passed, total
        total += 1
        if condition:
            passed += 1
            print(f"  [{name}] PASS")
        else:
            print(f"  [{name}] FAIL: {msg}")

    try:
        # ── tool discovery ──
        print("── tool discovery ──")
        expected_default = {
            "calculate",
            "get_current_time",
            "text_count",
            "regex_match",
            "json_parse",
            "date_math",
            "hash_text",
            "web_search",
            "run_python",
        }
        check("default sandbox safe tools only", set(default_names) == expected_default, f"got {default_names}")

        schemas = manager.get_schemas()
        names = [s["function"]["name"] for s in schemas]
        expected = {
            "calculate",
            "get_current_time",
            "text_count",
            "regex_match",
            "json_parse",
            "date_math",
            "hash_text",
            "web_search",
            "run_python",
            "read_file",
            "write_file",
            "run_bash",
        }
        check("explicit sandbox all 12 tools", set(names) == expected, f"got {names}")
        check("write_file requires approval", manager.requires_approval("write_file"))
        check("run_bash requires approval", manager.requires_approval("run_bash"))
        check("read_file does not require approval", not manager.requires_approval("read_file"))

        # ── allowlist ──
        print("\n── allowlist filter ──")
        s = manager.get_schemas(allowlist=["calculate", "read_file"])
        check("allowlist", {x["function"]["name"] for x in s} == {"calculate", "read_file"})

        # ── exclude ──
        print("\n── exclude filter ──")
        s = manager.get_schemas(exclude=["write_file", "run_bash"])
        n = {x["function"]["name"] for x in s}
        check("exclude 'write_file'", "write_file" not in n)
        check("exclude 'run_bash'", "run_bash" not in n)

        # ── safe server ──
        print("\n── safe server ──")
        r = await manager.execute("calculate", json.dumps({"expression": "2+3*4"}))
        check("calculate", "14" in r, r)
        r = await manager.execute("get_current_time", json.dumps({"format": "%Y"}))
        check("get_current_time", r.startswith("20"), r)
        r = await manager.execute("run_python", json.dumps({"code": "print(sum(range(10)))"}))
        check("run_python", "45" in r, r)
        r = await manager.execute("text_count", json.dumps({"text": "hello\nworld hello", "substring": "hello"}))
        text_counts = json.loads(r)
        check("text_count", text_counts["words"] == 3 and text_counts["substring_occurrences"] == 2, r)
        r = await manager.execute("regex_match", json.dumps({"pattern": r"h(ello)", "text": "hello world"}))
        regex_result = json.loads(r)
        check("regex_match", regex_result["matched"] and regex_result["matches"][0]["groups"] == ["ello"], r)
        r = await manager.execute(
            "json_parse", json.dumps({"text": '{"items":[{"name":"alpha"}]}', "path": "items.0.name"})
        )
        json_result = json.loads(r)
        check("json_parse", json_result["value"] == "alpha", r)
        r = await manager.execute(
            "date_math", json.dumps({"operation": "add_days", "date_value": "2026-05-16", "days": 10})
        )
        date_result = json.loads(r)
        check("date_math", date_result["result"] == "2026-05-26", r)
        r = await manager.execute("hash_text", json.dumps({"text": "abc", "algorithm": "sha256"}))
        hash_result = json.loads(r)
        check("hash_text", hash_result["hex"].startswith("ba7816bf"), r)

        # ── filesystem sandbox ──
        print("\n── filesystem (sandbox) ──")
        r = await manager.execute("write_file", json.dumps({"path": "note.txt", "content": "hello mcp"}))
        check("write_file relative", "Successfully wrote" in r, r)
        r = await manager.execute("read_file", json.dumps({"path": "note.txt"}))
        check("read_file relative", "hello mcp" in r, r)
        r = await manager.execute("read_file", json.dumps({"path": "/etc/passwd"}))
        check("read_file absolute blocked", "Error" in r, r)

        # ── bash server ──
        print("\n── bash server (sandbox) ──")
        r = await manager.execute("run_bash", json.dumps({"command": "echo hello"}))
        check("echo", "hello" in r, r)
        r = await manager.execute("run_bash", json.dumps({"command": "expr 3 + 5"}))
        check("expr", "8" in r, r)
        r = await manager.execute("run_bash", json.dumps({"command": "cat /etc/passwd"}))
        check("absolute path blocked", "Error" in r, r)
        r = await manager.execute(
            "run_bash", json.dumps({"command": "mkdir doomed && rm -r doomed && test ! -e doomed"})
        )
        check("rm relative directory allowed", "[exit code: 0]" in r, r)
        r = await manager.execute("run_bash", json.dumps({"command": "rm -rf ."}))
        check("rm current directory blocked", "refusing to delete unsafe target" in r, r)
        r = await manager.execute("run_bash", json.dumps({"command": "rm -rf *"}))
        check("rm wildcard blocked", "wildcard deletion targets" in r, r)

    finally:
        await manager.close()

    # ── filesystem host mode tests (separate manager) ──
    print("\n── filesystem symlink bypass ──")
    tmpdir = tempfile.mkdtemp(prefix="mcp_test_")
    try:
        ws = os.path.join(tmpdir, "ws")
        outside = os.path.join(tmpdir, "outside")
        os.makedirs(ws)
        os.makedirs(outside)

        with open(os.path.join(outside, "secret.txt"), "w") as f:
            f.write("you should not see this")
        os.symlink(outside, os.path.join(ws, "escape"))

        mgr = MCPToolManager(
            [
                {
                    "name": "fs",
                    "command": sys.executable,
                    "args": ["-m", "core.mcp.servers.filesystem_server", "--mode", "host", "--workspace", ws],
                }
            ]
        )
        await mgr.connect()
        try:
            r = await mgr.execute("read_file", json.dumps({"path": f"{ws}/escape/secret.txt"}))
            check("symlink blocked", "Error" in r or "outside" in r.lower(), r)

            good = os.path.join(ws, "good.txt")
            with open(good, "w") as f:
                f.write("workspace content")
            r = await mgr.execute("read_file", json.dumps({"path": good}))
            check("workspace read", "workspace content" in r, r)
        finally:
            await mgr.close()

        # Host write test
        print("\n── filesystem host write ──")
        host_dir = tempfile.mkdtemp(prefix="mcp_host_")
        try:
            mgr = MCPToolManager(
                [
                    {
                        "name": "fs",
                        "command": sys.executable,
                        "args": ["-m", "core.mcp.servers.filesystem_server", "--mode", "host", "--workspace", host_dir],
                    }
                ]
            )
            await mgr.connect()
            try:
                test_file = os.path.join(host_dir, "out.txt")
                r = await mgr.execute("write_file", json.dumps({"path": test_file, "content": "hi"}))
                check("host write allowed", "Successfully wrote" in r, r)
                r = await mgr.execute("write_file", json.dumps({"path": "/tmp/bad.txt", "content": "x"}))
                check("host write blocked", "Error" in r, r)
            finally:
                await mgr.close()
        finally:
            import shutil

            shutil.rmtree(host_dir, ignore_errors=True)
    finally:
        import shutil

        shutil.rmtree(tmpdir, ignore_errors=True)

    print(f"\n{'=' * 40}")
    print(f"Results: {passed}/{total} passed")
    if passed < total:
        print(f"FAILED: {total - passed} test(s)")
        sys.exit(1)
    else:
        print("All MCP tests passed.")


if __name__ == "__main__":
    asyncio.run(run_tests())
