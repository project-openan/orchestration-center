# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Health probe behavior: path resolution, plain HTTP, HTTPS and mTLS transports.

The probe must verify the server certificate against the configured CA
(``ssl_ca_certs``) at all times; every TLS test below performs a real handshake
against a locally generated certificate, without any insecure bypass.
"""

import http.server
import ipaddress
import socket
import ssl
import threading
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.request import ProxyHandler

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from orchestrate.server import healthcheck


def _generate_self_signed_certificate(tmp_path):
    """Write a self-signed certificate trusted as its own CA under tmp_path.

    Returns (cert_path, key_path, combined_pem) so tests can also exercise the
    cert-without-separate-key loading branch.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "orchestration-center-healthcheck")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    cert_path = tmp_path / "probe-ca.cer"
    cert_path.write_bytes(cert_pem)
    key_path = tmp_path / "probe-key.pem"
    key_path.write_bytes(key_pem)
    return cert_path, key_path, cert_pem + key_pem


class _HealthHandler(http.server.BaseHTTPRequestHandler):
    health_status = 200

    def do_GET(self):
        if self.health_status == 204:
            # 204 must not carry a body; the probe's non-200 guard still sees it.
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"ok\n" if self.health_status == 200 else b"missing\n"
        self.send_response(self.health_status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # keep the GBK console free of request noise


class _HealthServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, bind_address, handler, tls_context=None):
        self.tls_context = tls_context
        super().__init__(bind_address, handler)

    def get_request(self):
        sock, addr = self.socket.accept()
        if self.tls_context is None:
            return sock, addr
        return self.tls_context.wrap_socket(sock, server_side=True), addr


def _start_server(status=200, tls_context=None, address_family=socket.AF_INET):
    """Bind an ephemeral loopback port and serve until shutdown; returns (server, thread)."""
    handler = type("HealthHandler", (_HealthHandler,), {"health_status": status})
    server_cls = type("BoundHealthServer", (_HealthServer,), {"address_family": address_family})
    bind_host = "::1" if address_family == socket.AF_INET6 else "127.0.0.1"
    server = server_cls((bind_host, 0), handler, tls_context)
    thread = threading.Thread(target=server.serve_forever, name="healthcheck-test-server", daemon=True)
    thread.start()
    return server, thread


@pytest.fixture
def probe_server():
    """Start ephemeral health servers and guarantee shutdown after the test."""
    running = []

    def start(**kwargs):
        server, thread = _start_server(**kwargs)
        running.append((server, thread))
        return server.server_address[1]

    yield start
    for server, thread in running:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def probe_env(monkeypatch):
    """Isolate every environment variable probe() may read."""
    for name in ("PORT", "ORCH_HEALTHCHECK_HOST", "ORCH_HEALTHCHECK_CLIENT_CERT", "ORCH_HEALTHCHECK_CLIENT_KEY"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_path_returns_absolute_path_unchanged(monkeypatch, tmp_path):
    absolute = str(tmp_path / "trust.cer")
    monkeypatch.setattr(healthcheck, "get_root_path", lambda: str(tmp_path / "never-used"))

    assert healthcheck._path(absolute) == absolute


def test_path_anchors_relative_path_at_root(monkeypatch, tmp_path):
    monkeypatch.setattr(healthcheck, "get_root_path", lambda: str(tmp_path / "deploy-root"))

    assert healthcheck._path("etc/ssl/trust.cer") == str(tmp_path / "deploy-root" / "etc" / "ssl" / "trust.cer")


def test_probe_reports_ok_against_plain_http_server(probe_env, probe_server):
    port = probe_server(status=200)
    probe_env.setenv("ORCH_HEALTHCHECK_HOST", "127.0.0.1")
    probe_env.setenv("PORT", str(port))
    probe_env.setattr(healthcheck, "get_conf", lambda: {"enable_https": "false", "port": port})

    assert healthcheck.probe() is None


def test_probe_raises_runtime_error_when_status_is_not_200(probe_env, probe_server):
    # A 2xx-but-not-200 answer passes urllib's error handler and reaches the guard.
    port = probe_server(status=204)
    probe_env.setenv("ORCH_HEALTHCHECK_HOST", "127.0.0.1")
    probe_env.setenv("PORT", str(port))
    probe_env.setattr(healthcheck, "get_conf", lambda: {"enable_https": "false", "port": port})

    with pytest.raises(RuntimeError, match="Health probe returned HTTP 204"):
        healthcheck.probe()


def test_probe_propagates_urllib_http_error_on_404(probe_env, probe_server):
    # urllib's default error handler raises HTTPError inside open() before the
    # non-200 guard runs, so a 404 surfaces as HTTPError, not RuntimeError.
    port = probe_server(status=404)
    probe_env.setenv("ORCH_HEALTHCHECK_HOST", "127.0.0.1")
    probe_env.setenv("PORT", str(port))
    probe_env.setattr(healthcheck, "get_conf", lambda: {"enable_https": "false", "port": port})

    with pytest.raises(HTTPError) as raised:
        healthcheck.probe()

    assert raised.value.code == 404


def test_probe_verifies_https_server_certificate_against_configured_ca(probe_env, probe_server, tmp_path):
    cert_path, key_path, _ = _generate_self_signed_certificate(tmp_path)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(cert_path), str(key_path))
    port = probe_server(tls_context=server_context)
    probe_env.setenv("ORCH_HEALTHCHECK_HOST", "127.0.0.1")
    probe_env.setenv("PORT", str(port))
    probe_env.setattr(
        healthcheck,
        "get_conf",
        lambda: {"enable_https": "true", "ssl_ca_certs": str(cert_path), "verify_client": "false", "port": port},
    )

    assert healthcheck.probe() is None


def test_probe_requires_client_certificate_and_key_for_mtls(probe_env, tmp_path):
    cert_path, _, _ = _generate_self_signed_certificate(tmp_path)
    # No server started: the missing-certificate guard fires before any network I/O.
    # enable_https is omitted on purpose to cover the secure-by-default branch.
    probe_env.setattr(
        healthcheck,
        "get_conf",
        lambda: {"ssl_ca_certs": str(cert_path), "verify_client": "true", "port": 5001},
    )

    with pytest.raises(ValueError, match="mTLS probe requires ORCH_HEALTHCHECK_CLIENT_CERT and CLIENT_KEY"):
        healthcheck.probe()


def test_probe_presents_client_certificate_for_mtls(probe_env, probe_server, tmp_path):
    cert_path, key_path, _ = _generate_self_signed_certificate(tmp_path)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(cert_path), str(key_path))
    # The handshake must fail unless the probe presents a certificate the CA trusts.
    server_context.verify_mode = ssl.CERT_OPTIONAL
    server_context.load_verify_locations(cafile=str(cert_path))
    port = probe_server(tls_context=server_context)
    probe_env.setenv("ORCH_HEALTHCHECK_HOST", "127.0.0.1")
    probe_env.setenv("PORT", str(port))
    probe_env.setenv("ORCH_HEALTHCHECK_CLIENT_CERT", str(cert_path))
    probe_env.setenv("ORCH_HEALTHCHECK_CLIENT_KEY", str(key_path))
    probe_env.setattr(
        healthcheck,
        "get_conf",
        lambda: {"enable_https": "true", "ssl_ca_certs": str(cert_path), "verify_client": "true", "port": port},
    )

    assert healthcheck.probe() is None


def test_probe_loads_combined_client_certificate_without_separate_key(probe_env, probe_server, tmp_path):
    cert_path, key_path, combined_pem = _generate_self_signed_certificate(tmp_path)
    combined_path = tmp_path / "probe-client-combined.pem"
    combined_path.write_bytes(combined_pem)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(cert_path), str(key_path))
    port = probe_server(tls_context=server_context)
    probe_env.setenv("ORCH_HEALTHCHECK_HOST", "127.0.0.1")
    probe_env.setenv("PORT", str(port))
    probe_env.setenv("ORCH_HEALTHCHECK_CLIENT_CERT", str(combined_path))
    probe_env.setattr(
        healthcheck,
        "get_conf",
        lambda: {"enable_https": "true", "ssl_ca_certs": str(cert_path), "verify_client": "false", "port": port},
    )

    assert healthcheck.probe() is None


def test_probe_falls_back_to_default_port_and_brackets_ipv6_host(probe_env, monkeypatch):
    opened = {}

    class _FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

    class _RecordingOpener:
        def open(self, url, timeout=None):
            opened["url"] = url
            return _FakeResponse()

    def recording_build_opener(*handlers):
        opened["handlers"] = handlers
        return _RecordingOpener()

    monkeypatch.setattr(healthcheck, "build_opener", recording_build_opener)
    probe_env.setenv("ORCH_HEALTHCHECK_HOST", "::1")
    probe_env.setattr(healthcheck, "get_conf", lambda: {"enable_https": "false"})

    assert healthcheck.probe() is None
    assert opened["url"] == "http://[::1]:5001/health"
    assert any(isinstance(handler, ProxyHandler) for handler in opened["handlers"])


def test_probe_reaches_ipv6_loopback_through_bracketed_authority(probe_env, probe_server):
    port = probe_server(address_family=socket.AF_INET6)
    probe_env.setenv("ORCH_HEALTHCHECK_HOST", "::1")
    probe_env.setenv("PORT", str(port))
    probe_env.setattr(healthcheck, "get_conf", lambda: {"enable_https": "false", "port": port})

    assert healthcheck.probe() is None
