"""Run model-generated commands with an isolated filesystem and no network."""

import asyncio
from collections.abc import Sequence
import os
from pathlib import Path
import signal
import stat
import sys


BWRAP = Path("/usr/bin/bwrap")
OUTPUT_LIMIT = 32 * 1024


class SandboxUnavailable(RuntimeError):
    """The required isolation is unavailable on this machine."""


def _sandbox_command(command: Sequence[str], cwd: Path) -> list[str]:
    if sys.platform != "linux" or not os.access(BWRAP, os.X_OK):
        raise SandboxUnavailable("Python and shell tools require Linux with Bubblewrap.")
    if os.geteuid() == 0 or BWRAP.stat().st_mode & (stat.S_ISUID | stat.S_ISGID):
        raise SandboxUnavailable("Bubblewrap must run unprivileged, with no set-ID bits.")

    venv = Path(sys.prefix).resolve()
    mounted_roots = [Path(path) for path in ("/usr", "/etc", "/proc", "/dev", "/tmp")]
    if sys.prefix != sys.base_prefix:
        mounted_roots.append(venv)
    if not cwd.is_dir() or any(path.is_relative_to(cwd) for path in mounted_roots):
        raise SandboxUnavailable("The task folder overlaps the sandbox runtime.")
    if any(cwd.is_relative_to(path) for path in mounted_roots if path != Path("/tmp")):
        raise SandboxUnavailable("The task folder is inside the sandbox runtime.")

    args = [
        str(BWRAP),
        "--unshare-user", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--unshare-uts",
        "--disable-userns", "--cap-drop", "ALL", "--die-with-parent",
        "--clearenv",
        "--setenv", "PATH", f"{venv}/bin:/usr/local/bin:/usr/bin:/bin",
        "--setenv", "HOME", "/tmp",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "PYTHONIOENCODING", "utf-8",
        "--setenv", "PYTHONUNBUFFERED", "1",
        "--setenv", "OPENBLAS_NUM_THREADS", "1",
        "--setenv", "OMP_NUM_THREADS", "1",
        "--setenv", "MKL_NUM_THREADS", "1",
        "--ro-bind", "/usr", "/usr",
        "--proc", "/proc",
        "--dev", "/dev",
        "--size", str(64 * 1024 * 1024), "--tmpfs", "/tmp",
    ]
    for directory in ("/bin", "/sbin", "/lib", "/lib64"):
        path = Path(directory)
        if path.is_symlink():
            args.extend(("--symlink", os.readlink(path), directory))
        elif path.is_dir():
            args.extend(("--ro-bind", directory, directory))
    for path in ("/etc/ld.so.cache", "/etc/alternatives", "/etc/fonts", "/etc/localtime"):
        args.extend(("--ro-bind-try", path, path))
    if sys.prefix != sys.base_prefix and not venv.is_relative_to("/usr"):
        args.extend(("--ro-bind", str(venv), str(venv)))
    args.extend((
        "--bind", str(cwd), str(cwd), "--chdir", str(cwd),
        "--remount-ro", "/",
        "--", "/usr/bin/prlimit",
        "--as=1073741824", "--fsize=268435456", "--nproc=64", "--nofile=128", "--core=0",
        "--", *command,
    ))
    return args


async def _read_output(stream: asyncio.StreamReader) -> str:
    output = bytearray()
    truncated = False
    while chunk := await stream.read(8192):
        available = OUTPUT_LIMIT - len(output)
        output.extend(chunk[:available])
        truncated |= len(chunk) > available
    text = output.decode("utf-8", "replace")
    return text + "\n[output truncated]" if truncated else text


def _kill_process_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


async def run_isolated(command: Sequence[str], *, cwd: Path, timeout: float) -> str:
    """Execute one task command in Bubblewrap, or fail without running it."""
    timeout = max(1, min(int(timeout or 180), 900))
    args = _sandbox_command(command, cwd.resolve())
    # A detached session keeps the whole startup process tree off the host terminal.
    creation = asyncio.create_task(asyncio.create_subprocess_exec(
        *args,
        env={},
        start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    ))
    try:
        process = await asyncio.shield(creation)
    except OSError as exc:
        raise SandboxUnavailable(f"Could not start Bubblewrap: {exc.strerror}.") from exc
    except asyncio.CancelledError:
        # Obtain its PID even if the caller cancelled during subprocess creation.
        try:
            process = await creation
        except OSError:
            pass
        else:
            _kill_process_group(process.pid)
            await process.communicate()
        raise

    completed = asyncio.gather(
        process.wait(), _read_output(process.stdout), _read_output(process.stderr),
    )
    try:
        returncode, stdout, stderr = await asyncio.wait_for(asyncio.shield(completed), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        _kill_process_group(process.pid)
        await completed
        if isinstance(exc, asyncio.CancelledError):
            raise
        return f"TIMEOUT after {timeout}s"

    if returncode and not stdout and stderr.startswith("bwrap:"):
        raise SandboxUnavailable(stderr.strip())
    parts = [f"exit code {returncode}"]
    if stdout:
        parts.append(f"STDOUT:\n{stdout}")
    if stderr:
        parts.append(f"STDERR:\n{stderr}")
    return "\n".join(parts)
