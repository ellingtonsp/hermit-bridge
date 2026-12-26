"""Saved logins for the bot browser, from whatever password manager Hermes itself uses (1Password, Bitwarden,
its own store). Hermes's vault code does the reading, so what a bot may see is set once, in Hermes and in the
manager, and nothing about it is configured here.

Two halves in one file. The bridge imports it and calls `logins`, `secret`, `code` and `summary`. Each of
those runs this same file as a short program under Hermes's Python with one bot's home, because Hermes keeps
each bot's secrets apart and a program that has read one bot's must not go on to serve another. A password
travels from that program to the bridge over a pipe, then into the page, and is never logged or kept.
See docs/BOT-BROWSER.md."""

import json
import os
import pathlib
import subprocess
import sys
import threading
import time

TIMEOUT = 45
KEEP = 60.0


class VaultError(Exception):
    pass


# ---- Run under Hermes's Python, for one bot ----

def backends(home: pathlib.Path) -> list:
    from agent import secret_scope
    secret_scope.set_secret_scope(secret_scope.build_profile_secret_scope(home), profile_home=str(home))
    from agent.vault_backends.base import enabled_backends
    return enabled_backends()


def source(backend) -> str:
    return str(getattr(backend, "display_name", "") or getattr(backend, "name", "") or "Saved logins")


def listed(found: list) -> dict:
    """Every login with a website on it: its handle, name, username and sites. Never a password."""
    logins, sources, locked = [], [], []
    for backend in found:
        try:
            if not backend.is_unlocked():
                locked.append(source(backend))
                continue
            items = backend.list_items()
        except Exception:  # One manager failing mustn't hide the others.
            locked.append(source(backend))
            continue
        if items or getattr(backend, "name", "") != "local":
            sources.append(source(backend))
        for item in items:
            if getattr(item, "kind", "login") != "login":
                continue
            origins = [o for o in (getattr(item, "allowed_origins", None) or (item.origin,)) if o]
            logins.append({"id": item.id, "label": item.label, "username": item.identifier or "",
                           "origins": origins, "source": source(backend)})
    return {"logins": logins, "sources": sources, "locked": locked}


def vault_names(found: list) -> list[str]:
    """Which 1Password vaults this bot can read, by name, for the owner's own check in Settings."""
    names: list[str] = []
    for backend in found:
        if getattr(backend, "name", "") != "onepassword":
            continue
        try:
            names += [str(v.get("name")) for v in json.loads(backend._run("vault", "list", "--format", "json") or "[]")
                      if isinstance(v, dict) and v.get("name")]
        except Exception:
            pass
    return names


def owner(found: list, handle: str):
    return next((b for b in found if b.owns(handle)), None)


def main() -> None:
    agent, action = sys.argv[1], sys.argv[2]
    sys.path.insert(0, agent)
    asked = json.loads(sys.stdin.read() or "{}")
    found = backends(pathlib.Path(os.environ["HERMES_HOME"]))
    if action == "list":
        answer = listed(found)
    elif action == "summary":
        answer = {**listed(found), "vaults": vault_names(found)}
        answer["logins"] = len(answer["logins"])
    else:
        handle = str(asked.get("id") or "")
        backend = owner(found, handle)
        meta = backend.get_meta(handle) if backend else None
        if meta is None:
            answer = {"error": "That login isn't there any more"}
        else:
            origins = [o for o in (getattr(meta, "allowed_origins", None) or (meta.origin,)) if o]
            if action == "code":
                answer = {"origins": origins, "code": backend.resolve_otp(handle) or ""}
            else:
                answer = {"origins": origins, "username": meta.identifier or "", "password": backend.resolve_password(handle)}
    sys.stdout.write(json.dumps(answer))


# ---- In the bridge ----

kept: dict[str, tuple[float, dict]] = {}
kept_lock = threading.Lock()


class Bot:
    """Whose vault to ask: a bot's home, and the Python and environment that can import Hermes."""

    def __init__(self, home: pathlib.Path, python: str, agent: pathlib.Path, env: dict | None = None):
        self.home, self.python, self.agent = home, python, agent
        self.env = {**(env or os.environ), "HERMES_HOME": str(home), "NO_COLOR": "1"}


def ask(bot: Bot, action: str, fields: dict | None = None) -> dict:
    """One question to one bot's vault. What comes back on a failure never quotes the program's output, which
    could hold a secret."""
    try:
        done = subprocess.run([bot.python, str(pathlib.Path(__file__).resolve()), str(bot.agent), action],
                              input=json.dumps(fields or {}), capture_output=True, text=True, timeout=TIMEOUT, env=bot.env)
    except subprocess.TimeoutExpired:
        raise VaultError("The password manager took too long to answer") from None
    except OSError:
        raise VaultError("Hermes's password manager couldn't be reached") from None
    try:
        answer = json.loads(done.stdout) if done.returncode == 0 else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise VaultError("Hermes's password manager couldn't be read")
    if answer.get("error"):
        raise VaultError(str(answer["error"]))
    return answer


def logins(bot: Bot) -> dict:
    """A bot's logins, names and sites only, kept a minute so a sheet opening twice doesn't ask twice."""
    key = str(bot.home)
    with kept_lock:
        at, answer = kept.get(key, (0.0, {}))
    if time.monotonic() - at < KEEP and answer:
        return answer
    answer = ask(bot, "list")
    with kept_lock:
        kept[key] = (time.monotonic(), answer)
    return answer


def matching(found: dict, origin: str) -> list[dict]:
    """The logins saved for exactly this site. No guessing from a parent or sister domain."""
    return [{"id": item["id"], "label": item["label"], "username": item["username"], "source": item["source"]}
            for item in found.get("logins", []) if origin in item.get("origins", [])]


def secret(bot: Bot, handle: str, origin: str) -> tuple[str, str]:
    """A login's username and password, only for a page on one of its own sites."""
    answer = ask(bot, "secret", {"id": handle})
    if origin not in answer.get("origins", []):
        raise VaultError("That login is saved for another site")
    return str(answer.get("username") or ""), str(answer.get("password") or "")


def code(bot: Bot, handle: str, origin: str) -> str:
    answer = ask(bot, "code", {"id": handle})
    if origin not in answer.get("origins", []):
        raise VaultError("That login is saved for another site")
    if not answer.get("code"):
        raise VaultError("That login has no one-time code saved")
    return str(answer["code"])


def summary(bot: Bot) -> dict:
    return ask(bot, "summary")


if __name__ == "__main__":
    main()
