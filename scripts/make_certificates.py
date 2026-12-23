#!/usr/bin/env python3
"""Make what the outside world would give a real company: an authority, certificates of its two
sites, and the answers of a domain registry. All of it is invented and lives in the lab only.

    uv run scripts/make_certificates.py            make what is missing
    uv run scripts/make_certificates.py --renew    replace the certificate of api, as if renewed
"""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

FOLDER = Path(__file__).resolve().parents[1] / "stack/outside"
SITES = {"www.dzvin.example": 200, "api.dzvin.example": 9}  # host -> days left
DOMAINS = {"dzvin.example": 240, "dzvin-app.example": 12}


def named(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> None:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


def make_authority() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(named("Dzvin Lab CA"))
        .issuer_name(named("Dzvin Lab CA"))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )  # fmt: skip
    write_key(FOLDER / "authority/ca.key", key)
    # The keys of the sites stay readable: Caddy reads them under another uid. This one signs.
    (FOLDER / "authority/ca.key").chmod(0o600)
    (FOLDER / "authority/ca.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


def make_site(host: str, days: int) -> None:
    authority = x509.load_pem_x509_certificate((FOLDER / "authority/ca.pem").read_bytes())
    signer = serialization.load_pem_private_key(
        (FOLDER / "authority/ca.key").read_bytes(), password=None
    )
    if not isinstance(signer, ec.EllipticCurvePrivateKey):
        raise TypeError("authority/ca.key is not a key that this script makes")
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(named(host))
        .issuer_name(authority.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
            critical=False,
        )
        .sign(signer, hashes.SHA256())
    )
    write_key(FOLDER / f"sites/{host}.key", key)
    (FOLDER / f"sites/{host}.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


def make_registry() -> None:
    """RFC 9083, as short as it may be."""
    for name, days in DOMAINS.items():
        ends = datetime.now(UTC) + timedelta(days=days)
        answer = {
            "objectClassName": "domain",
            "ldhName": name,
            "status": ["active"],
            "events": [
                {"eventAction": "registration", "eventDate": "2019-03-01T10:00:00Z"},
                {"eventAction": "expiration", "eventDate": ends.strftime("%Y-%m-%dT%H:%M:%SZ")},
            ],
        }
        (FOLDER / "registry/domain" / name).write_text(json.dumps(answer, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n\n")[0])
    parser.add_argument("--renew", action="store_true", help="renew the certificate of api")
    renew = parser.parse_args().renew
    for name in ("authority", "sites", "registry/domain"):
        (FOLDER / name).mkdir(parents=True, exist_ok=True)
    if not (FOLDER / "authority/ca.pem").exists():
        make_authority()
    for host, days in SITES.items():
        if not (FOLDER / f"sites/{host}.pem").exists():
            make_site(host, days)
    if renew:
        make_site("api.dzvin.example", 90)
        print("api.dzvin.example: renewed for 90 days; reload Caddy to use it")
    if not any((FOLDER / "registry/domain").iterdir()):
        make_registry()
    print(f"{FOLDER.relative_to(FOLDER.parents[1])}: ready")


if __name__ == "__main__":
    main()
