from __future__ import annotations

import ipaddress
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def ensure_lan_certificate(folder: Path, ips: list[str]) -> tuple[Path, Path, Path]:
    """Свой удостоверяющий центр для запасного режима в локальной сети.

    Публичный сертификат на адрес 192.168.x.x выпустить нельзя, поэтому
    скрипт создаёт центр сам. Телефон один раз должен ему доверять.
    """
    folder.mkdir(parents=True, exist_ok=True)
    cert_path = folder / "server.crt"
    key_path = folder / "server.key"
    ca_path = folder / "ca.crt"
    meta_path = folder / "meta.json"
    wanted = sorted(set(ips) | {"127.0.0.1"})
    if cert_path.is_file() and key_path.is_file() and ca_path.is_file() and meta_path.is_file():
        try:
            saved = json.loads(meta_path.read_text(encoding="utf-8")).get("ips")
        except json.JSONDecodeError:
            saved = None
        if saved == wanted:
            return cert_path, key_path, ca_path

    now = datetime.now(timezone.utc)
    later = now + timedelta(days=825)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KS Quiz Local CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before_utc(now - timedelta(minutes=5))
        .not_valid_after_utc(later)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    alt_names: list[x509.GeneralName] = [x509.DNSName("localhost"), x509.DNSName("quiz.local")]
    for ip in wanted:
        alt_names.append(x509.IPAddress(ipaddress.ip_address(ip)))
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KS Quiz")]))
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before_utc(now - timedelta(minutes=5))
        .not_valid_after_utc(later)
        .add_extension(x509.SubjectAlternativeName(alt_names), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    _write_key(key_path, server_key)
    _write_cert(cert_path, server_cert)
    _write_cert(ca_path, ca_cert)
    meta_path.write_text(json.dumps({"ips": wanted}, ensure_ascii=False, indent=2), encoding="utf-8")
    return cert_path, key_path, ca_path


def _write_key(path: Path, key) -> None:
    path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )


def _write_cert(path: Path, cert) -> None:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
