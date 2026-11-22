"""No compose file publishes Postgres or Redis beyond loopback, or holds a literal password (Vera's review of 0dd8de6,
2026-11-21; pre-existing on main).

Until 2026-11-21 docker-compose.yml published Postgres (5432, user and password "kintsugi") and Redis (6379, no auth)
on every interface, and Docker's published ports go around ufw, so anyone who could reach the host read every org's
data whatever the app enforced. This parses every compose file in the tree and fails on:

- a published 5432 or 6379 not bound to 127.0.0.1 (short or long syntax, ranges, a bare container port), or a
  Postgres or Redis service on the host's network;
- a literal password: a password-like variable, a URL's password, or Redis's --requirepass that isn't a required
  ``${VAR:?...}`` (a ``${VAR:-default}`` counts as literal), or Postgres's trust auth;
- a Redis service with no --requirepass.

The test holds its own list of compose files, and fails if the tree has one it doesn't list, so a new file is read.
The checker's own cases come first, so a checker that can't fail can't pass the files.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILES = ["docker-compose.yml", "docker-compose.seed.yml", "deployments/multiverse-school/docker-compose.yml"]
GUARDED_PORTS = {5432: "Postgres", 6379: "Redis"}
LOOPBACK = "127.0.0.1"
# ${NAME:?msg} only: ${NAME?msg} lets a set-but-empty value through, and an empty --requirepass is no password (round 5's
# verifier, V3e).
REQUIRED_VAR = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:\?[^}]*\}")
URL_PASSWORD = re.compile(r"://[^/@\s:]*:([^@\s]*)@")
SECRET_NAME = re.compile(r"PASSWORD|PASSWD|SECRET|_PASS$|^PASS|^REDISCLI_AUTH$", re.I)
# Flags that take a password, in a command, an entrypoint or a healthcheck (round 5's verifier, V3f: a literal after
# redis-cli -a in a healthcheck passed): redis-cli's -a and --pass, redis-server's --requirepass and --masterauth.
PASSWORD_FLAGS = {"-a", "--pass", "--password", "--requirepass", "--masterauth"}
# A shell word: runs of ${...}, quoted text and anything else but space, so a ${VAR:?msg with spaces} stays one word.
WORD = re.compile(r"""(?:\$\{[^}]*\}|'[^']*'|"[^"]*"|[^\s'"$]+|\$)+""")
DB_IMAGE = re.compile(r"postgres|pgvector", re.I)
REDIS_IMAGE = re.compile(r"(^|/)redis(:|$)|valkey", re.I)


def _ports(spec) -> tuple[str, list[int]]:
    """(host ip, container ports) of one ports: entry. A bare container port, or no host ip, binds every interface."""
    if isinstance(spec, dict):
        return str(spec.get("host_ip") or ""), _range(str(spec["target"]))
    text = str(spec).split("/")[0]
    host_ip = ""
    if text.startswith("["):                                              # [::1]:5432:5432
        host_ip, _, text = text[1:].partition("]")
        text = text.lstrip(":")
    parts = text.split(":")
    if len(parts) == 3:
        host_ip = parts[0]
    return host_ip, _range(parts[-1])


def _range(text: str) -> list[int]:
    lo, _, hi = text.partition("-")
    return list(range(int(lo), int(hi or lo) + 1))


def _env(service: dict) -> dict[str, str]:
    env = service.get("environment") or {}
    if isinstance(env, list):
        env = dict(item.partition("=")[::2] for item in env)
    return {str(k): "" if v is None else str(v) for k, v in env.items()}


def _strings(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)
    elif isinstance(node, str):
        yield node


def _required(value: str) -> bool:
    return REQUIRED_VAR.fullmatch(value.strip()) is not None


def _words(text: str) -> list[str]:
    """A shell string's words, quotes taken off ('' is an empty word)."""
    return [re.sub(r"""'([^']*)'|"([^"]*)\"""", lambda m: m.group(1) or m.group(2) or "", w) for w in WORD.findall(text)]


def _arg_lists(node):
    """Every argument list in a service: each list of strings (an exec-form command, entrypoint or healthcheck test),
    and each string as shell words: a shell form on its own, or an element of such a list that holds a space (like
    CMD-SHELL's). A list's single-word elements are its arguments, read with the list, not one by one."""
    if isinstance(node, dict):
        for v in node.values():
            yield from _arg_lists(v)
    elif isinstance(node, list):
        if node and all(isinstance(v, (str, int, float)) for v in node):
            yield [str(v) for v in node]
        for v in node:
            if isinstance(v, str):
                if re.search(r"\s", v):
                    yield _words(v)
            else:
                yield from _arg_lists(v)
    elif isinstance(node, str):
        yield _words(node)


def _password_flags(service: dict) -> list[str]:
    """Each password flag whose value is not a required ${VAR:?...}: a literal, empty, or missing altogether."""
    found = []
    for args in _arg_lists(service):
        for i, arg in enumerate(args):
            flag, eq, inline = arg.partition("=")
            if flag in PASSWORD_FLAGS:
                value = inline if eq else (args[i + 1] if i + 1 < len(args) else None)
                if value is None or not _required(value):
                    found.append(f"{flag} with " + ("no password" if value is None else "a literal password"))
            elif eq and SECRET_NAME.search(flag) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", flag) \
                    and not _required(inline):
                found.append(f"{flag}= with a literal password")                 # REDISCLI_AUTH=x redis-cli ping
    return found


def problems(compose: dict) -> list[str]:
    """Everything wrong with one parsed compose file, as readable lines."""
    found = []
    for name, service in (compose.get("services") or {}).items():
        service = service or {}
        image = str(service.get("image") or "")
        for spec in service.get("ports") or []:
            host_ip, targets = _ports(spec)
            for port in targets:
                if port in GUARDED_PORTS and host_ip != LOOPBACK:
                    found.append(f"{name}: {GUARDED_PORTS[port]} port {port} published on {host_ip or 'every interface'}")
        if (DB_IMAGE.search(image) or REDIS_IMAGE.search(image)) and service.get("network_mode") == "host":
            found.append(f"{name}: {image} on the host's network")
        env = _env(service)
        for key, value in env.items():
            if SECRET_NAME.search(key) and not _required(value):
                found.append(f"{name}: {key} is not a required ${{VAR:?...}}")
        if DB_IMAGE.search(image):
            if "POSTGRES_PASSWORD" not in env:
                found.append(f"{name}: Postgres with no POSTGRES_PASSWORD")
            if env.get("POSTGRES_HOST_AUTH_METHOD", "").strip().lower() == "trust":
                found.append(f"{name}: Postgres trusts every connection")
        for text in _strings(service):
            for password in URL_PASSWORD.findall(text):
                if not _required(password):
                    found.append(f"{name}: a URL with a literal password")
        command = service.get("command") or []
        args = command.split() if isinstance(command, str) else [str(a) for a in command]
        if REDIS_IMAGE.search(image):
            if "--requirepass" not in args:
                found.append(f"{name}: Redis with no --requirepass")
        found += [f"{name}: {problem}" for problem in _password_flags(service)]
    return found


# --- the checker can fail ------------------------------------------------------------------------------------------

REQ = "${PW:?set it}"
SAFE_REDIS = {"image": "redis:7-alpine", "command": ["redis-server", "--requirepass", REQ]}
SAFE_DB = {"image": "pgvector/pgvector:pg16", "environment": {"POSTGRES_PASSWORD": REQ}}


@pytest.mark.parametrize("service,why", [
    ({**SAFE_DB, "ports": ["5432:5432"]}, "every interface"),
    ({**SAFE_DB, "ports": ["0.0.0.0:5432:5432"]}, "0.0.0.0"),
    ({**SAFE_DB, "ports": ["5432"]}, "a bare container port"),
    ({**SAFE_DB, "ports": ["15432:5432/tcp"]}, "another host port, every interface"),
    ({**SAFE_DB, "ports": [{"target": 5432, "published": 5432}]}, "long syntax, no host_ip"),
    ({**SAFE_DB, "ports": [{"target": 5432, "published": 5432, "host_ip": "0.0.0.0"}]}, "long syntax, 0.0.0.0"),
    ({**SAFE_REDIS, "ports": ["[::]:6379:6379"]}, "IPv6 any"),
    ({**SAFE_REDIS, "ports": ["6000-6500:6000-6500"]}, "a range holding 6379"),
    ({**SAFE_DB, "network_mode": "host"}, "the host's network"),
    ({"image": "pgvector/pgvector:pg16", "environment": {"POSTGRES_PASSWORD": "kintsugi"}}, "literal password"),
    ({"image": "pgvector/pgvector:pg16", "environment": ["POSTGRES_PASSWORD=kintsugi"]}, "literal, list form"),
    ({"image": "pgvector/pgvector:pg16", "environment": {"POSTGRES_PASSWORD": "${PW:-kintsugi}"}}, "a default"),
    ({"image": "pgvector/pgvector:pg16", "environment": {"POSTGRES_PASSWORD": "${PW}"}}, "optional: empty if unset"),
    ({"image": "pgvector/pgvector:pg16"}, "no password at all"),
    ({**SAFE_DB, "environment": {"POSTGRES_PASSWORD": REQ, "POSTGRES_HOST_AUTH_METHOD": "trust"}}, "trust auth"),
    ({"image": "app", "environment": {"DATABASE_URL": "postgresql://kintsugi:kintsugi@db:5432/k"}}, "URL literal"),
    ({"image": "app", "environment": {"REDIS_URL": "redis://:hunter2@redis:6379/0"}}, "URL literal, no user"),
    ({"image": "redis:7-alpine"}, "Redis with no password"),
    ({"image": "redis:7-alpine", "command": "redis-server --requirepass hunter2"}, "Redis literal password"),
    ({"image": "app", "environment": {"APP_SECRET": "abc"}}, "a literal secret"),
    # round 5's verifier, V3e and V3f, and their neighbours
    ({"image": "redis:7-alpine", "command": ["redis-server", "--requirepass", "${PW?x}"]}, "no colon: empty passes"),
    ({"image": "pgvector/pgvector:pg16", "environment": {"POSTGRES_PASSWORD": "${PW?x}"}}, "env, no colon"),
    ({"image": "app", "environment": {"DATABASE_URL": "postgresql://k:${PW?x}@db:5432/k"}}, "URL, no colon"),
    ({"image": "redis:7-alpine", "command": "redis-server --requirepass ''"}, "--requirepass '' (shell)"),
    ({"image": "redis:7-alpine", "command": ["redis-server", "--requirepass", ""]}, "--requirepass '' (exec)"),
    ({"image": "redis:7-alpine", "command": ["redis-server", "--requirepass"]}, "--requirepass with nothing after"),
    ({**SAFE_REDIS, "healthcheck": {"test": ["CMD", "redis-cli", "-a", "hunter2", "ping"]}}, "healthcheck -a"),
    ({**SAFE_REDIS, "healthcheck": {"test": ["CMD-SHELL", "redis-cli -a hunter2 ping"]}}, "CMD-SHELL -a"),
    ({**SAFE_REDIS, "healthcheck": {"test": "redis-cli --pass hunter2 ping"}}, "healthcheck --pass"),
    ({**SAFE_REDIS, "healthcheck": {"test": ["CMD-SHELL", "redis-cli --pass=hunter2 ping"]}}, "--pass="),
    ({**SAFE_REDIS, "healthcheck": {"test": ["CMD-SHELL", "REDISCLI_AUTH=hunter2 redis-cli ping"]}}, "REDISCLI_AUTH="),
    ({**SAFE_REDIS, "environment": {"REDISCLI_AUTH": "hunter2"}}, "REDISCLI_AUTH in the environment"),
    ({**SAFE_REDIS, "command": ["redis-server", "--requirepass", REQ, "--masterauth", "hunter2"]}, "--masterauth"),
    ({**SAFE_REDIS, "entrypoint": ["sh", "-c", "redis-server --requirepass hunter2"]}, "an entrypoint's shell"),
])
def test_the_checker_flags(service, why):
    assert problems({"services": {"s": service}}), why


@pytest.mark.parametrize("service", [
    {**SAFE_DB, "ports": ["127.0.0.1:5432:5432"]},
    {**SAFE_DB, "ports": [{"target": 5432, "published": 5432, "host_ip": "127.0.0.1"}]},
    {**SAFE_DB, "ports": ["127.0.0.1:15432:5432"]},
    {**SAFE_DB},
    {**SAFE_REDIS, "ports": ["127.0.0.1:6379:6379"]},
    {"image": "app", "ports": ["8000:8000"],
     "environment": {"DATABASE_URL": f"postgresql://kintsugi:{REQ}@db:5432/k", "REDIS_URL": "redis://redis:6379/0"}},
    {**SAFE_REDIS, "healthcheck": {"test": ["CMD", "redis-cli", "-a", REQ, "ping"]}},
    {**SAFE_REDIS, "healthcheck": {"test": ["CMD-SHELL", f'redis-cli -a "{REQ}" ping']}},
    {"image": "redis:7-alpine", "command": f"redis-server --requirepass {REQ}"},       # a ${...} with spaces in it
    {**SAFE_DB, "healthcheck": {"test": ["CMD-SHELL", "pg_isready -U kintsugi"]}},
])
def test_the_checker_passes(service):
    assert problems({"services": {"s": service}}) == []


# --- the tree's compose files --------------------------------------------------------------------------------------

def _tree_files():
    """Files the repo ships or is about to: tracked plus untracked-but-not-ignored, so a gitignored agent workspace
    (.claude/worktrees holds whole old checkouts) isn't read as part of the tree. Outside a git checkout (a git
    archive), walk the folder instead."""
    import subprocess
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                             capture_output=True, check=True).stdout
        return [ROOT / f for f in out.decode().split("\0") if f]
    except (OSError, subprocess.CalledProcessError):
        skip = {".git", ".venv", "venv", "node_modules", ".claude"}
        return [p for p in ROOT.rglob("*") if p.is_file() and not skip & set(p.relative_to(ROOT).parts)]


def test_the_list_holds_every_compose_file_in_the_tree():
    found = {p.relative_to(ROOT).as_posix() for p in _tree_files()
             if p.match("*compose*.yml") or p.match("*compose*.yaml")}
    assert found == set(COMPOSE_FILES)


@pytest.mark.parametrize("name", COMPOSE_FILES)
def test_no_compose_file_exposes_postgres_or_redis_or_holds_a_literal_password(name):
    compose = yaml.safe_load((ROOT / name).read_text())
    assert problems(compose) == [], name


def test_the_full_stack_still_runs_postgres_and_redis_with_passwords_from_the_environment():
    """The fix must not be dropping the services: the Grove file still has both, each reachable on loopback."""
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    assert DB_IMAGE.search(services["db"]["image"]) and REDIS_IMAGE.search(services["redis"]["image"])
    assert _ports(services["db"]["ports"][0]) == (LOOPBACK, [5432])
    assert _ports(services["redis"]["ports"][0]) == (LOOPBACK, [6379])
    engine = _env(services["engine"])
    assert "${POSTGRES_PASSWORD:?" in engine["DATABASE_URL"] and "${REDIS_PASSWORD:?" in engine["REDIS_URL"]
