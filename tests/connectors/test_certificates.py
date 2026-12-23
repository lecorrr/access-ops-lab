"""Certificates are read from a real TLS server that the tests start with certificates of
their own."""

import socket
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from accessops.connectors.certificates import TlsProbe
from accessops.ports import OutsideError, Unavailable

NOW = datetime.now(UTC).replace(microsecond=0)
Key = ec.EllipticCurvePrivateKey


def signed(
    name: str, key: Key, by: str, signer: Key, days: int, authority: bool = False
) -> x509.Certificate:
    def called(common_name: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])

    builder = (
        x509.CertificateBuilder()
        .subject_name(called(name))
        .issuer_name(called(by))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=30))
        .not_valid_after(NOW + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), critical=False
        )
    )
    if authority:
        usage = dict.fromkeys(
            ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
             "key_agreement", "encipher_only", "decipher_only"), False,
        )  # fmt: skip
        builder = builder.add_extension(
            x509.KeyUsage(key_cert_sign=True, crl_sign=True, **usage), critical=True
        ).add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    else:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False
        )
    return builder.sign(signer, hashes.SHA256())


class Authority:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._key = ec.generate_private_key(ec.SECP256R1())
        certificate = signed("Test CA", self._key, "Test CA", self._key, 300, authority=True)
        self.path = folder / "ca.pem"
        self.path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))

    def server(self, name: str, days: int) -> ssl.SSLContext:
        key = ec.generate_private_key(ec.SECP256R1())
        certificate = signed(name, key, "Test CA", self._key, days)
        path = self._folder / f"{name}{days}.pem"
        path.write_bytes(
            certificate.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path)
        return context


@pytest.fixture(scope="module")
def authority(tmp_path_factory: pytest.TempPathFactory) -> Authority:
    return Authority(tmp_path_factory.mktemp("authority"))


@contextmanager
def listening(context: ssl.SSLContext | None) -> Iterator[int]:
    """Greets every visitor with TLS, or with plain words when there is no context."""
    door = socket.create_server(("127.0.0.1", 0))

    def greet() -> None:
        while True:
            try:
                plain, _ = door.accept()
            except OSError:
                return  # the door was closed: the test is over
            with plain:
                try:
                    if context is None:
                        plain.sendall(b"220 mail.example ESMTP\r\n")
                    else:
                        context.wrap_socket(plain, server_side=True).close()
                except OSError:
                    pass  # the visitor did not like what it saw

    thread = threading.Thread(target=greet)
    thread.start()
    try:
        yield door.getsockname()[1]
    finally:
        door.shutdown(socket.SHUT_RDWR)
        door.close()
        thread.join()


def test_a_good_certificate_tells_its_end_and_its_issuer(authority: Authority) -> None:
    with listening(authority.server("localhost", 40)) as port:
        facts = TlsProbe(authority.path).read("localhost", port)
    assert (facts.ends_at, facts.issuer, facts.problem) == (
        NOW + timedelta(days=40), "Test CA", "",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("name", "days", "trusted", "problem"),
    [
        ("localhost", -1, True, "certificate has expired"),
        ("other.example", 40, True, "Hostname mismatch"),
        ("localhost", 40, False, "unable to get local issuer certificate"),
    ],
)
def test_a_certificate_that_visitors_refuse_still_tells_when_it_ends(
    authority: Authority, name: str, days: int, trusted: bool, problem: str
) -> None:
    with listening(authority.server(name, days)) as port:
        facts = TlsProbe(authority.path if trusted else None).read("localhost", port)
    assert facts.ends_at == NOW + timedelta(days=days)
    assert problem in facts.problem


def test_a_server_without_tls_or_without_life_is_an_error(authority: Authority) -> None:
    with listening(None) as port, pytest.raises(OutsideError, match=f"localhost:{port}: no TLS"):
        TlsProbe(authority.path).read("localhost", port)
    with pytest.raises(Unavailable, match=f"localhost:{port}: ConnectionRefusedError"):
        TlsProbe(authority.path).read("localhost", port)
