"""Subprocess groups, Make jobserver descriptors and cancellable waits."""

import contextlib
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

PROGRESS_INTERVAL = 30
SPINNER_INTERVAL = 0.1
SPINNER_FRAMES = "|/-\\"


class ToolError(ValueError):
    """A required executable could not be located or run."""

    def __init__(self, name, reason, *, missing=False, kind="tool_dependency"):
        super().__init__(f"{name}: {reason}")
        self.name = name
        self.kind = kind
        self.state = "missing" if missing else "broken"


def anchor_tool_paths(env=os.environ):
    """Keep executable and Perl library searches anchored to the caller across chdir."""
    library = "PERL5LIB" if env.get("PERL5LIB") else "PERLLIB"
    for key in ("PATH", library):
        if key not in env:
            continue
        # An empty PATH component selects the current directory. Leave empty
        # Perl components alone so they cannot add a directory to @INC.
        entries = [str(Path(entry).absolute()) if entry or key == "PATH" else ""
                   for entry in env[key].split(os.pathsep)]
        if any(os.pathsep in entry for entry in entries):
            raise ValueError(f"Cannot resolve relative {key} entries from {Path.cwd()}: "
                             f"the directory contains {os.pathsep!r}. Use an absolute {key}.")
        env[key] = os.pathsep.join(entries)


def required_tool(name, *, directory=None, env=os.environ):
    """Resolve the command in its launch directory, retaining the invoked symlink."""
    base = Path.cwd() if directory is None else Path(directory).absolute()
    # An absolute directory can contain ':' and cannot safely be put back into PATH.
    folders = ("",) if os.path.dirname(name) else os.get_exec_path(env)
    exists = False
    for folder in folders:
        candidate = os.path.join(base, folder, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return str(Path(candidate))
        exists = exists or os.path.lexists(candidate)
    raise ToolError(name, "Executable unavailable", missing=not exists)


def executable_path(name, env=os.environ):
    """Return the same command path for callers that allow an unavailable tool."""
    try:
        return required_tool(name, env=env)
    except ToolError:
        return None


def verbose(environment=os.environ):
    return environment.get("V", "0") not in {"", "0"}


class Interrupted(Exception):
    def __init__(self, signum):
        self.signum = signum


def entrypoint(main):
    """Translate worker exits and cancellation into CLI status codes."""
    def interrupt(signum, _frame):
        raise Interrupted(signum)

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        return main()
    except Interrupted as error:
        return 128 + error.signum
    except KeyboardInterrupt:
        return 130
    except subprocess.CalledProcessError as error:
        print(f"Command failed ({error.returncode}): {error.cmd}", file=sys.stderr)
        return error.returncode
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)


class Progress:
    """Animate only a quiet child; redirected output gets periodic plain lines."""

    def __init__(self, label, *, quiet=True):
        self.label = label
        self.started = time.monotonic()
        self.animated = (bool(label) and quiet and sys.stderr.isatty()
                         and os.environ.get("TERM") != "dumb")
        self.interval = SPINNER_INTERVAL if self.animated else PROGRESS_INTERVAL
        self.frame = 0
        self.visible = False

    def update(self):
        elapsed = int(time.monotonic() - self.started)
        if self.animated:
            frame = SPINNER_FRAMES[self.frame % len(SPINNER_FRAMES)]
            text = f"  {frame} {self.label}  {elapsed // 60:02}:{elapsed % 60:02}"
            width = shutil.get_terminal_size().columns
            print("\r\033[2K" + text[:max(1, width - 1)], end="", file=sys.stderr, flush=True)
            self.frame += 1
        else:
            print(f"  {self.label}: running ({elapsed}s elapsed)", file=sys.stderr, flush=True)
        self.visible = True

    def clear(self):
        if self.animated and self.visible:
            print("\r\033[2K", end="", file=sys.stderr, flush=True)

    def finish(self, status):
        self.clear()
        if self.visible:
            elapsed = int(time.monotonic() - self.started)
            print(f"  {self.label}: finished ({elapsed}s, exit {status})",
                  file=sys.stderr, flush=True)


def jobserver_fds(env):
    """Forward an inherited pipe jobserver without acquiring its tokens."""
    matches = re.findall(r"--jobserver-(?:auth|fds)=(\S+)", env.get("MAKEFLAGS", ""))
    if not matches or not re.fullmatch(r"\d+,\d+", matches[-1]):
        return ()
    descriptors = tuple(map(int, matches[-1].split(",")))
    try:
        for descriptor in descriptors:
            if (not os.get_inheritable(descriptor)
                    or not stat.S_ISFIFO(os.fstat(descriptor).st_mode)):
                return ()
    except OSError:
        return ()
    return descriptors


def start(command, *, env=None, **kwargs):
    environment = os.environ if env is None else env
    if verbose(environment):
        print("  $ " + shlex.join(map(str, command)), file=sys.stderr, flush=True)
    descriptors = set(kwargs.pop("pass_fds", ())) | set(jobserver_fds(environment))
    return subprocess.Popen(command, env=environment, start_new_session=True,
                            pass_fds=tuple(sorted(descriptors)), **kwargs)


def stop(*processes, timeout=2):
    """Stop all owned process groups within one grace period, then reap their leaders."""
    for process in processes:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    try:
        for process in processes:
            process.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        pass
    finally:
        # Descendants may still be running after the group leader has exited.
        for process in processes:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        for process in processes:
            process.wait()


def exit_status(returncode):
    return returncode if returncode >= 0 else 128 - returncode


def _communicate(process, data, indicator, timeout):
    if not indicator.label:
        return process.communicate(data, timeout=timeout)
    if indicator.animated:
        indicator.update()
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        wait = indicator.interval
        if deadline is not None:
            wait = min(wait, max(0, deadline - time.monotonic()))
        try:
            return process.communicate(data, timeout=wait)
        except subprocess.TimeoutExpired as error:
            if deadline is not None and time.monotonic() >= deadline:
                error.timeout = timeout
                raise
            # communicate retains pending input and output across retries.
            data = None
            indicator.update()


def run(command, *, input=None, check=False, progress=None, timeout=None, cancel_timeout=2, **kwargs):
    if input is not None:
        kwargs["stdin"] = subprocess.PIPE
    indicator = Progress(progress, quiet=kwargs.get("stdout") is not None
                         and kwargs.get("stderr") is not None)
    with start(command, **kwargs) as process:
        try:
            stdout, stderr = _communicate(process, input, indicator, timeout)
        except BaseException:
            indicator.clear()
            stop(process, timeout=cancel_timeout)
            raise
    result = subprocess.CompletedProcess(command, exit_status(process.returncode), stdout, stderr)
    indicator.finish(result.returncode)
    if check:
        result.check_returncode()
    return result
