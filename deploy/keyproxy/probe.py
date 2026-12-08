"""Learn a client profile from the installed Claude Code CLI, on this machine, with no vendor traffic.

The CLI's request shape is version-gated: a release can add a header, rename a beta, or move the
runtime it reports. A profile measured from the binary's strings is only a guess about which of those
the actual request carries. This sidecar instead runs the installed binary once against a loopback
TLS endpoint that presents itself as ``api.anthropic.com``; the CLI makes its normal first-party
request with a fake token, the sidecar reads the request the CLI really sends, and no request leaves
the container. It writes the measured fields to a small JSON file the key proxy reads.

It is a sidecar rather than code in the proxy on purpose: the proxy holds the provider keys, and a
vendor binary should never run inside the process (or with the environment) that can read them. This
container has no provider secrets, no network, a read-only root, and all capabilities dropped. It
executes only a versioned binary from the mounted CLI directory, with a temporary HOME and a fake
token, and kills the process group at a deadline.
"""

from __future__ import annotations

import argparse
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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger("keyproxy.probe")

FAKE_TOKEN = "sk-ant-oat-local-profile-probe"
PROBE_TIMEOUT_SECONDS = 30.0
VERSION = re.compile(r"^\d+(?:\.\d+){1,3}$")
USER_AGENT = re.compile(r"^claude-cli/(\d+(?:\.\d+){1,3}) \(external, ([^)]+)\)$")
REQUIRED_HEADERS = (
    "x-stainless-package-version",
    "x-stainless-runtime-version",
    "x-stainless-os",
    "x-stainless-arch",
    "anthropic-beta",
)
CAPTURE_LIMIT = 4 * 1024 * 1024


def version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split(".")) if VERSION.match(value) else ()


def newest_version(root: Path) -> str:
    """The newest release directory under ``root``; an empty string when the CLI is not installed."""
    try:
        found = [entry.name for entry in root.iterdir() if version_key(entry.name) and (entry.is_dir() or entry.is_file())]
    except OSError:
        return ""
    return max(found, key=version_key) if found else ""


def _certificate(folder: Path) -> tuple[Path, Path]:
    """A self-signed certificate for ``api.anthropic.com``; the CLI is told not to verify it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.anthropic.com")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("api.anthropic.com")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = folder / "probe-cert.pem", folder / "probe-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())
    )
    return cert_path, key_path


class Capture:
    """A loopback HTTPS proxy that records one ``/v1/messages`` request and answers 401."""

    def __init__(self, cert: Path, key: Path) -> None:
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(str(cert), str(key))
        self.captured: dict[str, Any] | None = None
        self.captured_at = 0.0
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
            if host != "api.anthropic.com":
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
            if (
                self.captured is None
                and request_line.startswith("POST /v1/messages")
                and len(body) <= CAPTURE_LIMIT
            ):
                self.captured = {
                    "line": request_line,
                    "headers": request_headers,
                    "body": body.decode("utf-8", "replace"),
                }
                self.captured_at = time.time()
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


def profile_from_capture(captured: dict[str, Any]) -> dict[str, str]:
    """The fields a probe request proves, or an empty map when the request is not the expected shape."""
    # The capture stores the raw header lines; split them here so a header value's own colon survives.
    headers: dict[str, str] = {}
    for line in captured.get("headers") or []:
        name, separator, value = str(line).partition(":")
        if separator:
            headers[name.strip().lower()] = value.strip()
    user_agent = headers.get("user-agent", "")
    matched = USER_AGENT.match(user_agent)
    if not matched:
        return {}
    version, _entrypoint = matched.groups()
    missing = [name for name in REQUIRED_HEADERS if not headers.get(name)]
    if missing:
        return {}
    return {
        "version": version,
        "stainless_package_version": headers["x-stainless-package-version"],
        "stainless_runtime_version": headers["x-stainless-runtime-version"],
        "stainless_os": headers["x-stainless-os"],
        "stainless_arch": headers["x-stainless-arch"],
        "betas": headers["anthropic-beta"],
    }


def probe(binary: Path, *, timeout: float = PROBE_TIMEOUT_SECONDS) -> dict[str, str]:
    """Run ``binary`` once against the loopback capture and return the measured profile fields."""
    with tempfile.TemporaryDirectory(prefix="keyproxy-probe-") as folder:
        work = Path(folder)
        certificate, key = _certificate(work)
        capture = Capture(certificate, key)
        port = capture.start()
        home = work / "home"
        home.mkdir()
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(work),
            "HTTPS_PROXY": f"http://127.0.0.1:{port}",
            "https_proxy": f"http://127.0.0.1:{port}",
            "HTTP_PROXY": f"http://127.0.0.1:{port}",
            "http_proxy": f"http://127.0.0.1:{port}",
            "ALL_PROXY": f"http://127.0.0.1:{port}",
            "NO_PROXY": "127.0.0.1,localhost",
            "NODE_TLS_REJECT_UNAUTHORIZED": "0",
            "CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN,
            "DISABLE_TELEMETRY": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_DISABLE_AUTOUPDATER": "1",
            "DISABLE_AUTOUPDATER": "1",
            "TERM": "dumb",
        }
        process = subprocess.Popen(
            [str(binary), "-p", "hi"],
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = time.monotonic() + max(1.0, timeout)
        try:
            while time.monotonic() < deadline and capture.captured is None and process.poll() is None:
                time.sleep(0.05)
            captured = capture.captured
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            capture.stop()
        if captured is None:
            raise RuntimeError(f"the installed CLI {binary.parent.name} sent no /v1/messages request within {timeout:g}s")
        fields = profile_from_capture(captured)
        if not fields:
            raise RuntimeError(f"the installed CLI {binary.parent.name} sent a request this probe does not recognise")
        return fields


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


def run_once(versions: Path, output: Path, *, force: bool = False, max_age: float = 3600.0) -> dict[str, str] | None:
    """Probe the newest installed release when it is not already the one recorded at ``output``.

    The same version is measured again after ``max_age``. A profile can be refused by the vendor even
    though the request was captured correctly; the key proxy then ignores it for an hour, and this
    periodic re-measure gives the sidecar a fresh file to replace it.
    """
    newest = newest_version(versions)
    if not newest:
        raise RuntimeError(f"no Claude Code release under {versions}")
    if not force and _read_version(output) == newest:
        try:
            if time.time() - output.stat().st_mtime < max_age:
                return None
        except OSError:
            pass
    binary = versions / newest / "claude"
    if not binary.is_file():
        binary = versions / newest
    if not binary.is_file():
        raise RuntimeError(f"the installed release {newest} has no executable")
    fields = probe(binary)
    if fields["version"] != newest:
        logger.warning("the installed release directory is %s but its CLI reports %s; trusting the CLI", newest, fields["version"])
    _write(
        output,
        {
            "schema": 1,
            "client": "claude",
            "measured_at": time.time(),
            "source": "local-probe",
            "fields": fields,
        },
    )
    logger.warning("measured Claude Code %s locally%s", fields["version"], "" if fields["version"] == newest else f" (directory {newest})")
    return fields


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--versions", default=os.environ.get("KEYPROXY_CLAUDE_VERSIONS_DIR", "/claude/versions"))
    parser.add_argument("--out", default=os.environ.get("KEYPROXY_PROBE_OUT", "/run/keyproxy-probe/claude.json"))
    parser.add_argument("--interval", type=float, default=float(os.environ.get("KEYPROXY_PROBE_INTERVAL", "21600")))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s keyproxy-probe %(levelname)s: %(message)s")
    versions, output = Path(args.versions), Path(args.out)
    while True:
        try:
            run_once(versions, output, force=args.force)
        except Exception as exc:  # noqa: BLE001 — a failed probe keeps the last measured profile
            logger.warning("could not measure the installed Claude Code: %s", exc)
        if args.once:
            return 0
        time.sleep(max(60.0, args.interval))


if __name__ == "__main__":
    sys.exit(main())
