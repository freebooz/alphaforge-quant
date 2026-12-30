"""Trusted Windows bridge. No Docker socket, SQL connection or project credentials go to agents."""

import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import getproxies
from . import gate
from .contracts import CFG, ROOT, A, encode, sha, schema, validate, policy_hash

RUNTIME = Path(
    os.getenv(
        "AFQ_AGENT_ROOT",
        Path(os.getenv("LOCALAPPDATA", Path.home())) / "AlphaForge" / "agents-v3",
    )
).resolve()
OPTIONS = [
    "--ignore-user-config",
    "--ephemeral",
    "--skip-git-repo-check",
    "--json",
    "--output-schema",
    "--sandbox",
]
COMPOSE = [
    "docker",
    "compose",
    "--profile",
    "autonomous",
    "exec",
    "-T",
    "scheduler",
    "python",
    "-m",
    "automation.bridge",
]


def classify(message):
    lower = message.lower()
    for error, markers in [
        (
            "QUOTA_EXHAUSTED",
            [
                "insufficient_quota",
                "exceeded your current quota",
                "usage limit",
                "billing hard",
            ],
        ),
        ("RATE_LIMITED", ["rate limit", "429", "too many requests"]),
        (
            "AUTHENTICATION_EXPIRED",
            [
                "unauthorized",
                "401",
                "refresh token",
                "session expired",
                "token expired",
            ],
        ),
        ("AUTHENTICATION_REQUIRED", ["not logged in", "login required"]),
        (
            "MODEL_UNAVAILABLE",
            [
                "model_not_found",
                "model is not supported",
                "model is not available",
                "model not found",
            ],
        ),
        (
            "PERMISSION_BLOCKED",
            [
                "access is denied",
                "permission denied",
                "sandbox setup",
                "forbidden",
                "403",
            ],
        ),
        (
            "NETWORK_UNAVAILABLE",
            [
                "connection",
                "network",
                "dns",
                "timed out",
                "stream disconnected",
                "sending request",
            ],
        ),
    ]:
        if any(x in lower for x in markers):
            return error
    return "EXECUTION_FAILED"


def environment():
    # Never inherit API keys, provider overrides, DB credentials or parent session variables.
    names = {
        "PATH",
        "PATHEXT",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "HOME",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMDATA",
        "USERNAME",
        "USERDOMAIN",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "LANG",
        "SYSTEMDRIVE",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in names}
    if os.name == "nt":
        for name, value in getproxies().items():
            parsed = urlsplit(value)
            if (
                name in ("http", "https")
                and parsed.hostname in ("127.0.0.1", "localhost", "::1")
                and parsed.scheme == "http"
                and not parsed.username
                and not parsed.password
            ):
                env[name.upper() + "_PROXY"] = value
    return env


def resources():
    from afq import native_resources as native

    s = native.system(sample=True)
    if s["cpu_utilization"] is None:
        time.sleep(0.1)
        s = native.system(sample=True)
    gpu = native.gpu()
    disk = native.free_bytes(RUNTIME)
    if disk is None or s["memory_free_mb"] is None:
        raise RuntimeError("RESOURCE_LIMIT")

    def percent(rate):
        return round(rate * 100, 1) if rate is not None else None

    return dict(
        collector="rust",
        memory_free_mb=s["memory_free_mb"],
        cpu_percent=percent(s["cpu_utilization"]),
        gpu_percent=percent(gpu["gpu_utilization"]),
        disk_free_mb=native.mib(disk),
    )


LOG = logging.getLogger("afq.bridge")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_child(*args, **kwargs):
    return subprocess.run(*args, creationflags=NO_WINDOW, **kwargs)


def dispatch(request):
    p = run_child(
        COMPOSE,
        input=encode(request).encode(),
        capture_output=True,
        timeout=60,
        cwd=ROOT.parent,
    )
    if p.returncode:
        if b"not running" in (p.stderr or b"").lower():
            raise RuntimeError("SCHEDULER_NOT_RUNNING")
        raise RuntimeError("BRIDGE_UNAVAILABLE")
    result = json.loads(p.stdout)
    if "error" in result:
        raise RuntimeError(result["error"])
    return result["data"]


def test_container(path=None, file=None):
    # Pin to the very image serving this queue, not a mutable tag. Nothing else is mounted.
    service = (
        subprocess.check_output(
            ["docker", "compose", "--profile", "autonomous", "ps", "-q", "scheduler"],
            creationflags=NO_WINDOW,
            timeout=15,
            cwd=ROOT.parent,
        )
        .decode()
        .strip()
    )
    if not re.fullmatch("[0-9a-f]{12,64}", service):
        raise RuntimeError("IMAGE_UNAVAILABLE")
    image = (
        subprocess.check_output(
            ["docker", "inspect", "--format", "{{.Image}}", service], timeout=15,
            creationflags=NO_WINDOW,
        )
        .decode()
        .strip()
    )
    if not re.fullmatch("sha256:[a-f0-9]{64}", image):
        raise RuntimeError("IMAGE_UNAVAILABLE")
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        "--read-only",
        "--user=10001:10001",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--cpus=1",
        "--memory=1536m",
        "--pids-limit=96",
        "--tmpfs=/tmp:rw,size=1g,mode=1777",
        "-e",
        "AFQ_DATA_DIR=/tmp/afq",
    ]
    if path:
        if path not in gate.RULES:
            raise ValueError("PROTECTED_PATH")
        cmd += ["--mount", f"type=bind,src={file},dst=/app/{path},readonly"]
    return image, cmd + [image, "timeout", "140", "python"]


def regression_tests(image, cmd, suites):
    test = run_child(
        cmd
        + [
            "-m",
            "pytest",
            "-q",
            "--disable-warnings",
            "-p",
            "no:cacheprovider",
            *suites,
        ],
        timeout=155,
        capture_output=True,
    )
    output = test.stdout.decode("utf8", "replace")
    failures = re.findall(r"^FAILED (tests/test_\w+\.py::test_\w+)", output, re.M)
    count = re.search(r"(\d+) passed", output)
    return dict(
        image=image,
        exit_code=test.returncode,
        output_sha256=sha(test.stdout),
        suites=suites,
        failures=sorted(set(failures)),
        passed=bool(test.returncode == 0 and count),
        count=int(count.group(1)) if count else 0,
    )


def _mount_directory():
    # Docker Desktop can see a different LocalAppData tree from a Windows
    # desktop process. Stage only the candidate on the shared project drive.
    parent = None
    if os.name == "nt":
        parent = ROOT.parent / ".dev" / "agent-service"
        parent.mkdir(parents=True, exist_ok=True)
    return TemporaryDirectory(prefix="afq-probe-", dir=parent)


def compare_ledger(task):
    # Only the trusted host handles these bytes. No Codex calls, accounts on disk,
    # network, or persistent data mounts. Both runs see the same immutable input.
    source = task["source"]
    body = encode(task["snapshot"]).encode()
    if (
        sha(source) != task["summary"]["artifact_digest"]
        or sha(body) != task["summary"]["snapshot_digest"]
    ):
        raise ValueError("INVALID_SHADOW_INPUT")
    result = {}
    with _mount_directory() as tmp:
        file = Path(tmp) / "sim_store.py"
        file.write_text(source, encoding="utf8", newline="\n")
        for mode in ("stable", "candidate"):
            image, cmd = (
                test_container()
                if mode == "stable"
                else test_container(gate.TRACE, file)
            )
            if result.setdefault("image", image) != image or sha(
                file.read_bytes()
            ) != sha(source):
                raise ValueError("SHADOW_IMAGE_CHANGED")
            cmd.insert(2, "--interactive")
            proc = run_child(
                cmd + ["-m", "automation.ledger_shadow"],
                input=body,
                capture_output=True,
                timeout=155,
            )
            if proc.returncode or len(proc.stdout) > 2048:
                raise RuntimeError("SHADOW_REPLAY_FAILED")
            result[mode] = json.loads(proc.stdout)
    return result


def verify(task, source, workspace):
    if task["kind"] == "SYSTEM_REVIEW":
        from .review import verify_snapshot

        return verify_snapshot(source)
    if task["path"] == gate.AGE:
        return dict(
            gate.probe(source), reproduced=not gate.probe(gate.ORIGINAL)["passed"]
        )
    file = workspace / task["path"]
    if file.is_symlink() or sha(file.read_text(encoding="utf8")) != sha(source):
        raise ValueError("ARTIFACT_CHANGED")
    if os.name == "nt":
        with _mount_directory() as tmp:
            staged = Path(tmp) / file.name
            staged.write_bytes(source.encode("utf8"))
            result = _verify_mounted(task, source, staged)
            if staged.is_symlink() or sha(staged.read_bytes()) != sha(source):
                raise ValueError("ARTIFACT_CHANGED")
            return result
    return _verify_mounted(task, source, file)


def _verify_mounted(task, source, file):
    image, cmd = test_container(task["path"], file)
    if task["path"] in gate.SUITES:
        result = regression_tests(image, cmd, [gate.SUITES[task["path"]]])
        result["artifact_digest"] = sha(source)
        failures = set(task["observation"].get("failed_tests", []))
        result["reproduced"] = bool(failures and failures.issubset(result["failures"]))
        return result
    p = run_child(
        cmd + ["-m", "automation.trace_check"], capture_output=True, timeout=155
    )
    if p.returncode:
        raise RuntimeError("PROBE_FAILED")
    checks = json.loads(p.stdout)
    regression = None
    if task["kind"] != "BASELINE":
        test = run_child(
            cmd
            + [
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "tests/test_simulation.py",
                "tests/test_simulation_v4.py",
            ],
            capture_output=True,
            timeout=155,
        )
        regression = dict(
            exit_code=test.returncode,
            output_sha256=sha(test.stdout),
            summary=test.stdout.decode("utf8", "replace").splitlines()[-1][:160]
            if test.stdout
            else "",
        )
    ok = set(checks) == {
        "FILL.occurred",
        "INITIAL.occurred",
        "FILL.event_key",
        "INITIAL.event_key",
    }
    return dict(
        artifact_digest=sha(source),
        image=image,
        checks=checks,
        regression=regression,
        passed=bool(
            ok and all(checks.values()) and regression and regression["exit_code"] == 0
        ),
        reproduced=ok and not any(checks.values()),
    )


class AgentExecutor:
    def __init__(self, transport=dispatch):
        RUNTIME.mkdir(parents=True, exist_ok=True)
        self.rpc = transport
        self.exe = shutil.which("codex.exe" if os.name == "nt" else "codex")
        if os.name == "nt" and not self.exe:
            # Windows Task Scheduler does not inherit the desktop app's private PATH.
            base = Path(os.environ["LOCALAPPDATA"]) / "OpenAI" / "Codex" / "bin"
            installed = sorted(
                base.glob("*/codex.exe"), key=lambda p: p.stat().st_mtime, reverse=True
            )
            if installed:
                self.exe = str(installed[0])
            else:
                base = (
                    Path(os.environ["APPDATA"])
                    / "npm/node_modules/@openai/codex/node_modules/@openai"
                )
                self.exe = next(
                    (str(p) for p in base.glob("codex-win32-*/vendor/*/bin/codex.exe")),
                    None,
                )
        self.proc = None
        self.version = None
        self.capability_until = 0.0
        self.preflight = None
        self.task = None
        self.last_errors = []

    def cli(self, *args):
        return run_child(
            [self.exe, *args],
            env=environment(),
            capture_output=True,
            cwd=RUNTIME,
            timeout=20,
        )

    def check_capabilities(self):
        if not self.exe:
            return "EXECUTOR_UNAVAILABLE"
        try:
            if time.monotonic() < self.capability_until:
                return "AVAILABLE"
            flags = self.cli("exec", "--help").stdout.decode()
            self.version = self.cli("--version").stdout.decode().strip()
            if not self.version or not all(f in flags for f in OPTIONS):
                return "EXECUTOR_UNAVAILABLE"
            # Only CLI features are stable. Check authentication on every claim.
            self.capability_until = time.monotonic() + 300
            return "AVAILABLE"
        except (OSError, subprocess.SubprocessError):
            return "EXECUTOR_UNAVAILABLE"

    def check_authentication(self):
        result = self.cli("login", "status")
        text = (result.stdout + result.stderr).decode("utf8", "replace").lower()
        if result.returncode:
            return "AUTHENTICATION_REQUIRED"
        return (
            "AVAILABLE" if "logged in using chatgpt" in text else "PERMISSION_BLOCKED"
        )

    def prepare_workspace(self, task):
        if (
            not re.fullmatch(r"AGENT_[AB]/RUN-[a-f0-9]{32}", task["workspace"])
            or task["workspace"] != task["owner"] + "/" + task["execution_id"]
            or (
                task["path"] not in gate.RULES
                and not (
                    task["path"] == gate.REVIEW
                    and task["kind"] == "SYSTEM_REVIEW"
                    and task["owner"] == "AGENT_B"
                )
            )
            or task["policy_hash"] != policy_hash()
            or sha(task["source"]) != task["input_digest"]
        ):
            raise ValueError("INVALID_INPUT")
        self.folder = RUNTIME / task["workspace"]
        self.work = self.folder / "work"
        self.out = self.folder / "result"
        self.work.mkdir(parents=True, exist_ok=False)
        self.out.mkdir()
        file = self.work / task["path"]
        file.parent.mkdir()
        file.write_text(task["source"], encoding="utf8", newline="\n")
        if task["owner"] != A:
            file.chmod(0o444)
        self.file = file

    def prepare_context(self, task):
        if len(task["context"].encode()) > CFG["max_input_bytes"]:
            raise ValueError("CONTEXT_OVERFLOW")
        return task["context"].encode()

    def start(self, task):
        self.task = task
        self.last_errors = []
        self.prepare_workspace(task)
        prompt = self.prepare_context(task)
        mode = "workspace-write" if task["owner"] == A else "read-only"
        self.meta = dict(
            workspace=task["workspace"],
            sandbox=mode,
            cli=self.version,
            steps=0,
            model=None,
            context_digest=sha(prompt),
            turn_completed=False,
            usage={},
            events=[],
        )
        self.result = self.out / "result.json"
        self.last_message = None
        cmd = [
            self.exe,
            "--ask-for-approval",
            "never",
            "exec",
            *OPTIONS[:4],
            "--sandbox",
            mode,
            "-c",
            'web_search="disabled"',
            "-c",
            'forced_login_method="chatgpt"',
            "-c",
            'model_reasoning_effort="low"',
            "-c",
            'shell_environment_policy.inherit="none"',
        ]
        for name in (
            "shell_tool",
            "unified_exec",
            "apps",
            "plugins",
            "hooks",
            "multi_agent",
        ):
            cmd += ["--disable", name]
        cmd += [
            "--output-schema",
            str(schema(task["owner"])),
            "-",
        ]
        self.proc = subprocess.Popen(
            cmd,
            env=environment(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.work,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.meta["pid"] = self.proc.pid
        self.proc.stdin.write(prompt)
        self.proc.stdin.close()
        self.save_checkpoint()

    def get_status(self):
        return self.proc.poll() if self.proc else None

    def save_checkpoint(self):
        if not self.rpc(
            dict(op="pulse", run=self.task["execution_id"], meta=self.meta)
        ):
            raise RuntimeError("CANCELLED")

    def collect_events(self):
        q = queue.Queue()

        def reader(stream, channel):
            for line in stream:
                q.put((channel, line.decode("utf8", "replace")))
            q.put((channel, None))

        for stream, channel in (
            (self.proc.stdout, "event"),
            (self.proc.stderr, "error"),
        ):
            threading.Thread(target=reader, args=(stream, channel), daemon=True).start()
        ends = 0
        started = last = time.monotonic()
        fatal = None
        while ends < 2:
            now = time.monotonic()
            if now - started > CFG[self.task["owner"].lower()]["timeout_seconds"]:
                raise RuntimeError("TIMEOUT")
            if now - last >= CFG["heartbeat_seconds"]:
                self.save_checkpoint()
                last = now
            try:
                channel, line = q.get(timeout=0.5)
            except queue.Empty:
                continue
            if line is None:
                ends += 1
                continue
            if channel == "error":
                self.last_errors = (self.last_errors + [classify(line)])[-10:]
                continue
            item = json.loads(line)
            kind = item.get("type")
            self.meta["events"].append(kind)
            if kind == "thread.started":
                self.meta["session_id"] = item["thread_id"]
            if kind == "turn.completed":
                self.meta.update(turn_completed=True, usage=item.get("usage") or {})
            if kind == "item.completed":
                self.meta["steps"] += 1
                # Use the CLI's JSON stream. The read-only agent never needs
                # a path outside its workspace to hand back the final answer.
                if item["item"]["type"] == "agent_message":
                    self.last_message = item["item"].get("text")
                if item["item"]["type"] in (
                    "command_execution",
                    "mcp_tool_call",
                    "web_search",
                    "collab_tool_call",
                ):
                    raise RuntimeError("PERMISSION_BLOCKED")
            if kind == "error" and classify(line) == "NETWORK_UNAVAILABLE":
                self.meta["reconnects"] = self.meta.get("reconnects", 0) + 1
                self.last_errors.append("NETWORK_UNAVAILABLE")
            elif kind in ("turn.failed", "error"):
                fatal = classify(line)
            if item.get("model"):
                self.meta["model"] = item["model"]
            if (
                sum(
                    v or 0
                    for k, v in self.meta["usage"].items()
                    if k in ("input_tokens", "output_tokens")
                )
                > CFG["budget"]["max_tokens_per_run"]
            ):
                raise RuntimeError("BUDGET_EXHAUSTED")
        self.meta["exit_code"] = self.proc.wait(timeout=10)
        if fatal or self.proc.returncode or not self.meta["turn_completed"]:
            raise RuntimeError(
                fatal
                or next(
                    (x for x in self.last_errors if x != "EXECUTION_FAILED"),
                    "EXECUTION_FAILED",
                )
            )

    def collect_result(self):
        raw = self.last_message
        if not isinstance(raw, str) or len(raw.encode("utf8")) > CFG["max_output_bytes"]:
            raise ValueError("INVALID_RESULT")
        if re.search(
            r"(?i)\bsk-[a-z0-9_-]{15,}|bearer\s+\S+|(?:password|api_key)\s*[:=]", raw
        ):
            raise ValueError("SENSITIVE_OUTPUT")
        response = validate(self.task, raw)
        source = self.file.read_text(encoding="utf8")
        if (
            sha(source) != self.task["input_digest"]
            or self.file.is_symlink()
            or any(f.is_file() and f != self.file for f in self.work.rglob("*"))
        ):
            raise ValueError("ARTIFACT_CHANGED")
        # Only the host persists a validated result. Never follow or replace
        # a pre-existing result file, including one left by another attempt.
        with self.result.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(raw)
        self.meta["result_digest"] = sha(raw)
        if self.task["owner"] == A and response["status"] == "CANDIDATE_READY":
            source = gate.candidate(
                self.task["path"], source, response["edits"], frozen=True
            )
            self.file.write_text(source, encoding="utf8", newline="\n")
            self.file.chmod(0o444)
        self.meta["artifact_digest"] = sha(source)
        self.save_checkpoint()
        checks = verify(self.task, source, self.work)
        if sha(self.file.read_text(encoding="utf8")) != sha(source):
            raise ValueError("ARTIFACT_CHANGED")
        return raw, checks

    def cancel(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)

    def recover(self):
        # Re-submit completed handovers only under the original lease fence.
        for file in RUNTIME.glob("AGENT_*/RUN-*/result/outbox.json"):
            if (file.parent / "receipt").exists():
                continue
            try:
                self.rpc(json.loads(file.read_text(encoding="utf8")))
            except RuntimeError as exc:
                if str(exc) != "LEASE_LOST":
                    raise
            (file.parent / "receipt").touch()

    def run_once(self):
        self.recover()
        capability = self.check_capabilities()
        auth = self.check_authentication() if capability == "AVAILABLE" else None
        status = auth or capability
        snapshot = resources()
        if self.preflight:
            self.preflight.write_text(encode(dict(path=self.exe, version=self.version,
                capability=capability, authentication=auth, resources=snapshot)), encoding="utf8")
            self.preflight = None
        task = self.rpc(
            dict(
                op="claim",
                auth=status,
                resources=snapshot,
                probe=True,
                ledger_shadow=True,
            )
        )
        if not task:
            return False
        if task["kind"] == "LEDGER_SHADOW":
            outcome = compare_ledger(task)
            lease = {k: task[k] for k in ("signature", "generation")}
            self.rpc(dict(op="ledger_shadow", task=lease, outcome=outcome))
            return True
        if task["kind"] == "PROBE":
            image, cmd = test_container()
            # Include the independent probes without making their source an editable
            # candidate in the development agent's allowlist.
            suites = set(gate.SUITES.values()) | {
                "tests/test_v5_independent.py","tests/test_v5_execution.py","tests/test_validation_v5.py",
            }
            outcome = regression_tests(image, cmd, sorted(suites))
            self.rpc(dict(op="regression", task=task, outcome=outcome))
            return True
        self.meta = {}
        request = dict(op="finish", run=task["execution_id"])
        try:
            self.start(task)
            self.collect_events()
            raw, checks = self.collect_result()
            request.update(raw=raw, checks=checks)
        except Exception as exc:
            reason = str(exc)
            request["error"] = (
                reason if re.fullmatch("[A-Z_]{3,64}", reason) else "INVALID_RESULT"
            )
            LOG.warning("task=%s error=%s", task["kind"], request["error"])
        finally:
            self.cancel()
        request["meta"] = self.meta
        folder = RUNTIME / task["workspace"] / "result"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "outbox.json").write_text(encode(request), encoding="utf8")
        self.recover()
        return True


class DockerRecovery:
    """Start the local engine only for an enabled Windows installation."""

    def __init__(self, directory):
        self.directory = directory
        self.next_start = 0

    def enabled(self):
        return (self.directory / "enabled").is_file() and not (
            self.directory / "stop"
        ).exists()

    def ready(self, now):
        if not self.enabled():
            return False
        silent = dict(
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            if (
                run_child(
                    ["docker", "info", "--format", "{{.OSType}}"], timeout=15, **silent
                ).returncode
                == 0
            ):
                return True
            if now < self.next_start or not self.enabled():
                return False
            self.next_start = now + 300
            started = run_child(
                ["docker", "desktop", "start", "--timeout", "180"],
                timeout=205,
                **silent,
            )
            return self.enabled() and started.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


def service_updating(directory):
    # The publisher exclusively opens this file only for the handover, not the build.
    try:
        with (directory.parent / "service-update.lock").open("rb"):
            return False
    except FileNotFoundError:
        return False
    except PermissionError:
        return True


def retry_reason(exc):
    # Never log a command line, request data, or raw child output.
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"TIMEOUT_{exc.timeout}s"
    if isinstance(exc, RuntimeError) and re.fullmatch("[A-Z_]{3,64}", str(exc)):
        return str(exc)
    return type(exc).__name__


def retry_delay(failures):
    return min(CFG["poll_seconds"] * 2 ** min(failures - 1, 3), 120)


def main():
    executor = AgentExecutor()
    if "--check" in sys.argv:
        status = executor.check_capabilities()
        print(
            encode(
                dict(
                    path=executor.exe,
                    version=executor.version,
                    capability=status,
                    authentication=executor.check_authentication()
                    if status == "AVAILABLE"
                    else None,
                    resources=resources(),
                )
            )
        )
        return
    stop = ROOT.parent / ".dev" / "agent-service" / "stop"
    stop.parent.mkdir(exist_ok=True, parents=True)
    supervisor = None
    if os.name == "nt" and "--once" not in sys.argv:
        supervisor = DockerRecovery(stop.parent)
        import msvcrt

        # Keep this lock on the polling process itself, even if its parent exits.
        handle = (stop.parent / "executor.lock").open("a+b")
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            return
        if not supervisor.enabled():
            return
        handler = RotatingFileHandler(stop.parent / "bridge.log", maxBytes=512_000,
                                      backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOG.addHandler(handler)
        LOG.setLevel(logging.INFO)
        (stop.parent / "daemon.pid").write_text(str(os.getpid()), encoding="ascii")
        executor.preflight = stop.parent / "preflight.json"
        LOG.info("started pid=%d", os.getpid())
    check_engine = True
    failures = 0
    previous = None
    while not stop.exists():
        if supervisor and not supervisor.enabled():
            return
        if supervisor and service_updating(stop.parent):
            if previous != "SERVICE_UPDATE":
                LOG.info("waiting for service update")
                previous = "SERVICE_UPDATE"
            time.sleep(2)
            continue
        delay = CFG["poll_seconds"]
        try:
            if supervisor and check_engine and not supervisor.ready(time.monotonic()):
                raise RuntimeError("ENGINE_UNAVAILABLE")
            ran = executor.run_once()
            check_engine = False
            if previous:
                LOG.info("reconnected after=%s failures=%d", previous, failures)
            failures = 0
            previous = None
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            if "--once" in sys.argv:
                raise
            failures += 1
            delay = retry_delay(failures)
            reason = retry_reason(exc)
            if reason != previous or failures % 10 == 0:
                LOG.warning("retry reason=%s failures=%d delay=%ds", reason, failures, delay)
            previous = reason
            check_engine = True
            ran = False
        if "--once" in sys.argv or stop.exists():
            return
        if not ran:
            for _ in range(delay):
                if stop.exists():
                    return
                time.sleep(1)


if __name__ == "__main__":
    main()
