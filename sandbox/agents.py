"""An agent is any program that reads one JSON object per line on stdin and writes one JSON reply per line."""
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

LINE_LIMIT = 64 * 1024


class AgentError(Exception):
    """The agent timed out, exited or sent a malformed reply. Its process has been ended."""


def resolve_command(command, base_dir):
    """Turn a config command into one that works from an empty directory. `{python}` means this interpreter."""
    if not isinstance(command, list) or not command or not all(isinstance(a, str) and a for a in command):
        raise ValueError("an agent command must be a non-empty list of strings")
    resolved = []
    for i, arg in enumerate(command):
        if arg == "{python}":
            arg = sys.executable
        else:
            local = Path(base_dir) / arg
            if os.path.isfile(local) and (i or os.sep in arg):  # unlike is_file(), never raises on a long argument
                arg = str(local.resolve())
            elif not i:
                found = shutil.which(arg)
                if not found:
                    raise ValueError(f"agent program not found: {arg}")
                arg = found
        resolved.append(arg)
    return resolved


class Agent:
    def __init__(self, command, env_names=(), timeout=120.0, stderr_path=None):
        self.timeout = timeout
        # shortcut: an empty directory is not isolation; an agent with file access can still read this machine.
        # Run untrusted agents in a container.
        self.workdir = tempfile.mkdtemp(prefix="desk-")
        self.log = open(stderr_path or os.devnull, "ab")
        try:
            self.process = subprocess.Popen(
                command, cwd=self.workdir, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
                env={name: os.environ[name] for name in env_names if name in os.environ}, start_new_session=True)
        except OSError as error:
            self._cleanup()
            raise AgentError(f"could not start: {error}") from None

    def request(self, message):
        """Send `message` (which carries an integer `id`) and return the reply object that echoes that id."""
        if self.process is None:
            raise AgentError("process already ended")
        outcome = {}

        def exchange():
            try:
                self.process.stdin.write(json.dumps(message).encode() + b"\n")
                self.process.stdin.flush()
                outcome["line"] = self.process.stdout.readline(LINE_LIMIT + 1)
            except (OSError, ValueError, AttributeError) as error:
                outcome["error"] = error

        worker = threading.Thread(target=exchange, daemon=True)  # a stuck pipe cannot stall the run
        worker.start()
        worker.join(self.timeout)
        if worker.is_alive():
            self._fail(f"no reply within {self.timeout:g} seconds")
        line = outcome.get("line")
        if not line:
            self._fail("exited without replying")
        if len(line) > LINE_LIMIT:
            self._fail("reply line longer than 64 KB")
        if not line.endswith(b"\n"):
            self._fail("reply cut off before the end of the line")
        try:
            reply = json.loads(line.decode("utf-8"), parse_constant=_reject, parse_float=_finite)
            json.dumps(reply)  # whatever we accept must also be loggable
        except (ValueError, RecursionError):
            self._fail(f"reply is not valid JSON: {line[:200]!r}")
        if not isinstance(reply, dict) or type(reply.get("id")) is not int or reply["id"] != message["id"]:
            self._fail(f"reply does not echo the request id: {line[:200]!r}")
        return reply

    def close(self, message=None):
        """Send a final message if given, then end the process."""
        if self.process is None:
            return
        if message is not None:
            def goodbye():
                try:
                    self.process.stdin.write(json.dumps(message).encode() + b"\n")
                    self.process.stdin.close()
                    self.process.wait(2)
                except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
                    pass
            worker = threading.Thread(target=goodbye, daemon=True)
            worker.start()
            worker.join(3)
        self.kill()

    def kill(self):
        process, self.process = self.process, None
        if process is None:
            return
        try:
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGKILL)  # includes anything the agent started
            else:
                process.kill()
        except OSError:
            pass
        process.wait()
        # A child that left the process group can hold a pipe open, and closing it then waits for that child.
        closer = threading.Thread(target=_close, args=(process.stdin, process.stdout), daemon=True)
        closer.start()
        closer.join(1)
        self._cleanup()

    def _cleanup(self):
        self.log.close()
        shutil.rmtree(self.workdir, ignore_errors=True)

    def _fail(self, reason):
        self.kill()
        raise AgentError(reason)


def _close(*pipes):
    for pipe in pipes:
        try:
            pipe.close()
        except (OSError, ValueError):
            pass


def _reject(name):
    raise ValueError(f"{name} is not allowed")


def _finite(text):
    value = float(text)
    return value if math.isfinite(value) else _reject(text)
