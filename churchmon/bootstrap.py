"""First-run material: self-signed TLS certificate and the dashboard SSH key."""
import datetime
import hashlib
import ipaddress
import os
import socket
import subprocess
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _san_entries() -> list:
    names = {"localhost", socket.gethostname()}
    extra = [h.strip() for h in os.environ.get("PUBLIC_HOSTS", "").split(",") if h.strip()]
    entries = []
    for host in sorted(names | set(extra)):
        try:
            entries.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            entries.append(x509.DNSName(host))
    entries.append(x509.IPAddress(ipaddress.ip_address("127.0.0.1")))
    return entries


def _fingerprint(cert: x509.Certificate) -> str:
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def ensure_tls(dir: Path) -> str:
    """Create cert.pem/key.pem once (EC P-256, 10 years). Return SHA-256 fingerprint hex."""
    dir = Path(dir)
    dir.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = dir / "cert.pem", dir / "key.pem"
    if cert_path.exists() and key_path.exists():
        return _fingerprint(x509.load_pem_x509_certificate(cert_path.read_bytes()))

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Church Monitor")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(_san_entries()), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    key_path.unlink(missing_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key_pem)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        if os.name != "nt":
            raise
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return _fingerprint(cert)


def ensure_ssh_key(dir: Path) -> str:
    """Create an ed25519 key once with ssh-keygen. Return the public key line."""
    dir = Path(dir)
    dir.mkdir(parents=True, exist_ok=True)
    priv, pub = dir / "id_ed25519", dir / "id_ed25519.pub"
    if not (priv.exists() and pub.exists()):
        for p in (priv, pub):
            p.unlink(missing_ok=True)
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "churchmon-dashboard",
             "-f", str(priv)],
            check=True, capture_output=True,
        )
    return pub.read_text().strip()
