"""Read a certificate from the server that uses it, the way a visitor's browser would."""

import socket
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.x509.oid import NameOID

from accessops.ports import CertificateFacts, OutsideError, Unavailable

TIMEOUT = 5  # seconds


class TlsProbe:
    def __init__(self, our_authority: Path | None = None) -> None:
        """`our_authority`: a certificate of our own CA, trusted together with the public ones."""
        self._trusting = ssl.create_default_context()
        if our_authority is not None:
            self._trusting.load_verify_locations(our_authority)

    def read(self, host: str, port: int) -> CertificateFacts:
        try:
            certificate, problem = self._shake_hands(host, port, self._trusting), ""
        except ssl.SSLCertVerificationError as error:
            # A visitor would be turned away here. We still want to know when it ends.
            problem = error.verify_message or "not trusted"
            anyone = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            anyone.check_hostname = False
            anyone.verify_mode = ssl.CERT_NONE
            certificate = self._shake_hands(host, port, anyone)
        issuer = certificate.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)
        return CertificateFacts(
            ends_at=certificate.not_valid_after_utc,
            issuer=str(issuer[0].value) if issuer else certificate.issuer.rfc4514_string(),
            problem=problem,
        )

    @staticmethod
    def _shake_hands(host: str, port: int, context: ssl.SSLContext) -> x509.Certificate:
        try:
            with (
                socket.create_connection((host, port), timeout=TIMEOUT) as plain,
                context.wrap_socket(plain, server_hostname=host) as secured,
            ):
                shown = secured.getpeercert(binary_form=True)
        except ssl.SSLCertVerificationError:
            raise
        except ssl.SSLError as error:
            raise OutsideError(f"{host}:{port}: no TLS: {error.reason}") from error
        except OSError as error:
            raise Unavailable(f"{host}:{port}: {type(error).__name__}") from error
        if shown is None:
            raise OutsideError(f"{host}:{port}: no certificate")
        return x509.load_der_x509_certificate(shown)
