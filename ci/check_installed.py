"""Verify the wheel metadata and independent command entry points."""
from importlib.metadata import distribution
from pathlib import Path
import subprocess
import tomllib

def equal(actual, expected, message):
    """Keep checks active even if the environment runs Python in optimized mode."""
    if actual != expected:
        raise ValueError(message)


root = Path(__file__).resolve().parents[1]
for tool in ("contracts", "goals", "init"):
    folder = root / tool
    config = tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))
    meta = config["project"]
    pkg = distribution("rattle-" + tool)
    equal(pkg.version, meta["version"], f"Unexpected version for {tool}")
    equal(pkg.metadata["License-Expression"], "Apache-2.0", f"Check license for {tool}")
    equal(set(pkg.metadata.get_all("License-File") or []), {"LICENSE", "NOTICE"}, "Missing license files")
    if tool == "init":
        equal(sorted(pkg.metadata.get_all("Provides-Extra")), ["mcp", "preview"], "Unexpected extras")
        for file in (folder / "examples/reward_game").iterdir():
            if file.suffix in {".py", ".json", ".md"}:
                equal(pkg.locate_file(f"rattle_demo_data/{file.name}").read_bytes(), file.read_bytes(),
                      f"Incorrect demo resource {file.name}")
        deps = [r.replace(" ", "").replace("'", '"') for r in (pkg.requires or [])]
        expected = [f'{dep};extra=="{extra}"' for extra, group in meta["optional-dependencies"].items()
                    for dep in group]
        equal(sorted(deps), sorted(expected), "Unexpected or nonoptional dependency in Init")
        for reader in ("rattle-contracts", "rattle-goals"):
            if reader + "==" + distribution(reader).version not in meta["optional-dependencies"]["mcp"]:
                raise ValueError(f"Wrong MCP companion package {reader}")
    else:
        equal(pkg.requires or [], [], f"Unexpected dependencies in {tool}")
    for name in ("LICENSE", "NOTICE"):
        equal(pkg.read_text(f"licenses/{name}"), (folder / name).read_text(encoding="utf-8"),
              f"Incorrect {tool} {name} contents")
    equal((folder / "LICENSE").read_bytes(), (root / "LICENSE").read_bytes(), "Diverging project license")
    for module in config["tool"]["setuptools"]["py-modules"]:
        filename = module + ".py"
        equal(pkg.locate_file(filename).read_bytes(), (folder / filename).read_bytes(), f"Changed wheel file {filename}")
    commands = {e.name: e for e in pkg.entry_points if e.group == "console_scripts"}
    expected = {"rattle-" + tool}
    if tool == "init":
        expected.update(("rattle-add", "rattle-check", "rattle-pack", "rattle-lock", "rattle-stack"))
    equal(set(commands), expected, f"Incorrect commands in {tool}")
    for name, command in commands.items():
        equal(command.value, meta["scripts"][name], f"Unexpected entry point for {name}")
        if not callable(command.load()):
            raise TypeError(f"Missing launcher for {name}")
        if tool == "init":
            reported = subprocess.check_output([name, "--version"], text=True).strip()
            equal(reported, f"{name} {pkg.version}", f"Wrong version from {name}")
        print(name, pkg.version, "verified")
