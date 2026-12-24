"""Exercise an installed server over a real stdio pipe, with no model or external service."""

import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from mcp import Client, StdioServerParameters

from upgrade_consumer import release, snapshot


TOOLS = Path(__file__).resolve().parents[1]
EXPECTED = {"workspace", "project", "why", "search", "package", "contracts", "diff",
            "preview", "model", "proof_goals"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def prepare(base):
    scripts = Path(sys.executable).parent
    os.environ["PATH"] = str(scripts) + os.pathsep + os.environ.get("PATH", "")
    program = shutil.which("rattle-stack")
    require(program and Path(program).parent.samefile(scripts), "Install rattle-init[mcp] in this environment first")
    subprocess.run([program, "setup", "client", "--with", "frames", "--no-workflow"],
                   cwd=base, capture_output=True, check=True)
    root = base / "client"
    subprocess.run([program, "demo", "--out", "game"], cwd=root, capture_output=True, check=True)
    shutil.copyfile(TOOLS / "goals/fixtures/distance.log", root / "proof.log")
    for name, ver in (("before", "1.0.0"), ("after", "2.0.0")):
        release(root, name, ver)
    args = ["mcp", "--root", str(root)]
    for name in ("game/machine.json", "game/broken.json", "game/fixed.json", "proof.log",
                 "before/library/src/lib.rt", "after/library/src/lib.rt"):
        args.extend(["--input", name])
    for side, ver in (("before", "1.0.0"), ("after", "2.0.0")):
        args.extend(["--release", side, side + "/release/catalog.json",
                     f"{side}/release/reservation_api-{ver}.zip"])
    # Deliberately leave src/lib.rt outside the allowlist.
    return root, StdioServerParameters(command=program, args=args, cwd=base)


async def exercise(root, params):
    original = snapshot(root)
    async with Client(params, read_timeout_seconds=20) as client:
        listing = await client.list_tools()
        require({tool.name for tool in listing.tools} == {"rattle_" + key for key in EXPECTED}, "Tool list differs")
        for tool in listing.tools:
            flags = tool.annotations
            require(flags and flags.read_only_hint and flags.idempotent_hint
                    and flags.open_world_hint is False and flags.destructive_hint is False, "Check tool hints")

        async def call(operation, **kwargs):
            reply = await client.call_tool("rattle_" + operation, kwargs)
            require(not reply.is_error and isinstance(reply.structured_content, dict), f"Bad {operation} reply")
            return reply.structured_content

        scope = await call("workspace")
        require(scope["project"] == "client" and len(scope["inputs"]) == 6, "Wrong scope")
        require((await call("project"))["direct"] == ["frames"], "Wrong module")
        require((await call("why", library="bytes"))["paths"] == [["frames", "binary", "bytes"]],
                "Missing transitive path")
        require((await call("search", query="queue"))["results"][0]["id"] == "core-queue", "Search failed")
        require((await call("package", selector="core-matrix"))["dependencies"] == ["linear"], "Wrong edges")
        old, new = "before/library/src/lib.rt", "after/library/src/lib.rt"
        header = await call("contracts", source=old, name="reserve")
        require(header["count"] == 1 and "≤ 16" in header["functions"][0]["declaration"], "Missing declaration")
        for review in (await call("diff", before=old, after=new),
                       await call("preview", before="before", after="after")):
            change, = review["functions"]["changes"]
            require(change["fields"] == ["requires", "ensures"], "Missing changed promise")
        fail = await call("model", machine="game/machine.json", observed="game/broken.json")
        require(fail["status"] == "failed" and fail["violations"][0]["replay"] ==
                ["left", "right", "claim", "claim"], "Wrong shortest replay")
        fixed = await call("model", machine="game/machine.json", observed="game/fixed.json")
        require(fixed["status"] == "passed" and fixed["checked_pairs"] == 16, "Repaired model failed")
        log = await call("proof_goals", log="proof.log")
        require(log["build_status"] == "unknown" and log["goals"][0]["function"] == "distance",
                "Incorrect proof diagnostics")
        for forbidden in ("src/lib.rt", "../unlisted.rt", str(root / old)):
            reply = await client.call_tool("rattle_contracts", {"source": forbidden})
            require(reply.is_error, "Unlisted input was accepted")
        require(await call("workspace") == scope, "Server changed scope")
    require(original == snapshot(root), "An MCP tool wrote to the project")
    print("MCP stdio verified all ten tools, both replays, three refused reads and the unchanged project.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="rattle-stdio-") as folder:
        asyncio.run(exercise(*prepare(Path(folder).resolve())))
