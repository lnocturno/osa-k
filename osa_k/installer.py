#!/usr/bin/env python3
"""Install and query kernel analysis tools on Fedora.

Run as the account that will use the tools. Only DNF needs sudo.
Install also updates existing builds. Rebuild forces fresh source builds.
The active links and logs live under ~/.local/share/osa-k.
"""

import argparse
import collections
import datetime
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MIN_PYTHON = (3, 14)

ROOT = Path.home() / ".local/share/osa-k"
BIN = ROOT / "bin"
BUILDS = ROOT / "builds"
KERNEL = platform.release()
RPM_CPP = Path("/usr/bin/cppcheck")
URLS = {
    "smatch": "https://github.com/error27/smatch.git",
    "sparse": "https://github.com/bvanassche/sparse.git",
    "spatch": "https://github.com/coccinelle/coccinelle.git",
}
FEDORA_REPOS = ["--repo=fedora", "--repo=updates"]
DEPS = """
git make gcc pkgconf-pkg-config sqlite sqlite-devel openssl-devel perl
perl-DBD-SQLite perl-Try-Tiny autoconf automake libtool chrpath diffutils
ocaml ocaml-findlib-devel ocaml-ocamldoc ocaml-menhir ocaml-num-devel
ocaml-parmap-devel ocaml-stdcompat-devel ocaml-pyml-devel pcre2-devel python3-devel
""".split()


# Only diagnostic markers are summarized. Command exit status decides success.
WARN = re.compile(r"(?:^|:\s*)warning(?:\s+\d+(?:\s+\[[^]]+\])?)?:|^Makefile:\d+: ", re.I)
NOTE = re.compile(r"^Makefile:\d+: .*disabling test-inspect$|^configure: WARNING: hevea not detected", re.I)
ERROR = re.compile(r"(?:^|:\s*)(?:error(?:\s+\d+)?|fatal(?: error)?):|^make(?:\[\d+\])?: \*\*\*", re.I)


class BuildLog:
    def __init__(self):
        logs = ROOT / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir = Path(tempfile.mkdtemp(prefix=stamp + "-", dir=logs))
        self.steps = 0
        self.warnings = 0
        self.notes = 0
        self.error_markers = 0
        print(f"Full logs: {self.dir}", flush=True)

    @staticmethod
    def run_step(title, args, path, started, cwd, env):
        with path.open("w") as stream:
            print(f"$ {shlex.join(map(str, args))}\ncwd: {cwd or Path.cwd()}", file=stream, flush=True)
            own_group = args[0] != "sudo"
            with subprocess.Popen(args, cwd=cwd, env={**os.environ, **(env or {}), "LC_ALL": "C"},
                                  start_new_session=own_group,
                                  stdout=stream, stderr=subprocess.STDOUT) as proc:
                try:
                    while True:
                        try:
                            rc = proc.wait(timeout=30)
                            break
                        except subprocess.TimeoutExpired:
                            elapsed = int(time.monotonic() - started)
                            print(f"        {title}: running ({elapsed}s), log {path.name}", flush=True)
                except KeyboardInterrupt:
                    if own_group:
                        try:
                            os.killpg(proc.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                    else:
                        proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        if own_group:
                            os.killpg(proc.pid, signal.SIGKILL)
                        else:
                            proc.kill()
                    print(f"  INTERRUPTED  {title}; log: {path}", file=sys.stderr)
                    raise
        return rc

    @staticmethod
    def diagnostics(path):
        warnings, notes, errors = [], [], []
        tail = collections.deque(maxlen=14)
        with path.open(errors="replace") as stream:
            for line in stream:
                text = line.strip()
                if NOTE.search(text):
                    notes.append(text)
                elif ERROR.search(text):
                    errors.append(text)
                elif WARN.search(text):
                    warnings.append(text)
                if text:
                    tail.append(text)
        return warnings, notes, errors, tail

    def summarize(self, path, warnings, notes, errors):
        for label, lines in [("WARN", warnings), ("NOTE", notes), ("ERROR", errors)]:
            unique = list(dict.fromkeys(lines))
            for text in unique[:3]:
                print(f"        {label}  {text}", flush=True)
            if len(unique) > 3:
                print(f"        ... {len(unique) - 3} more in diagnostics.log", flush=True)
        if warnings or notes or errors:
            with (self.dir / "diagnostics.log").open("a") as diagnostics:
                print(f"\n[{path.name}]", *warnings, *notes, *errors, sep="\n", file=diagnostics)

    def step(self, title, *args, cwd=None, env=None):
        self.steps += 1
        stem = f"{self.steps:02}-{title.replace(' ', '-')}"
        path = self.dir / (stem + ".log")
        print(f"  RUN   {title}  [{path.name}]", flush=True)
        started = time.monotonic()
        rc = self.run_step(title, args, path, started, cwd, env)

        warnings, notes, errors, tail = self.diagnostics(path)
        self.warnings += len(warnings)
        self.notes += len(notes)
        self.error_markers += len(errors)
        elapsed = int(time.monotonic() - started)
        print(f"  {'FAIL' if rc else 'OK':5} {title}  {elapsed}s  |  warnings {len(warnings)}, "
              f"notices {len(notes)}" + (f", error markers {len(errors)}" if errors else ""), flush=True)
        self.summarize(path, warnings, notes, errors)
        if rc:
            if cwd and title.endswith(" configure") and (cwd / "config.log").is_file():
                shutil.copyfile(cwd / "config.log", self.dir / (stem + "-config.log"))
            print("        Error context:", file=sys.stderr)
            for line in dict.fromkeys(errors[:8] + list(tail)):
                print(f"        {line}", file=sys.stderr)
            raise RuntimeError(f"{title} failed (exit {rc}). Full log: {path}")


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def kernel_script():
    for tree in (Path("/lib/modules") / KERNEL / "build",
                 Path("/lib/modules") / KERNEL / "source",
                 Path("/usr/src/kernels") / KERNEL):
        script = tree / "scripts/checkpatch.pl"
        if script.is_file() and os.access(script, os.X_OK):
            return script.resolve()
    return None


def master_commit(name):
    result = output("git", "ls-remote", "--exit-code", URLS[name], "refs/heads/master")
    sha, ref = result.split()
    if ref != "refs/heads/master" or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise ValueError(f"{name}: unexpected Git reply: {result}")
    return sha


def source_dir(name):
    binary = (BIN / name).resolve()
    if not binary.is_file() or not binary.is_relative_to(BUILDS):
        return None
    # Both src/<tool> and prefix/bin/spatch share the build's source checkout.
    return BUILDS / binary.relative_to(BUILDS).parts[0] / "src"


def link(name, executable):
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise RuntimeError(f"{name}: missing executable {executable}")
    dest = BIN / name
    if dest.exists() and not dest.is_symlink():
        raise RuntimeError(f"Refusing to replace existing file {dest}")
    with tempfile.TemporaryDirectory(dir=BIN) as scratch:
        staged = Path(scratch) / name
        staged.symlink_to(executable)
        staged.replace(dest)


def version(executable):
    proc = subprocess.run([executable, "--version"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace", timeout=20, check=True)
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError(f"{executable} --version returned no output")
    if executable.name in ("checkpatch.pl", "clang-tidy"):
        for line in lines:
            if re.search(r"\bversion:?\s+\d", line, re.IGNORECASE):
                return line
    return lines[0]


def build(name, revision, jobs, log):
    work = Path(tempfile.mkdtemp(prefix=f"{name}-{revision[:12]}-", dir=BUILDS))
    src = work / "src"
    prefix = work / "prefix"
    binary = prefix / "bin/spatch" if name == "spatch" else src / name
    try:
        # Their makefiles try git describe; tagless forks also need the SHA in status.
        depth = ["--depth=1"] if name == "spatch" else []
        log.step(f"{name} fetch", "git", "clone", *depth, "--single-branch", "--branch=master",
                 URLS[name], src)
        if output("git", "-C", src, "rev-parse", "HEAD") != revision:
            raise RuntimeError(f"{name}: master moved during fetch; rerun install")
        if name == "spatch":
            log.step("spatch autogen", "./autogen", cwd=src)
            log.step("spatch configure", "./configure", f"--prefix={prefix}", "--enable-ocaml",
                     "--enable-python", "--with-python=/usr/bin/python3", "--without-bash-completion", cwd=src)
            log.step("spatch compile", "make", f"-j{jobs}", cwd=src)
            log.step("spatch install", "make", "install", cwd=src)
        else:
            # Use an environment default so the upstream makefile can append its flags.
            log.step(f"{name} compile", "make", f"-j{jobs}", name, cwd=src,
                     env={"CFLAGS": "-O2 -g -std=gnu99"})
            if name == "smatch" and not (src / "smatch_data/kernel.unreachable.turn_off").is_file():
                raise RuntimeError("Missing Smatch kernel data in the checkout")
        print(f"  BUILT {name}: {version(binary)}  [master {revision[:12]}]", flush=True)
        link(name, binary)
    except BaseException:
        # Only this invocation's unused build is disposable.
        if (BIN / name).resolve() != binary:
            shutil.rmtree(work)
        raise


def rpm_owner(executable):
    if not shutil.which("rpm"):
        return None
    proc = subprocess.run(["rpm", "-qf", str(executable)], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def tool_origin(name, binary):
    src = source_dir(name) if name in URLS else None
    revision = output("git", "-C", src, "rev-parse", "HEAD") if src else ""
    owner = None if src else rpm_owner(binary.resolve())
    origin = f"Git master {revision[:12]}" if src else "Fedora RPM" if owner else "system"
    if name == "checkpatch.pl" and binary.resolve() == kernel_script():
        origin = "running kernel"
    return origin, src, revision, owner


def print_details(name, binary, src, revision, owner, value):
    print(f"  file: {binary.resolve()}")
    if src:
        print(f"  source: {URLS[name]} @ {revision}")
    if owner:
        print(f"  rpm: {owner}")
    if value != value.split(" compiled with ")[0]:
        print(f"  build: {value}")


def inventory(details=False):
    print(f"\n{platform.node()}  |  kernel {KERNEL}\nManaged tools: {BIN}")
    print(f"\n{'TOOL':13} {'VERSION':27} {'SOURCE':25} SHELL LOOKUP")
    need_path = False
    for name in (*URLS, "cppcheck", "checkpatch.pl"):
        selected = BIN / name
        actual = shutil.which(name)
        fallback = kernel_script() if name == "checkpatch.pl" else None
        binary = selected if selected.is_file() else Path(actual) if actual else fallback
        if not binary:
            print(f"{name:13} {'missing':27} {'-':25} -")
            continue
        origin, src, revision, owner = tool_origin(name, binary)
        active = bool(actual and Path(actual).resolve() == binary.resolve())
        if not selected.is_file():
            origin += " (unmanaged)"
        elif not active:
            need_path = True
        lookup = actual if not active else "active"
        value = version(binary)
        value = re.sub(r"^(?:Cppcheck |Version: |spatch version )", "", value, flags=re.I)
        print(f"{name:13} {value.split(' compiled with ')[0]:27} {origin:25} {lookup or 'missing'}")
        if details:
            print_details(name, binary, src, revision, owner, value)
    if need_path:
        print(f'\nSelect the installed versions in this shell: export PATH={shlex.quote(str(BIN))}:"$PATH"')
    if details:
        print("\nOther tools on PATH:")
        for name in ("clang-tidy", "clang", "gcc"):
            actual = shutil.which(name)
            print(f"  {name}: {version(Path(actual))}  [{actual}]" if actual
                  else f"  {name}: not installed (optional)")


def check_updates(details=False):
    print(f"{'TOOL':13} {'STATE':17} INSTALLED / AVAILABLE", flush=True)
    for name in URLS:
        src = source_dir(name)
        installed = output("git", "-C", src, "rev-parse", "HEAD") if src else None
        remote = master_commit(name)
        tip = remote if details else remote[:12]
        if installed == remote:
            state, detail = "current", f"master {tip}"
        elif installed:
            state, detail = "update available", f"{installed if details else installed[:12]} -> {tip}"
        else:
            state, detail = "not managed", f"master {tip} available"
        print(f"{name:13} {state:17} {detail}", flush=True)
    desired = kernel_script()
    selected = (BIN / "checkpatch.pl").resolve()
    state = "missing" if not desired else "current" if desired == selected else "install needed"
    print(f"{'checkpatch.pl':13} {state:17} kernel {KERNEL}", flush=True)
    if not RPM_CPP.is_file():
        print(f"{'cppcheck':13} {'missing':17} Fedora RPM", flush=True)
        print(output("dnf", "-q", "--refresh", *FEDORA_REPOS, "list", "--available", "cppcheck"))
    else:
        query = "check-upgrade" if shutil.which("dnf5") else "check-update"
        result = subprocess.run(["dnf", "-q", "--refresh", *FEDORA_REPOS, query, "cppcheck"],
                                stdout=subprocess.PIPE, text=True)
        if result.returncode not in (0, 100):
            if result.stdout:
                print(result.stdout.rstrip(), file=sys.stderr)
            result.check_returncode()
        state = "update available" if result.returncode == 100 else "current"
        print(f"{'cppcheck':13} {state:17} {rpm_owner(RPM_CPP)}")
        if result.stdout.strip():
            print(result.stdout.rstrip())


def install(force, jobs, log):
    sudo = [] if os.geteuid() == 0 else ["sudo"]
    dnf = [*sudo, "dnf", "-y", "--refresh", *FEDORA_REPOS]
    packages = [*DEPS, "cppcheck >= 2.22"]
    if not kernel_script():
        packages.append(f"kernel-devel-uname-r = {KERNEL}")
    log.step("Fedora dependencies", *dnf, "install", *packages)
    log.step("Fedora cppcheck", *dnf, "upgrade", "cppcheck")
    script = kernel_script()
    if not script:
        raise RuntimeError(f"No scripts/checkpatch.pl in the installed kernel tree for {KERNEL}")
    BIN.mkdir(parents=True, exist_ok=True)
    BUILDS.mkdir(parents=True, exist_ok=True)
    for name, binary in [("cppcheck", RPM_CPP), ("checkpatch.pl", script)]:
        print(f"{name}: {version(binary)}")
        link(name, binary)
    for name in URLS:
        revision = master_commit(name)
        src = source_dir(name)
        if not force and src and output("git", "-C", src, "rev-parse", "HEAD") == revision:
            version(BIN / name)
            print(f"  SKIP  {name}: already installed at master {revision[:12]}", flush=True)
            continue
        build(name, revision, jobs, log)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("install", "status", "check-updates", "rebuild"))
    parser.add_argument("--jobs", "-j", type=int, default=min(4, os.cpu_count() or 1),
                        help="parallel make jobs (default: up to 4)")
    parser.add_argument("--details", action="store_true", help="include binary paths, full source IDs and compilers")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    try:
        distro = platform.freedesktop_os_release().get("ID", "unknown")
    except OSError:
        distro = "unknown"
    if distro != "fedora":
        parser.error(f"unsupported distribution {distro!r}; supported distribution: Fedora")
    if args.action == "status":
        inventory(args.details)
        return
    if args.action == "check-updates":
        check_updates(args.details)
    else:
        log = BuildLog()
        install(args.action == "rebuild", args.jobs, log)
        inventory(args.details)
        print(f"\nSUCCESS  |  warnings {log.warnings}, notices {log.notes}, "
              f"error markers {log.error_markers}  |  logs {log.dir}")
        if (log.dir / "diagnostics.log").exists():
            print(f"Diagnostics: {log.dir / 'diagnostics.log'}")


if __name__ == "__main__":
    if sys.version_info < MIN_PYTHON:
        minimum = ".".join(map(str, MIN_PYTHON))
        print(f"installer: Python {minimum} or newer required, found {sys.version.split()[0]}", file=sys.stderr)
        sys.exit(2)
    try:
        main()
    except KeyboardInterrupt:
        print("Installation or query interrupted.", file=sys.stderr)
        sys.exit(130)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"FAILED  {error}")
