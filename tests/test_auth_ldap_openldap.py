"""The "ldap" provider against a real directory
(docs/specs/speci_issue_8518.md, AC-9, AC-10): OpenLDAP, in a container.
Skipped without Docker and the image, which the tests never pull:

    docker pull osixia/openldap:1.5.0
"""

import shutil
import subprocess
import time

import pytest

pytest.importorskip("cryptography")

from ldap_server import free_port, make_certificates

from blitnoi import _blitnoi

IMAGE = "osixia/openldap:1.5.0"
PEOPLE = "ou=people,dc=example,dc=org"
GROUPS = "ou=groups,dc=example,dc=org"
ADMIN = "cn=admin,dc=example,dc=org"
PASSWORD = "the directory's passphrase"
ENTRIES = f"""\
dn: {PEOPLE}
objectClass: organizationalUnit
ou: people

dn: {GROUPS}
objectClass: organizationalUnit
ou: groups

dn: uid=alice,{PEOPLE}
objectClass: inetOrgPerson
uid: alice
cn: Alice M.
sn: Martin
displayName: Alice Martin
mail: alice@example.org
userPassword: {PASSWORD}

dn: cn=analysts,{GROUPS}
objectClass: groupOfNames
cn: analysts
member: uid=alice,{PEOPLE}
"""


def docker(*arguments: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *arguments], input=stdin, capture_output=True, text=True, check=False
    )


def available() -> bool:
    return (
        bool(shutil.which("docker"))
        and docker("image", "inspect", IMAGE).returncode == 0
    )


pytestmark = pytest.mark.skipif(not available(), reason=f"needs Docker and {IMAGE}")


@pytest.fixture(scope="module")
def openldap(tmp_path_factory):
    certificates = tmp_path_factory.mktemp("openldap")
    ca_file, *_ = make_certificates(certificates)
    for path in certificates.iterdir():
        path.chmod(0o644)
    certificates.chmod(0o755)
    tls, clear = free_port(), free_port()
    name = f"blitnoi-test-openldap-{tls}"
    started = docker(
        "run", "-d", "--rm", "--name", name,
        "-p", f"127.0.0.1:{tls}:636", "-p", f"127.0.0.1:{clear}:389",
        "-e", "LDAP_DOMAIN=example.org", "-e", "LDAP_ADMIN_PASSWORD=adminsecret",
        "-e", "LDAP_TLS_CRT_FILENAME=server.pem", "-e", "LDAP_TLS_KEY_FILENAME=server.key",
        "-e", "LDAP_TLS_CA_CRT_FILENAME=ca.pem", "-e", "LDAP_TLS_VERIFY_CLIENT=never",
        "-v", f"{certificates}:/container/service/slapd/assets/certs",
        IMAGE, "--copy-service",
    )  # fmt: skip
    if started.returncode != 0:
        pytest.skip(f"the container did not start: {started.stderr}")
    try:
        deadline = time.monotonic() + 60
        while True:
            added = docker(
                "exec", "-i", name, "ldapadd", "-x", "-D", ADMIN, "-w", "adminsecret",
                stdin=ENTRIES,
            )  # fmt: skip
            if added.returncode == 0:
                break
            if time.monotonic() > deadline:
                pytest.skip(f"the directory did not start: {added.stderr}")
            time.sleep(1)
        settings = {
            "urls": [f"ldaps://localhost:{tls}"], "start_tls": False,
            "allow_plaintext": False, "ca_file": ca_file, "timeout": 5.0,
            "bind_dn": ADMIN, "bind_password": "adminsecret",
            "user_base": PEOPLE, "user_filter": "(uid={username})", "user_dn_template": "",
            "attributes": [("email", "mail"), ("name", "displayName")],
            "group_base": GROUPS, "group_filter": "(member={dn})", "nested_groups": False,
            "clear_url": f"ldap://localhost:{clear}",
        }  # fmt: skip
        # The directory listens over TLS a moment after it takes entries: a
        # wait of its own, which a slow start of the container does not eat.
        deadline = time.monotonic() + 60
        while problem := _blitnoi.ldap_probe(config(settings))[0]:
            if time.monotonic() > deadline:
                logs = docker("logs", "--tail", "30", name)
                pytest.fail(
                    f"the directory did not answer over TLS: {problem}\n"
                    f"{logs.stdout}{logs.stderr}"
                )
            time.sleep(1)
        yield settings
    finally:
        docker("rm", "-f", name)


def config(openldap, **changes):
    return {**{k: v for k, v in openldap.items() if k != "clear_url"}, **changes}


ENTRY = (
    f"uid=alice,{PEOPLE}",
    {"name": "Alice Martin", "email": "alice@example.org"},
    [f"cn=analysts,{GROUPS}"],
)


def test_search_then_bind_direct_bind_and_start_tls_sign_in(openldap):
    answer = _blitnoi.ldap_authenticate(config(openldap), "alice", PASSWORD)
    assert answer[:2] == ("accepted", ENTRY), answer
    direct = config(
        openldap, bind_dn="", bind_password="", user_base="",
        user_dn_template=f"uid={{username}},{PEOPLE}",
    )  # fmt: skip
    # This directory lets its users read their own entry, not the groups:
    # with direct bind, groups are what the one who signs in may read.
    answer = _blitnoi.ldap_authenticate(direct, "alice", PASSWORD)
    assert answer[:2] == ("accepted", (*ENTRY[:2], [])), answer
    assert any("result code 32" in text for ok, text in answer[3] if not ok)
    start_tls = config(openldap, urls=[openldap["clear_url"]], start_tls=True)
    answer = _blitnoi.ldap_authenticate(start_tls, "alice", PASSWORD)
    assert answer[:2] == ("accepted", ENTRY), answer
    assert _blitnoi.ldap_lookup(config(openldap), "alice")[:2] == ("accepted", ENTRY)


def test_what_the_directory_refuses(openldap):
    assert (
        _blitnoi.ldap_authenticate(config(openldap), "alice", "not it")[0] == "refused"
    )
    assert _blitnoi.ldap_authenticate(config(openldap), "*)(uid=*", "x")[::2] == (
        "refused", "no entry",
    )  # fmt: skip
    assert _blitnoi.ldap_authenticate(config(openldap), "alice", "")[::2] == (
        "refused",
        "empty",
    )
    unknown = _blitnoi.ldap_authenticate(
        config(openldap, ca_file=None), "alice", PASSWORD
    )
    assert unknown[0] == "unavailable"
    assert "UnknownIssuer" in unknown[2]
    clear = _blitnoi.ldap_authenticate(
        config(openldap, urls=[openldap["clear_url"]]), "alice", PASSWORD
    )
    assert clear[0] == "unavailable"
    assert "not encrypted" in clear[2]
