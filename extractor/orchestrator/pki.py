"""In-process CA and orchestrator signing key (spec 01 §13.1). Everything is ECDSA P-256.

data/pki/ca.key, ca.crt       — the CA nodes trust (pinned at enrollment)
data/pki/server.key, server.crt — gRPC server certificate for ORCHESTRATOR_PUBLIC_HOST, issued by the CA
data/pki/signing.key          — signs every Assign"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import uuid
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

NODE_URI_PREFIX = "urn:resume-extractor:node:"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> None:
    path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


def _load_key(path: Path) -> ec.EllipticCurvePrivateKey:
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def fingerprint(cert: x509.Certificate) -> bytes:
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).digest()


class PKI:
    def __init__(self, directory: str | Path, public_host: str):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        ca_key, ca_crt = self.dir / "ca.key", self.dir / "ca.crt"
        if not ca_key.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "resume-extractor CA")])
            cert = (
                x509.CertificateBuilder()
                .subject_name(name)
                .issuer_name(name)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(_now() - dt.timedelta(minutes=5))
                .not_valid_after(_now() + dt.timedelta(days=5 * 365))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(
                    x509.KeyUsage(
                        digital_signature=True,
                        key_cert_sign=True,
                        crl_sign=True,
                        content_commitment=False,
                        key_encipherment=False,
                        data_encipherment=False,
                        key_agreement=False,
                        encipher_only=False,
                        decipher_only=False,
                    ),
                    critical=True,
                )
                .sign(key, hashes.SHA256())
            )
            _write_key(ca_key, key)
            ca_crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        self.ca_key = _load_key(ca_key)
        self.ca_cert = x509.load_pem_x509_certificate(ca_crt.read_bytes())
        sk = self.dir / "signing.key"
        if not sk.exists():
            _write_key(sk, ec.generate_private_key(ec.SECP256R1()))
        self.signing_key = _load_key(sk)
        self._ensure_server_cert(public_host)

    @property
    def ca_pem(self) -> bytes:
        return self.ca_cert.public_bytes(serialization.Encoding.PEM)

    @property
    def signing_public_pem(self) -> str:
        return (
            self.signing_key.public_key()
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode()
        )

    def _ensure_server_cert(self, host: str) -> None:
        key_path, crt_path = self.dir / "server.key", self.dir / "server.crt"
        if crt_path.exists():
            cert = x509.load_pem_x509_certificate(crt_path.read_bytes())
            names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            if host in names.get_values_for_type(x509.DNSName) and cert.not_valid_after_utc > _now() + dt.timedelta(
                days=7
            ):
                self.server_key_pem, self.server_cert_pem = key_path.read_bytes(), crt_path.read_bytes()
                return
        key = ec.generate_private_key(ec.SECP256R1())
        sans = [x509.DNSName(host), x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(self.ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_now() - dt.timedelta(minutes=5))
            .not_valid_after(_now() + dt.timedelta(days=90))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(self.ca_key, hashes.SHA256())
        )
        _write_key(key_path, key)
        crt_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        self.server_key_pem, self.server_cert_pem = key_path.read_bytes(), crt_path.read_bytes()

    def issue_node_cert(self, csr_pem: bytes, node_id: uuid.UUID, ttl_hours: int = 24) -> x509.Certificate:
        csr = x509.load_pem_x509_csr(csr_pem)
        if not csr.is_signature_valid:
            raise ValueError("CSR signature is invalid")
        if not isinstance(csr.public_key(), ec.EllipticCurvePublicKey) or csr.public_key().curve.name != "secp256r1":
            raise ValueError("node keys must be ECDSA P-256")
        return (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(node_id))]))  # CSR subject ignored
            .issuer_name(self.ca_cert.subject)
            .public_key(csr.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_now() - dt.timedelta(minutes=5))
            .not_valid_after(_now() + dt.timedelta(hours=ttl_hours))
            .add_extension(
                x509.SubjectAlternativeName([x509.UniformResourceIdentifier(NODE_URI_PREFIX + str(node_id))]),
                critical=False,
            )
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(self.ca_key, hashes.SHA256())
        )


def node_id_from_cert(cert: x509.Certificate) -> str | None:
    try:
        uris = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
            x509.UniformResourceIdentifier
        )
    except x509.ExtensionNotFound:
        return None
    return next((u[len(NODE_URI_PREFIX) :] for u in uris if u.startswith(NODE_URI_PREFIX)), None)
