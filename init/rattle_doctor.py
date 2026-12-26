"""Check local RattleStack setup without running programs or contacting a registry."""
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys

import rattle_lock


def register(sub):
    cli = sub.add_parser("doctor", allow_abbrev=False, description=__doc__,
                         help="check offline tools, native prerequisites and an optional project")
    # The top-level CLI defaults --project to "." for other commands. Inspect only an explicit path.
    cli.add_argument("--project", dest="doctor_project", type=Path, action="append", metavar="DIR",
                     help="check one project directory and any existing rattle.lock")
    cli.add_argument("--locked", action="store_true", help="require --project and both project locks")
    cli.add_argument("--require-build", action="store_true", help="require native Linux build prerequisites")
    cli.add_argument("--json", action="store_true", help="print a single machine-readable report")


def _host():
    system = {"linux": "Linux", "darwin": "macOS", "win32": "Windows"}.get(sys.platform, "other")
    # Some platform helpers invoke external programs. Use kernel data or Python's own build ID.
    machine = os.uname().machine.lower() if hasattr(os, "uname") else ""
    if system == "Windows":
        machine = "amd64" if "AMD64" in sys.version else "arm64" if "ARM64" in sys.version else ""
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}
    return system, arch.get(machine, "other"), sys.version_info[:3]


def _avx2():
    try:
        with Path("/proc/cpuinfo").open(encoding="ascii", errors="ignore") as stream:
            flags = [line.partition(":")[2].split() for line in stream
                     if line.partition(":")[0].strip() == "flags"]
    except OSError:
        return None
    return all("avx2" in row for row in flags) if flags else None


def _toolchain():
    home = os.getenv("RATTLE_HOME")
    if not home or not Path(home).is_absolute():
        return "missing", "Set RATTLE_HOME to the absolute parent of the built rattle directory."
    module = Path(home) / "rattle"
    compiler = module / "build" / "rattle"
    try:
        if not (module / "MODULE.bazel").is_file():
            return "missing", "Check RATTLE_HOME. Its rattle/MODULE.bazel file was not found."
        if not compiler.is_file() or not os.access(compiler, os.X_OK):
            return "missing", "Use a built toolchain with an executable rattle/build/rattle."
    except OSError:
        return "unknown", "Check permissions on the RATTLE_HOME toolchain."
    return "ok", "RATTLE_HOME contains the module and an executable compiler file."


def _check(key, status, message):
    return {"id": key, "status": status, "message": message}


def _system_checks(system, arch, version):
    python_ok = version >= (3, 11)
    linux = system == "Linux" and arch == "x86_64"
    yield _check("python", "ok" if python_ok else "unsupported",
                 "Python meets the 3.11 minimum." if python_ok else "Use Python 3.11 or newer.")
    yield _check("platform", "ok" if linux else "unsupported",
                 "Linux x86-64 detected." if linux else "Run native builds on x86-64 Linux with AVX2.")
    avx2 = _avx2() if linux else None
    if not linux:
        yield _check("avx2", "skipped", "Check AVX2 on the Linux build host.")
    elif avx2 is None:
        yield _check("avx2", "unknown", "Linux CPU flags are unavailable. Confirm AVX2 on the build host.")
    elif avx2:
        yield _check("avx2", "ok", "Linux reports AVX2.")
    else:
        yield _check("avx2", "missing", "Choose a Linux host that exposes AVX2 on every CPU.")
    if shutil.which("bazel"):
        yield _check("bazel", "ok", "Found bazel on PATH. The tested version is 9.3.1.")
    else:
        yield _check("bazel", "missing", "On the build host, put Bazel 9.3.1 or Bazelisk named bazel on PATH.")
    if not linux:
        yield _check("gcc", "skipped", "GCC is needed on the Linux build host.")
    elif shutil.which("gcc"):
        yield _check("gcc", "ok", "Found gcc on PATH.")
    else:
        yield _check("gcc", "missing", "Install GCC on the build host and put gcc on PATH.")
    yield _check("rattle_home", *_toolchain())


def _physical_memory():
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return None
    return pages * page_size if pages > 0 and page_size > 0 else None


def _mount_path(value):
    # mountinfo octal-escapes whitespace and backslashes in paths.
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)


def _cgroup_memory():
    try:
        memberships = Path("/proc/self/cgroup").read_text().splitlines()
        mounts = Path("/proc/self/mountinfo").read_text().splitlines()
    except (OSError, UnicodeError):
        return None
    unlimited_v1 = 1 << 60  # The kernel's effectively unlimited v1 value is near LONG_MAX.
    files = {"cgroup2": "memory.max", "cgroup": "memory.limit_in_bytes"}
    groups = {}
    for entry in memberships:
        parts = entry.split(":", 2)
        if len(parts) != 3:
            continue
        hierarchy, controllers, group = parts
        if hierarchy == "0" and not controllers:
            groups["cgroup2"] = PurePosixPath(group)
        elif "memory" in controllers.split(","):
            groups["cgroup"] = PurePosixPath(group)

    limits = []
    for row in mounts:
        left, separator, right = row.partition(" - ")
        fields, fs = left.split(), right.split()
        if not separator or len(fields) < 5 or len(fs) < 3 or fs[0] not in groups:
            continue
        kind = fs[0]
        if kind == "cgroup" and "memory" not in fs[2].split(","):
            continue
        group = groups[kind]
        root = PurePosixPath(_mount_path(fields[3]))
        if not group.is_absolute() or ".." in group.parts:
            continue
        if group.is_relative_to(root):
            relative = group.relative_to(root)
        elif group == PurePosixPath("/"):
            relative = PurePosixPath(".")
        else:
            continue
        mount = Path(_mount_path(fields[4]))
        for folder in (relative, *relative.parents):
            try:
                limit = int((mount / folder / files[kind]).read_text())
            except (OSError, ValueError):
                continue  # Includes absent controllers, unreadable limits and v2 "max".
            if limit >= 0 and (kind == "cgroup2" or limit < unlimited_v1):
                limits.append(limit)
    return min(limits, default=None)


def _scratch_free(system):
    candidates = [os.environ.get(name) for name in ("TMPDIR", "TEMP", "TMP")]
    if system != "Windows":
        candidates.extend(("/tmp", "/var/tmp", "/usr/tmp"))
    for path in candidates:
        try:
            if path and Path(path).is_dir():
                return shutil.disk_usage(path).free
        except OSError:
            return None
    return None


def _resources(system):
    host = _physical_memory()
    limit = _cgroup_memory() if system == "Linux" else None
    values = [value for value in (host, limit) if value is not None]
    memory = min(values, default=None)
    disk = _scratch_free(system)
    for key, label, amount in (("memory", "Effective memory", memory),
                               ("scratch_disk", "Temporary filesystem free space", disk)):
        row = _check(key, "info" if amount is not None else "unknown",
                     f"{label}: {amount / (1 << 30):.2f} GiB." if amount is not None else
                     f"{label}: unavailable.")
        row["bytes"] = amount
        yield row


def _entry(path, *, directory=False, nonempty=False):
    """Only inspect metadata. Reject links, special files and Windows reparse points."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "invalid"
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "invalid"
    if directory:
        valid = stat.S_ISDIR(info.st_mode)
    else:
        valid = stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and (not nonempty or info.st_size > 0)
    return "ok" if valid else "invalid"


def _project(root, locked, checks):
    def problem(key, message):
        checks.append(_check(key, "invalid", message))
        return {"status": "attention", "layout": "unknown"}

    if _entry(root, directory=True) != "ok" or _entry(root / "MODULE.bazel") != "ok":
        return problem("project", "Select a real project root containing a regular MODULE.bazel.")
    if _entry(root / rattle_lock.PENDING) != "missing":
        return problem("project", "A package edit is unfinished. Review it and repeat the original edit command.")
    lock = _entry(root / "rattle.lock")
    project = {"layout": "custom", "status": "ok"}
    if lock == "missing":
        message = ("Locked checks need rattle.lock. Restore the reviewed project lock first." if locked else
                   "No rattle.lock. Replace //path:name with your target for a custom preview.")
        checks.append(_check("rattle_lock", "missing" if locked else "skipped", message))
        if locked:
            project["status"] = "attention"
    elif lock != "ok":
        return problem("rattle_lock", "Use a regular rattle.lock without symbolic or hard links.")
    else:
        try:
            summary = rattle_lock.check_project(root)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            # Lock diagnostics can contain local paths, URLs or user-controlled project names.
            return problem("rattle_lock", "The lock, build files or vendored sources failed validation. "
                           "Review rattle-lock --check locally.")
        project.update(layout="generated", direct_targets=len(summary["direct"]),
                       vendored_files=summary["vendored_files"])
        checks.append(_check("rattle_lock", "ok",
                             "rattle.lock matches generated build files and any vendored dependencies."))
        for folder, filename in (("src", "lib.rt"), ("proofs", "Lib.antt")):
            if (_entry(root / folder, directory=True) != "ok"
                    or _entry(root / folder / filename) != "ok"):
                return problem("layout", f"Restore the generated project's regular {folder}/{filename} file.")
        checks.append(_check("layout", "ok", "Found the library source and proof entry files."))

    bazel_lock = _entry(root / "MODULE.bazel.lock", nonempty=True)
    project["bazel_lock"] = bazel_lock
    if bazel_lock == "ok":
        message = "MODULE.bazel.lock is present. Only Bazel can check its resolution."
    elif bazel_lock == "missing":
        message = "A first trusted build with rattle-check can create MODULE.bazel.lock."
    else:
        message = "Use a nonempty regular MODULE.bazel.lock without symbolic or hard links."
    checks.append(_check("bazel_lock", bazel_lock, message))
    if bazel_lock == "invalid" or (locked and bazel_lock == "missing"):
        project["status"] = "attention"
    return project


def diagnose(root=None, *, locked=False, require_build=False):
    system, arch, version = _host()
    checks = list(_system_checks(system, arch, version))
    offline = version >= (3, 11)
    native = all(row["status"] == "ok" for row in checks)
    checks.extend(_resources(system))
    project = _project(root, locked, checks) if root is not None else None
    ready = (offline and (native or not require_build)
             and (project is None or project["status"] == "ok"))
    steps = []
    if offline:
        if project is None:
            steps.extend(["rattle-init --list", "rattle-init demo --with binary --dry-run"])
        elif project["status"] == "ok" and project["layout"] == "generated":
            command = "rattle-check --locked" if locked else "rattle-check"
            steps.extend(["rattle-lock --check", command + " --dry-run"])
            if native:
                steps.append(command)
        elif project["status"] == "ok":
            steps.append("rattle-check --target //path:name --dry-run")
    return {
        "schema": "rattle-stack-doctor/1", "status": "ok" if ready else "attention",
        "exit_code": 0 if ready else 1, "require_build": require_build, "locked": locked,
        "host": {"system": system, "architecture": arch, "python": ".".join(map(str, version))},
        "offline_ready": offline, "native_prerequisites": native, "project": project,
        "checks": checks, "next_commands": steps,
        "scope": "No build or network access. Resource estimates do not establish build capacity. Tool versions and proofs were not checked.",
    }


def error_report(message):
    return {"schema": "rattle-stack-doctor/1", "status": "usage_error", "exit_code": 2, "error": message}


def run(args):
    projects = args.doctor_project or []
    error = None
    if getattr(args, "index", None):
        error = "Omit --index. Doctor works offline without a registry."
    elif len(projects) > 1:
        error = "Use --project once."
    elif args.locked and not projects:
        error = "Use --locked with --project DIR."
    if error:
        report = error_report(error)
    else:
        report = diagnose(projects[0] if projects else None, locked=args.locked, require_build=args.require_build)
    if args.json:
        print(json.dumps(report))
    elif error:
        print(f"rattle-stack doctor: {error}", file=sys.stderr)
    else:
        host = report["host"]
        print(f"RattleStack doctor  {host['system']} {host['architecture']}  Python {host['python']}")
        if report["offline_ready"]:
            print("You can create projects, inspect packages and preview builds offline.")
        print("Native prerequisites found." if report["native_prerequisites"] else "Native builds need setup.")
        for row in report["checks"]:
            print(f"  {row['status']:11} {row['message']}")
        if report["project"] is None:
            print("To inspect a project, run rattle-stack doctor --project . from its root.")
        if report["next_commands"]:
            print("Next commands" if not projects else "Next commands in the trusted project root")
            for command in report["next_commands"]:
                print("  " + command)
        print("Requested checks passed." if not report["exit_code"] else "Requested checks need attention.")
        print(report["scope"])
    return report["exit_code"]
