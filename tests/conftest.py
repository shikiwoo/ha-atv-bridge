"""Shared pytest fixtures for ha-atv-bridge tests."""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import ipaddress
import json
import ssl
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

REPO_ROOT = Path(__file__).resolve().parent.parent
VECTORS_PATH = REPO_ROOT / "protocol" / "vectors" / "v1_messages.json"


def _install_ha_free_package_shim() -> None:
    """Allow importing pure-Python submodules when Home Assistant isn't installed (e.g. Windows).

    HA Core depends on Unix-only `fcntl`, so importing `custom_components.ha_atv_bridge.__init__`
    fails on native Windows. When `homeassistant` is absent, register lightweight namespace packages
    so `const`, `models`, `client`, and `recovery` can still be imported and unit-tested directly.
    """
    if importlib.util.find_spec("homeassistant") is not None:
        return
    cc_pkg_name = "custom_components"
    ha_pkg_name = "custom_components.ha_atv_bridge"
    if cc_pkg_name not in sys.modules:
        cc_mod = types.ModuleType(cc_pkg_name)
        cc_mod.__path__ = [str(REPO_ROOT / "custom_components")]
        sys.modules[cc_pkg_name] = cc_mod
    if ha_pkg_name not in sys.modules:
        ha_mod = types.ModuleType(ha_pkg_name)
        ha_mod.__path__ = [str(REPO_ROOT / "custom_components" / "ha_atv_bridge")]
        sys.modules[ha_pkg_name] = ha_mod


_install_ha_free_package_shim()


@pytest.fixture(autouse=True, scope="session")
def _prestart_pycares_shutdown_thread() -> None:
    """Start pycares' global channel-shutdown thread before any test runs.

    pycares >= 4.9 lazily starts one daemon thread the first time a Channel is created.
    pytest-homeassistant-custom-component's verify_cleanup snapshots threads per test, so
    whichever test first triggers aiohttp's DNS resolver gets blamed for a "lingering" thread.
    Starting it here (session scope runs before function-scoped fixtures) puts it in the baseline.
    """
    try:
        import pycares
    except ImportError:
        return
    pycares.Channel().close()


@pytest.fixture(autouse=True)
def _enable_loopback_sockets():
    """Re-enable sockets that pytest-homeassistant-custom-component blocks.

    That plugin (via pytest-socket) disables socket.socket for every test, but the client
    tests deliberately run real TLS/HTTP servers on 127.0.0.1. Its host allowlist (loopback
    only) stays active, so tests still can't reach the outside network. When the plugin isn't
    installed (e.g. native Windows without HA), this is a no-op.
    """
    try:
        import pytest_socket
    except ImportError:
        yield
        return
    pytest_socket.enable_socket()
    yield
    pytest_socket.disable_socket(allow_unix_socket=True)


def generate_tls_cert_and_fp(
    tmp_dir: Path,
    common_name: str = "ha-atv-bridge-test",
    prefix: str = "bridge",
) -> tuple[ssl.SSLContext, str]:
    """Generate an ephemeral ECDSA P-256 self-signed TLS cert and return (ctx, fp_hex)."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)

    subject = issuer = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, common_name)]
    )
    san = x509.SubjectAlternativeName(
        [
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
            x509.DNSName("localhost"),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(hours=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(san, critical=False)
        .sign(private_key, hashes.SHA256())
    )

    cert_der = cert.public_bytes(serialization.Encoding.DER)
    cert_fp_hex = hashlib.sha256(cert_der).hexdigest().lower()

    cert_path = tmp_dir / f"{prefix}_cert.pem"
    key_path = tmp_dir / f"{prefix}_key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )

    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return ssl_ctx, cert_fp_hex


@pytest.fixture
def tls_cert_and_fp(tmp_path_factory: pytest.TempPathFactory) -> tuple[ssl.SSLContext, str]:
    """Return an ephemeral ECDSA P-256 server SSLContext and lowercase SHA-256 DER hex."""
    cert_dir = tmp_path_factory.mktemp("tls_primary")
    return generate_tls_cert_and_fp(cert_dir, common_name="ha-atv-bridge-primary", prefix="p")


@pytest.fixture
def alt_tls_cert_and_fp(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[ssl.SSLContext, str]:
    """Return a second independent ephemeral ECDSA P-256 server SSLContext and fingerprint."""
    cert_dir = tmp_path_factory.mktemp("tls_alt")
    return generate_tls_cert_and_fp(cert_dir, common_name="ha-atv-bridge-alt", prefix="a")


@pytest.fixture(scope="session")
def v1_vectors() -> dict[str, Any]:
    """Load shared wire protocol v1 test vectors."""
    return json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
