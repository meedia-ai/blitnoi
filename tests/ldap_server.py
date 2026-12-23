# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A small LDAP directory for the tests of the "ldap" provider
(docs/specs/speci_issue_8518.md): simple binds, searches with the filters
Blitnoï sends, Active Directory's matching rule for nested groups, over TLS,
StartTLS or in clear. It records every bind it is asked, which tests read:
an attempt that must not reach the directory leaves none."""

from __future__ import annotations

import contextlib
import datetime
import ipaddress
import socket
import socketserver
import ssl
import threading
from pathlib import Path

MATCHING_RULE_IN_CHAIN = "1.2.840.113556.1.4.1941"
START_TLS = "1.3.6.1.4.1.1466.20037"


# BER.


def _length(size: int) -> bytes:
    if size < 0x80:
        return bytes([size])
    encoded = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(encoded)]) + encoded


def tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _length(len(content)) + content


def integer(value: int, tag: int = 0x02) -> bytes:
    return tlv(
        tag, value.to_bytes(max(1, (value.bit_length() + 8) // 8), "big", signed=True)
    )


def octets(value: str | bytes, tag: int = 0x04) -> bytes:
    return tlv(tag, value.encode() if isinstance(value, str) else value)


def parse(data: bytes, at: int = 0) -> tuple[int, bytes, int]:
    """The tag and the content of the element at `at`, and where the next
    one starts."""
    tag = data[at]
    size = data[at + 1]
    at += 2
    if size & 0x80:
        count = size & 0x7F
        size = int.from_bytes(data[at : at + count], "big")
        at += count
    return tag, data[at : at + size], at + size


def children(content: bytes) -> list[tuple[int, bytes]]:
    found, at = [], 0
    while at < len(content):
        tag, value, at = parse(content, at)
        found.append((tag, value))
    return found


# The directory.


def normalize(name: str) -> str:
    return ",".join(part.strip() for part in name.split(",")).casefold()


class Directory:
    """Entries by distinguished name: their attributes, and the password a
    bind as them takes."""

    def __init__(self) -> None:
        self.entries: dict[str, dict[str, list[str]]] = {}
        self.names: dict[str, str] = {}
        self.passwords: dict[str, str] = {}
        self.binds: list[str] = []
        self.searches: list[tuple[str, str]] = []
        self.lock = threading.Lock()

    def add(self, name: str, password: str | None = None, **attributes) -> None:
        key = normalize(name)
        self.names[key] = name
        self.entries[key] = {
            attribute: values if isinstance(values, list) else [values]
            for attribute, values in attributes.items()
        }
        if password is not None:
            self.passwords[key] = password

    def remove(self, name: str) -> None:
        for table in (self.entries, self.names, self.passwords):
            table.pop(normalize(name), None)

    def bind(self, name: str, password: str) -> int:
        with self.lock:
            self.binds.append(name)
        if not password:
            # An unauthenticated bind, which most directories answer with
            # success (RFC 4513, section 5.1.2).
            return 0
        return 0 if self.passwords.get(normalize(name)) == password else 49

    def _in_chain(
        self, group: dict[str, list[str]], member: str, seen: set[str]
    ) -> bool:
        for name in group.get("member", []):
            key = normalize(name)
            if key == member:
                return True
            if key not in seen and key in self.entries:
                seen.add(key)
                if self._in_chain(self.entries[key], member, seen):
                    return True
        return False

    def matches(self, entry: dict[str, list[str]], tag: int, content: bytes) -> bool:
        if tag in {0xA0, 0xA1}:
            results = [self.matches(entry, *child) for child in children(content)]
            return all(results) if tag == 0xA0 else any(results)
        if tag == 0xA2:
            return not self.matches(entry, *children(content)[0])
        if tag == 0x87:
            attribute = content.decode().casefold()
            return attribute == "objectclass" or any(
                name.casefold() == attribute for name in entry
            )
        if tag == 0xA3:
            # pylint: disable-next=unbalanced-tuple-unpacking
            (_, attribute), (_, value) = children(content)
            wanted = value.decode().casefold()
            return any(
                candidate.casefold() == wanted
                for name, values in entry.items()
                if name.casefold() == attribute.decode().casefold()
                for candidate in values
            )
        if tag == 0xA9:
            parts = dict(children(content))
            if parts.get(0x81, b"").decode() != MATCHING_RULE_IN_CHAIN:
                return False
            return self._in_chain(entry, normalize(parts[0x83].decode()), set())
        return False

    def search(self, base: str, scope: int, filter_: tuple[int, bytes]) -> list[str]:
        base_key = normalize(base)
        found = []
        for key, entry in self.entries.items():
            if scope == 0:
                inside = key == base_key
            else:
                inside = key == base_key or key.endswith("," + base_key)
            if inside and self.matches(entry, *filter_):
                found.append(key)
        return found


def _filter_text(tag: int, content: bytes) -> str:
    """A filter, as the text it was written as, for the tests to read."""
    if tag in {0xA0, 0xA1}:
        inner = "".join(_filter_text(*child) for child in children(content))
        return f"({'&' if tag == 0xA0 else '|'}{inner})"
    if tag == 0xA3:
        # pylint: disable-next=unbalanced-tuple-unpacking
        (_, attribute), (_, value) = children(content)
        return f"({attribute.decode()}={value.decode()})"
    if tag == 0x87:
        return f"({content.decode()}=*)"
    if tag == 0xA9:
        parts = dict(children(content))
        return (
            f"({parts[0x82].decode()}:{parts[0x81].decode()}:={parts[0x83].decode()})"
        )
    return f"(?{tag:#x})"


class _Handler(socketserver.BaseRequestHandler):
    def _read_message(self) -> bytes | None:
        header = self._read(2)
        if header is None:
            return None
        size = header[1]
        extra = b""
        if size & 0x80:
            extra = self._read(size & 0x7F)
            if extra is None:
                return None
            size = int.from_bytes(extra, "big")
        body = self._read(size)
        return None if body is None else header + extra + body

    def _read(self, size: int) -> bytes | None:
        data = b""
        while len(data) < size:
            try:
                chunk = self.request.recv(size - len(data))
            except OSError:
                return None
            if not chunk:
                return None
            data += chunk
        return data

    def _result(self, message_id: int, tag: int, code: int, extra: bytes = b"") -> None:
        body = integer(code, 0x0A) + octets("") + octets("") + extra
        self.request.sendall(tlv(0x30, integer(message_id) + tlv(tag, body)))

    def handle(self) -> None:
        directory: Directory = self.server.directory
        with contextlib.suppress(OSError, ssl.SSLError):
            if self.server.tls_context is not None and not self.server.start_tls:
                self.request = self.server.tls_context.wrap_socket(
                    self.request, server_side=True
                )
            while (message := self._read_message()) is not None:
                _, content, _ = parse(message)
                (_, raw_id), (tag, operation), *_ = children(content)
                message_id = int.from_bytes(raw_id, "big")
                if tag == 0x60:
                    # pylint: disable-next=unbalanced-tuple-unpacking
                    (_, _version), (_, name), (_, password) = children(operation)
                    code = directory.bind(name.decode(), password.decode())
                    self._result(message_id, 0x61, code)
                elif tag == 0x63:
                    fields = children(operation)
                    base = fields[0][1].decode()
                    scope = int.from_bytes(fields[1][1], "big")
                    with directory.lock:
                        directory.searches.append((base, _filter_text(*fields[6])))
                    wanted = {
                        value.decode().casefold() for _, value in children(fields[7][1])
                    }
                    for key in directory.search(base, scope, fields[6]):
                        attributes = b"".join(
                            tlv(
                                0x30,
                                octets(name)
                                + tlv(
                                    0x31, b"".join(octets(value) for value in values)
                                ),
                            )
                            for name, values in directory.entries[key].items()
                            if name.casefold() in wanted or "*" in wanted
                        )
                        entry = octets(directory.names[key]) + tlv(0x30, attributes)
                        self.request.sendall(
                            tlv(0x30, integer(message_id) + tlv(0x64, entry))
                        )
                    self._result(message_id, 0x65, 0)
                elif tag == 0x77:
                    name = dict(children(operation)).get(0x80, b"").decode()
                    if name == START_TLS and self.server.start_tls:
                        self._result(message_id, 0x78, 0)
                        self.request = self.server.tls_context.wrap_socket(
                            self.request, server_side=True
                        )
                    else:
                        self._result(message_id, 0x78, 2)
                elif tag == 0x42:
                    return


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _Server6(_Server):
    address_family = socket.AF_INET6


class LdapServer:
    """A directory that listens on a port of the loopback interface, at
    both of its addresses: `localhost` is `::1` first on Windows, where a
    port nobody listens on takes two seconds to refuse."""

    def __init__(self, certificates: Path | None, *, start_tls: bool = False) -> None:
        self.directory = Directory()
        self._servers = [_Server(("127.0.0.1", 0), _Handler)]
        self.port = self._servers[0].server_address[1]
        # Where there is no IPv6, or the port is taken there, IPv4 answers.
        with contextlib.suppress(OSError):
            self._servers.append(_Server6(("::1", self.port), _Handler))
        self.ca_file = ""
        context = None
        if certificates is not None:
            self.ca_file, certificate, key = make_certificates(certificates)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate, key)
        scheme = "ldaps" if certificates is not None and not start_tls else "ldap"
        self.url = f"{scheme}://localhost:{self.port}"
        for server in self._servers:
            server.directory = self.directory
            server.start_tls = start_tls
            server.tls_context = context
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()


def make_certificates(folder: Path) -> tuple[str, str, str]:
    """An authority, and a certificate it signed for localhost: the paths
    of the authority's certificate, the server's, and the server's key."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.UTC)

    def name(common: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (
        x509.CertificateBuilder()
        .subject_name(name("Test authority"))
        .issuer_name(name("Test authority"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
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
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name("localhost"))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    paths = [folder / "ca.pem", folder / "server.pem", folder / "server.key"]
    paths[0].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths[1].write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    paths[2].write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(paths[0]), str(paths[1]), str(paths[2])


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
