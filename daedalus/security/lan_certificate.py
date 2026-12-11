"""The certificate the remote door on the home network speaks https with.

No authority will sign a bare address on a home network, so the certificate is this computer's own. The phone's
browser warns about it once, and the settings show its SHA-256 fingerprint for the operator to compare
with the one the browser shows. Plain http was the alternative and was turned down: on a shared Wi-Fi it
hands the password, the code and the session's cookie to anyone on the same network who cares to look.

The key lives in the installation's secrets folder, which the agent's own tools can neither read nor
write: with the key, a program on this machine could stand in for the door.
"""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

CERT_FILE = "remote-lan.crt"
KEY_FILE = "remote-lan.key"
VALID_DAYS = 825
"""The longest a browser on Apple's platforms accepts for a certificate, self-made or not."""


def fingerprint(cert: x509.Certificate) -> str:
    return ":".join(f"{byte:02X}" for byte in cert.fingerprint(hashes.SHA256()))


def _covers(cert: x509.Certificate, address: str) -> bool:
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False
    return ipaddress.ip_address(address) in names.get_values_for_type(x509.IPAddress)


def ensure(folder: Path, address: str, *, now: datetime | None = None) -> tuple[Path, Path, str]:
    """The certificate and key files for ``address``, and the certificate's fingerprint.

    Kept while it names the address and has a month left; otherwise made again. A new address from the
    router is a new certificate, and so a new fingerprint and one more warning on the phone: a certificate
    for an address the machine no longer has would be a warning about the wrong thing.
    """
    now = now or datetime.now(UTC)
    cert_path, key_path = folder / CERT_FILE, folder / KEY_FILE
    if cert_path.is_file() and key_path.is_file():
        try:
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            if _covers(cert, address) and cert.not_valid_after_utc - now > timedelta(days=30):
                return cert_path, key_path, fingerprint(cert)
        except ValueError:
            pass  # a damaged file is made again
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Daedalus on this network")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=VALID_DAYS))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address)), x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    folder.mkdir(parents=True, exist_ok=True)
    key_path.touch(mode=0o600, exist_ok=True)
    key_path.chmod(0o600)
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path, fingerprint(cert)


__all__ = ["CERT_FILE", "KEY_FILE", "ensure", "fingerprint"]
