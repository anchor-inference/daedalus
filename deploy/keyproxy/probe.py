"""Learn client profiles from the installed CLIs, locally, with no vendor traffic.

The key proxy presents the operator's Claude Code and Codex logins as the vendors' own CLIs. Their
request shapes are version-gated: a release can add a header, rename a beta, move the runtime it
reports, or change the entrypoint in the User-Agent. A profile measured from binary strings is only a
guess about which of those the actual request carries.

This sidecar runs an installed binary once against a loopback TLS endpoint that presents itself as the
vendor's host, reads the request the CLI really sends, and writes the measured fields to a small JSON
file the key proxy reads. The CLI gets a fake token and a temporary HOME; no provider credentials and
no real request exist in this container. It has no network, a read-only root, all capabilities dropped
and only the version directories mounted. A new CLI release is measured on the next pass; no feed and
no Daedalus rebuild are involved.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger("keyproxy.probe")

FAKE_TOKEN = "sk-ant-oat-local-profile-probe"
PROBE_TIMEOUT_SECONDS = 30.0
VERSION = re.compile(r"^\d+(?:\.\d+){1,3}$")
USER_AGENT = re.compile(r"^claude-cli/(\d+(?:\.\d+){1,3}) \(external, ([^)]+)\)$")
CODEX_AGENT = re.compile(r"^(?P<originator>[^/]+)/(?P<version>\d+(?:\.\d+){1,3}) (?P<platform>\([^)]*\))(?: (?P<rest>.*))?$")
REQUIRED_HEADERS = (
    "x-stainless-package-version",
    "x-stainless-runtime-version",
    "x-stainless-os",
    "x-stainless-arch",
    "anthropic-beta",
)
ALLOWED_HOSTS = frozenset({"api.anthropic.com", "chatgpt.com", "auth.openai.com", "api.openai.com"})
CAPTURE_LIMIT = 4 * 1024 * 1024


def version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split(".")) if VERSION.match(value) else ()


def newest_version(root: Path) -> str:
    """The newest release under ``root``; the native CLI keeps one file per version, npm one directory."""
    found: list[str] = []
    try:
        entries = list(root.iterdir())
    except OSError:
        return ""
    for entry in entries:
        try:
            if version_key(entry.name) and (entry.is_dir() or entry.is_file()):
                found.append(entry.name)
        except OSError:
            continue
    return max(found, key=version_key) if found else ""


def _certificates(folder: Path) -> tuple[Path, Path, Path]:
    """A CA and a server certificate for the hosts the two CLIs call; the CLIs are told to trust the CA."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Daedalus local profile probe CA")])
    now = datetime.now(UTC)
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.anthropic.com")]))
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(host) for host in ("api.anthropic.com", "chatgpt.com", "auth.openai.com", "api.openai.com")]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    ca_path, cert_path, key_path = folder / "ca.pem", folder / "server.pem", folder / "server.key"
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(server.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        server_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())
    )
    return ca_path, cert_path, key_path


class Capture:
    """A loopback HTTPS proxy that records the requests a CLI sends and answers 401."""

    def __init__(self, cert: Path, key: Path) -> None:
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(str(cert), str(key))
        self.requests: list[dict[str, Any]] = []
        self.captured: dict[str, Any] | None = None
        self._stop = threading.Event()
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(16)
        server.settimeout(0.2)
        self._server = server
        self._thread = threading.Thread(target=self._accept, name="profile-probe", daemon=True)
        self._thread.start()
        return int(server.getsockname()[1])

    def stop(self) -> None:
        self._stop.set()
        if self._server is not None:
            self._server.close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _accept(self) -> None:
        assert self._server is not None
        while not self._stop.is_set():
            try:
                connection, _ = self._server.accept()
            except (TimeoutError, OSError):
                continue
            threading.Thread(target=self._handle, args=(connection,), name="profile-probe-conn", daemon=True).start()

    def _handle(self, connection: socket.socket) -> None:
        try:
            reader = connection.makefile("rb")
            first = reader.readline()
            headers = []
            while True:
                line = reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                headers.append(line.decode("latin1").strip())
            if not first.startswith(b"CONNECT "):
                connection.close()
                return
            host = first.split()[1].decode("latin1").split(":")[0].lower()
            if host not in ALLOWED_HOSTS:
                connection.sendall(b"HTTP/1.1 403 Forbidden\r\ncontent-length: 0\r\n\r\n")
                connection.close()
                return
            connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            secure = self.context.wrap_socket(connection, server_side=True)
            secure_reader = secure.makefile("rb")
            request_line = secure_reader.readline().decode("latin1").strip()
            request_headers = []
            while True:
                line = secure_reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                request_headers.append(line.decode("latin1").strip())
            length = 0
            for header in request_headers:
                if header.lower().startswith("content-length:"):
                    length = int(header.split(":", 1)[1])
            body = secure_reader.read(min(max(length, 0), CAPTURE_LIMIT)) if length else b""
            request = {"line": request_line, "headers": request_headers, "body": body.decode("utf-8", "replace")}
            if len(self.requests) < 128:
                self.requests.append(request)
            if self.captured is None and request_line.startswith("POST /v1/messages") and len(body) <= CAPTURE_LIMIT:
                self.captured = request
            payload = json.dumps({"type": "error", "error": {"type": "authentication_error", "message": "local probe"}}).encode()
            secure.sendall(
                b"HTTP/1.1 401 Unauthorized\r\ncontent-type: application/json\r\nconnection: close\r\ncontent-length: "
                + str(len(payload)).encode()
                + b"\r\n\r\n"
                + payload
            )
            secure.close()
        except Exception:  # noqa: BLE001 — a broken probe connection is not a proxy failure
            try:
                connection.close()
            except OSError:
                pass


def _headers(captured: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in captured.get("headers") or []:
        name, separator, value = str(line).partition(":")
        if separator:
            headers[name.strip().lower()] = value.strip()
    return headers


def profile_from_capture(captured: dict[str, Any]) -> dict[str, str]:
    """The Claude Code fields a probe request proves, or an empty map when the shape is not the CLI's."""
    headers = _headers(captured)
    matched = USER_AGENT.match(headers.get("user-agent", ""))
    if not matched:
        return {}
    version, _entrypoint = matched.groups()
    if any(not headers.get(name) for name in REQUIRED_HEADERS):
        return {}
    return {
        "version": version,
        "stainless_package_version": headers["x-stainless-package-version"],
        "stainless_runtime_version": headers["x-stainless-runtime-version"],
        "stainless_os": headers["x-stainless-os"],
        "stainless_arch": headers["x-stainless-arch"],
        "betas": headers["anthropic-beta"],
    }


def profile_from_codex(captured: dict[str, Any]) -> dict[str, str]:
    """The Codex fields a probe request proves: entrypoint, version, platform and terminal."""
    headers = _headers(captured)
    originator = headers.get("originator", "")
    matched = CODEX_AGENT.match(headers.get("user-agent", ""))
    if not matched:
        return {}
    version = matched.group("version")
    rest = str(matched.group("rest") or "").strip()
    # A TUI UA may end with "(codex_cli_rs; 0.167.0)"; that tuple is not the terminal.
    rest = re.sub(r"\s*\((?:" + re.escape(originator or matched.group("originator")) + r"); " + re.escape(version) + r"\)\s*$", "", rest)
    return {
        "version": version,
        "originator": originator or matched.group("originator"),
        "mode": originator or matched.group("originator"),
        "platform": matched.group("platform"),
        "terminal": rest or "unknown",
    }


def _fake_codex_auth() -> dict[str, Any]:
    def encoded(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")

    token = encoded({"alg": "none", "typ": "JWT"}) + "." + encoded(
        {"exp": 4102444800, "https://api.openai.com/auth": {"chatgpt_account_id": "local-probe"}, "email": "probe@example.invalid"}
    ) + ".sig"
    return {
        "OPENAI_API_KEY": None,
        "tokens": {"id_token": token, "access_token": token, "refresh_token": "local-probe", "account_id": "local-probe"},
        "last_refresh": "2026-01-01T00:00:00Z",
    }


def _wait(process: subprocess.Popen[Any], capture: Capture, predicate: Callable[[], bool], timeout: float) -> dict[str, Any] | None:
    deadline = time.monotonic() + max(1.0, timeout)
    try:
        while time.monotonic() < deadline and not predicate() and process.poll() is None:
            time.sleep(0.05)
        return None
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _environment(port: int, home: Path) -> dict[str, str]:
    proxy = f"http://127.0.0.1:{port}"
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(home),
        "HTTPS_PROXY": proxy,
        "https_proxy": proxy,
        "HTTP_PROXY": proxy,
        "http_proxy": proxy,
        "ALL_PROXY": proxy,
        "NO_PROXY": "127.0.0.1,localhost",
        "NODE_TLS_REJECT_UNAUTHORIZED": "0",
        "CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN,
        "DISABLE_TELEMETRY": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_AUTOUPDATER": "1",
        "DISABLE_AUTOUPDATER": "1",
        "TERM": "xterm-256color",
    }


def probe_claude(binary: Path, *, timeout: float = PROBE_TIMEOUT_SECONDS) -> dict[str, str]:
    """Run an installed Claude Code once against the loopback capture and return its measured fields."""
    with tempfile.TemporaryDirectory(prefix="keyproxy-probe-") as folder:
        work = Path(folder)
        ca, certificate, key = _certificates(work)
        del ca
        capture = Capture(certificate, key)
        port = capture.start()
        home = work / "home"
        home.mkdir()
        process = subprocess.Popen(
            [str(binary), "-p", "hi"],
            cwd=work,
            env=_environment(port, home),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            _wait(process, capture, lambda: capture.captured is not None, timeout)
        finally:
            capture.stop()
        if capture.captured is None:
            raise RuntimeError(f"the installed Claude Code {binary.name} sent no /v1/messages request within {timeout:g}s")
        fields = profile_from_capture(capture.captured)
        if not fields:
            raise RuntimeError(f"the installed Claude Code {binary.name} sent a request this probe does not recognise")
        return fields


def probe_codex(binary: Path, *, timeout: float = PROBE_TIMEOUT_SECONDS) -> dict[str, str]:
    """Run an installed Codex once against the loopback capture and return its measured fields."""
    with tempfile.TemporaryDirectory(prefix="keyproxy-codex-probe-") as folder:
        work = Path(folder)
        ca, certificate, key = _certificates(work)
        capture = Capture(certificate, key)
        port = capture.start()
        home, codex_home = work / "home", work / "codex"
        home.mkdir()
        codex_home.mkdir()
        (codex_home / "auth.json").write_text(json.dumps(_fake_codex_auth()), encoding="utf-8")
        env = {
            **_environment(port, home),
            "CODEX_HOME": str(codex_home),
            "SSL_CERT_FILE": str(ca),
            "CODEX_CA_CERTIFICATE": str(ca),
            "CODEX_DISABLE_UPDATE_CHECK": "1",
        }
        process = subprocess.Popen(
            [str(binary), "exec", "--skip-git-repo-check", "--json", "hi"],
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            _wait(process, capture, lambda: any("originator" in {line.split(":", 1)[0].lower() for line in request["headers"]} for request in capture.requests), timeout)
        finally:
            capture.stop()
        for request in capture.requests:
            fields = profile_from_codex(request)
            if fields:
                return fields
        raise RuntimeError(f"the installed Codex {binary.name} sent no recognisable request within {timeout:g}s")


def _write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    temporary.replace(path)


def _read_version(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        fields = data.get("fields") if isinstance(data, dict) else None
        return str(fields.get("version") or "") if isinstance(fields, dict) else ""
    except (OSError, ValueError):
        return ""


def _fresh(path: Path, version: str, max_age: float) -> bool:
    if _read_version(path) != version:
        return False
    try:
        return time.time() - path.stat().st_mtime < max_age
    except OSError:
        return False


def run_claude_once(versions: Path, output: Path, *, force: bool = False, max_age: float = 3600.0) -> dict[str, str] | None:
    """Probe the newest Claude Code when it is not already the one recorded at ``output``."""
    newest = newest_version(versions)
    if not newest:
        raise RuntimeError(f"no Claude Code release under {versions}")
    if not force and _fresh(output, newest, max_age):
        return None
    binary = versions / newest / "claude"
    if not binary.is_file():
        binary = versions / newest
    if not binary.is_file():
        raise RuntimeError(f"the installed release {newest} has no executable")
    fields = probe_claude(binary)
    if fields["version"] != newest:
        logger.warning("the Claude Code directory is %s but its CLI reports %s; trusting the CLI", newest, fields["version"])
    _write(output, {"schema": 1, "client": "claude", "measured_at": time.time(), "source": "local-probe", "fields": fields})
    logger.warning("measured Claude Code %s locally", fields["version"])
    return fields


def codex_binaries(search: str) -> list[Path]:
    """Every native Codex binary under the colon-separated search roots, newest modification first."""
    found: list[Path] = []
    for raw in search.split(":"):
        root = Path(raw)
        if not root.is_dir():
            continue
        patterns = (
            "versions/node/*/lib/node_modules/@openai/codex/node_modules/@openai/codex-linux-x64/vendor/*/bin/codex",
            "@openai/codex/node_modules/@openai/codex-linux-x64/vendor/*/bin/codex",
            "**/@openai/codex-linux-x64/vendor/*/bin/codex",
        )
        for pattern in patterns:
            try:
                found.extend(entry for entry in root.glob(pattern) if entry.is_file())
            except OSError:
                continue
    unique = {entry.resolve(): entry for entry in found}
    return sorted(unique.values(), key=lambda entry: entry.stat().st_mtime, reverse=True)


def run_codex_once(search: str, output: Path, *, force: bool = False, max_age: float = 3600.0) -> dict[str, str] | None:
    """Probe the newest installed Codex when its binary moved or the recorded profile is old."""
    candidates = codex_binaries(search)
    if not candidates:
        raise RuntimeError(f"no native Codex binary under {search}")
    binary = candidates[0]
    try:
        recorded = _read_version(output)
        if not force and recorded and time.time() - output.stat().st_mtime < max_age and binary.stat().st_mtime < output.stat().st_mtime:
            return None
    except OSError:
        pass
    fields = probe_codex(binary)
    _write(output, {"schema": 1, "client": "codex", "measured_at": time.time(), "source": "local-probe", "fields": fields})
    logger.warning("measured Codex %s locally from %s", fields["version"], binary)
    return fields


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--versions", default=os.environ.get("KEYPROXY_CLAUDE_VERSIONS_DIR", "/claude/versions"))
    parser.add_argument("--out", default=os.environ.get("KEYPROXY_PROBE_OUT", "/run/keyproxy-probe/claude.json"))
    parser.add_argument("--codex-search", default=os.environ.get("KEYPROXY_CODEX_SEARCH", "/nvm"))
    parser.add_argument("--codex-out", default=os.environ.get("KEYPROXY_CODEX_PROBE_OUT", "/run/keyproxy-probe/codex.json"))
    parser.add_argument("--interval", type=float, default=float(os.environ.get("KEYPROXY_PROBE_INTERVAL", "21600")))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s keyproxy-probe %(levelname)s: %(message)s")
    versions, output = Path(args.versions), Path(args.out)
    codex_output = Path(args.codex_out)
    while True:
        failed = False
        try:
            run_claude_once(versions, output, force=args.force)
        except Exception as exc:  # noqa: BLE001 — a failed probe keeps the last measured profile
            failed = True
            logger.warning("could not measure the installed Claude Code: %s", exc)
        try:
            run_codex_once(args.codex_search, codex_output, force=args.force)
        except Exception as exc:  # noqa: BLE001 — a failed probe keeps the last measured profile
            failed = True
            logger.warning("could not measure the installed Codex: %s", exc)
        if args.once:
            return 0
        # A CLI that was mid-update is the ordinary reason a probe fails; retry in minutes, not in the
        # six hours a successful measurement waits.
        time.sleep(max(60.0, 300.0 if failed else args.interval))


if __name__ == "__main__":
    sys.exit(main())
