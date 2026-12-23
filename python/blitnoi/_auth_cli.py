# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi auth`, a Blitnoï extension (docs/specs/speci_issue_8518.md,
FR-19): account management from a terminal, on the store the configuration
names. This is how the first administrator is made, and how an operator
repairs: whoever runs it already has the store.
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path
from typing import Any

from blitnoi import _config
from blitnoi.errors import StreamlitAPIException

_USER_COMMANDS = {
    "list": "list the accounts",
    "show": "show an account, and where it is signed in",
    "roles": "set an account's local roles",
    "disable": "disable an account, which ends its sign-ins",
    "enable": "enable an account",
    "unlock": "clear an account's throttling",
    "delete": "delete an account, its sign-ins and its links",
    "passwd": "set a local account's password, asked twice without echo",
    "invite": "print an invitation link",
    "reset": "print a reset link",
    "revoke": "end an account's sign-ins everywhere",
}


def add_parser(commands: Any) -> None:
    """Adds `auth` to the commands of `blitnoi`."""
    auth = commands.add_parser(
        "auth",
        help="manage accounts and check the directory",
        description=(
            "Manage the accounts of blitnoi.auth.providers, and check the "
            "directory's configuration: a Blitnoï extension. The store is the "
            "one the configuration names: give --script, whose config.toml is "
            "read and beside which the default store is."
        ),
    )
    auth.add_argument(
        "--script", help="the app script, whose config is read", default=None
    )
    kinds = auth.add_subparsers(dest="auth_command", required=True)

    user = kinds.add_parser("user", help="manage accounts")
    actions = user.add_subparsers(dest="user_command", required=True)
    add = actions.add_parser(
        "add",
        help="create a local account",
        description=(
            "Create a local account. Asks for a password twice, without echo, "
            "or prints an invitation with --invite."
        ),
    )
    add.add_argument("username")
    add.add_argument("--role", action="append", default=[], help="a role; repeatable")
    add.add_argument("--name")
    add.add_argument("--email")
    add.add_argument("--invite", action="store_true", help="print an invitation link")
    add.add_argument(
        "--must-change",
        action="store_true",
        help="the owner chooses a new password at their first sign-in",
    )
    add.add_argument("--url", help="the app's URL, for the link")
    for name, text in _USER_COMMANDS.items():
        action = actions.add_parser(
            name, help=text, description=text.capitalize() + "."
        )
        if name != "list":
            action.add_argument("username")
        if name == "roles":
            action.add_argument("role", nargs="*", help="the roles; none removes them")
        if name == "passwd":
            action.add_argument("--must-change", action="store_true")
        if name in {"invite", "reset"}:
            action.add_argument("--url", help="the app's URL, for the link")

    ldap = kinds.add_parser("ldap", help="check the directory")
    ldap_actions = ldap.add_subparsers(dest="ldap_command", required=True)
    check = ldap_actions.add_parser(
        "check",
        help="connect to the directory, and say what it answers",
        description=(
            "Connect, bind the service account, and print each step. With a "
            "username, ask for its password and try the bind, then print its "
            "entry, its attributes, its groups and the roles they map to. "
            "With --no-bind, or an empty password, which never reaches the "
            "directory, only look the entry up with the service account."
        ),
    )
    check.add_argument("username", nargs="?")
    check.add_argument(
        "--no-bind", action="store_true", help="do not ask for the password"
    )

    imported = kinds.add_parser(
        "import",
        help="create the accounts of another package's file",
        description=(
            "Create the accounts of a Streamlit-Authenticator file: usernames, "
            "names, addresses, roles and bcrypt hashes, which become Argon2id "
            "at each account's next sign-in."
        ),
    )
    imported.add_argument(
        "--from", dest="source", required=True, choices=["streamlit-authenticator"]
    )
    imported.add_argument("file")


def _ask_password(prompt: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    return sys.stdin.readline().rstrip("\n")


def _new_password(account: dict[str, Any]) -> str | None:
    from blitnoi import _auth_local, _auth_pages  # noqa: PLC0415

    password = _ask_password("Password: ")
    if password != _ask_password("Password, again: "):
        print("Error: the two passwords are not the same.", file=sys.stderr)
        return None
    problem = _auth_local.password_problem(password, account)
    if problem:
        minimum = _config.get_option("blitnoi.users.minLength")
        text = _auth_pages.TEXTS[problem].replace("{n}", str(minimum))
        print(f"Error: {text}", file=sys.stderr)
        return None
    return password


def _print_user(user: Any) -> None:
    print(f"{user.username}")
    print(f"  provider: {user.provider}")
    print(f"  name: {user.name or ''}")
    print(f"  email: {user.email or ''}")
    print(f"  roles: {', '.join(user.roles)}")
    if user.local_roles != user.roles:
        print(f"  local roles: {', '.join(user.local_roles)}")
    print(f"  enabled: {'yes' if user.enabled else 'no'}")
    if user.locked_until:
        print(f"  locked until: {user.locked_until:%Y-%m-%d %H:%M:%S} UTC")
    if user.must_change:
        print("  must change password: yes")
    for label, moment in (
        ("created", user.created_at),
        ("last sign-in", user.last_login_at),
        ("password changed", user.password_changed_at),
    ):
        if moment:
            print(f"  {label}: {moment:%Y-%m-%d %H:%M:%S} UTC")


def _user(args: Any) -> int:
    from blitnoi import _auth_local  # noqa: PLC0415

    users = _auth_local.users
    command = args.user_command
    if command == "list":
        for user in users.list():
            state = "" if user.enabled else "  (disabled)"
            print(f"{user.username}\t{user.provider}\t{', '.join(user.roles)}{state}")
        return 0
    if command == "add":
        password = None
        if not args.invite:
            key, shown = _auth_local.normalize_username(args.username)
            _auth_local.check_roles(args.role)
            if _auth_local.store().get(key) is not None:
                raise StreamlitAPIException(
                    f'The account "{shown}" already exists.',
                    error_id="auth-user-exists",
                )
            password = _new_password({"username": shown, "email": args.email})
            if password is None:
                return 1
        users.create(args.username, name=args.name, email=args.email, roles=args.role)
        if password is None:  # --invite
            print(users.invite(args.username, base_url=args.url))
        else:
            key, _ = _auth_local.normalize_username(args.username)
            _auth_local.set_password(key, password, must_change=args.must_change)
            print(f'Created the account "{args.username}".')
        return 0
    if command == "show":
        _print_user(users.get(args.username))
        for row in users.sign_ins(args.username):
            print(
                f"  signed in since {row.created_at:%Y-%m-%d %H:%M} UTC "
                f"from {row.address or 'an unknown address'}"
            )
        return 0
    if command == "roles":
        _print_user(users.set_roles(args.username, args.role))
        return 0
    if command == "passwd":
        key, shown = _auth_local.normalize_username(args.username)
        account = _auth_local._local_account(key, shown)
        password = _new_password(account)
        if password is None:
            return 1
        _auth_local.set_password(key, password, must_change=args.must_change)
        print(f'Changed the password of "{account["username"]}".')
        return 0
    if command in {"invite", "reset"}:
        make = users.invite if command == "invite" else users.reset_link
        print(make(args.username, base_url=args.url))
        return 0
    if command == "revoke":
        ended = users.revoke_sign_ins(args.username)
        print(f"Ended {ended} sign-in{'' if ended == 1 else 's'}.")
        return 0
    getattr(users, command)(args.username)
    return 0


def _ldap_check(args: Any) -> int:
    from blitnoi import _auth_directory  # noqa: PLC0415

    _auth_directory.validate()
    password = None
    if args.username and not args.no_bind:
        password = _ask_password(f"Password of {args.username}: ") or None
    succeeded, steps = _auth_directory.check(args.username, password)
    for ok, text in steps:
        print(f"{'ok  ' if ok else 'FAIL'}  {text}")
    return 0 if succeeded else 1


def _load_authenticator_file(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        from blitnoi import _json  # noqa: PLC0415

        return _json.loads(text)
    try:
        import yaml  # noqa: PLC0415
    except ImportError:
        raise StreamlitAPIException(
            "Reading a YAML file needs PyYAML, which Streamlit-Authenticator "
            "installs: pip install pyyaml.",
            error_id="auth-import-yaml",
        ) from None
    return yaml.safe_load(text)


def _import(args: Any) -> int:
    """`blitnoi auth import --from streamlit-authenticator`: the accounts of
    its file, and a report of what was skipped."""
    from blitnoi import _auth_local  # noqa: PLC0415

    config = _load_authenticator_file(Path(args.file))
    try:
        accounts = dict(config["credentials"]["usernames"])
    except (KeyError, TypeError, ValueError):
        print("Error: the file has no credentials.usernames table.", file=sys.stderr)
        return 1
    users = _auth_local.users
    created = 0
    for username, given in accounts.items():
        fields = given if isinstance(given, dict) else {}
        name = fields.get("name") or " ".join(
            str(part)
            for part in (fields.get("first_name"), fields.get("last_name"))
            if part
        )
        roles = fields.get("roles") or []
        try:
            roles = _auth_local.check_roles(roles)
        except StreamlitAPIException as error:
            print(f"{username}: roles skipped. {error}")
            roles = []
        try:
            users.create(
                str(username),
                name=name or None,
                email=fields.get("email") or None,
                roles=roles,
            )
        except StreamlitAPIException as error:
            print(f"{username}: skipped. {error}")
            continue
        created += 1
        stored = str(fields.get("password") or "")
        if stored.startswith(("$2a$", "$2b$", "$2y$")):
            key, _ = _auth_local.normalize_username(str(username))
            _auth_local.store().update(key, {"password_hash": stored})
        else:
            print(
                f"{username}: its password is not a bcrypt hash, and was left "
                f"out. Invite its owner: blitnoi auth user invite {username}"
            )
    print(f"Created {created} account{'' if created == 1 else 's'}.")
    return 0


def run(args: Any, flags: dict[str, Any]) -> int:
    """Runs `blitnoi auth`: 0 when done, 1 when the configuration, the store
    or the directory fails."""
    from blitnoi import _auth_local  # noqa: PLC0415

    script = str(Path(args.script).resolve()) if args.script else None
    _config.load(script, flags)
    try:
        _auth_local._script_path = script
        _auth_local.validate()
        if args.auth_command == "user":
            return _user(args)
        if args.auth_command == "ldap":
            return _ldap_check(args)
        return _import(args)
    except StreamlitAPIException as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError) as error:
        print(f"Error: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
