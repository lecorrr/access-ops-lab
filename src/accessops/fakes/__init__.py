"""In-memory twins of the connectors.

Each one behaves the way the real thing was seen to behave, and the contract tests hold both to
it. They serve the tests and a desk that runs without any service at all.
"""

from accessops.fakes.accounts import FakeService
from accessops.fakes.secrets import FakeEnvelopes, FakePassword, FakeSecrets, FakeTokens
from accessops.fakes.upkeep import (
    FakeCertificates,
    FakeChat,
    FakeDomains,
    FakeDumper,
    FakeHrTable,
    FakeScratch,
    FakeVault,
)

__all__ = [
    "FakeCertificates",
    "FakeChat",
    "FakeDomains",
    "FakeDumper",
    "FakeEnvelopes",
    "FakeHrTable",
    "FakePassword",
    "FakeScratch",
    "FakeSecrets",
    "FakeService",
    "FakeTokens",
    "FakeVault",
]
