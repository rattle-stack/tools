"""Keep init/server.json, the plugin and the package metadata on one version.

With --published, also confirm that PyPI serves that version and that its
description carries the registry's ownership line. Reads data only.
"""
import argparse
import json
from pathlib import Path
import re
import sys
import tomllib
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def local():
    server = json.loads((ROOT / "init/server.json").read_text(encoding="utf-8"))
    project = tomllib.loads((ROOT / "init/pyproject.toml").read_text(encoding="utf-8"))["project"]
    version, name = project["version"], server["name"]
    if not re.fullmatch(r"io\.github\.rattle-stack/[a-z0-9._-]+", name):
        raise ValueError("The server name must stay in the io.github.rattle-stack namespace")
    if len(server["description"]) > 100:
        raise ValueError("The registry accepts descriptions up to 100 characters")
    (package,) = server["packages"]
    pin = f"{project['name']}[mcp]=={version}"
    expected = {
        "server.json version": (server["version"], version),
        "package identifier": (package["identifier"], project["name"]),
        "package version": (package["version"], version),
        "runtime arguments": ([a.get("value") for a in package["runtimeArguments"]], [pin]),
        "first package argument": (package["packageArguments"][0], {"type": "positional", "value": "mcp"}),
    }
    if "mcp" not in project["optional-dependencies"]:
        raise ValueError("The mcp extra is missing")
    marker = f"<!-- mcp-name: {name} -->"
    readme = (ROOT / "init" / project["readme"]).read_text(encoding="utf-8")
    if readme.count("mcp-name:") != 1 or marker not in readme.splitlines():
        raise ValueError("init/README.md needs exactly one ownership line for " + name)
    plugin = json.loads((ROOT / "plugin/.claude-plugin/plugin.json").read_text(encoding="utf-8"))
    launch = json.loads((ROOT / "plugin/.mcp.json").read_text(encoding="utf-8"))["mcpServers"]["rattlestack"]
    expected["plugin version"] = (plugin["version"], version)
    expected["plugin launch"] = ([launch["command"], *launch["args"]], [
        "uvx", "--with", pin, f"{project['name']}@{version}", "mcp", "--root", "${CLAUDE_PROJECT_DIR}"])
    (entry,) = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))["plugins"]
    expected["marketplace entry"] = ((entry["name"], entry["source"]), (plugin["name"], "./plugin"))
    skill = (ROOT / "plugin/skills/libraries/SKILL.md").read_text(encoding="utf-8")
    expected["skill install line"] = (f'"{project["name"]}=={version}"' in skill, True)
    for label, (found, wanted) in expected.items():
        if found != wanted:
            raise ValueError(f"{label}: found {found!r}, expected {wanted!r}")
    return project["name"], version, name


def published(package, version, name):
    url = f"https://pypi.org/pypi/{package}/{version}/json"
    with urlopen(Request(url, headers={"User-Agent": "rattlestack-server-json-check"}), timeout=20) as response:
        info = json.load(response)["info"]
    if info["version"] != version:
        raise ValueError("PyPI returned another version")
    if not re.search(r"mcp-name: " + re.escape(name) + r"(\s|-->|<|$)", info["description"] or ""):
        raise ValueError(f"The PyPI description of {package} {version} has no ownership line for {name}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--published", action="store_true", help="also read the version's public PyPI metadata")
    args = parser.parse_args(argv)
    try:
        package, version, name = local()
        if args.published:
            published(package, version, name)
    except (OSError, ValueError, KeyError) as error:
        print(f"check_server_json: {error}", file=sys.stderr)
        return 1
    print(f"{name} {version} matches {package}, the plugin and the skill" + (" and PyPI" if args.published else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
