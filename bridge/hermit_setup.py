#!/usr/bin/env python3
"""Connects Hermit to the Hermes on this computer, a Mac or a Linux machine. Run through `hermes hermit setup`,
or bridge/install.sh from a clone.

--check only reports. Otherwise each change is listed and confirmed first. Nothing leaves this Mac, and
the pairing code it prints is short-lived and holds no keys.
"""
import argparse
import base64
import json
import os
import pathlib
import plistlib
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

sys.path.insert(0, str(pathlib.Path(__file__).parent))

HOME = pathlib.Path.home() / ".hermes"
REPO = pathlib.Path(__file__).resolve().parent.parent
LABEL = "ai.hermes.app-bridge"
HTTPS_PORT = 8444
BRIDGE_PORT = 8650
API_PORT = "8642"
BREW_FOLDERS = ("/opt/homebrew/bin", "/usr/local/bin")
UNIT = "hermit-bridge.service"
IS_MAC = sys.platform == "darwin"
# What to call the machine Hermes runs on, in everything setup prints.
HERE = "Mac" if IS_MAC else "computer"


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def find_tool(name: str, *extra: str) -> str | None:
    if found := shutil.which(name):
        return found
    for folder in (*BREW_FOLDERS, str(pathlib.Path.home() / ".local/bin"), *extra):
        if os.access(path := os.path.join(folder, name), os.X_OK):
            return path
    return None


def tailscale_binary() -> str | None:
    return find_tool("tailscale") or find_tool("Tailscale", "/Applications/Tailscale.app/Contents/MacOS")


def profiles(home: pathlib.Path) -> dict[str, pathlib.Path]:
    found = {"default": home}
    folder = home / "profiles"
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            if (path / "config.yaml").exists() or (path / ".env").exists():
                found[path.name] = path
    return found


def api_key(home: pathlib.Path) -> str | None:
    env = home / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("API_SERVER_KEY="):
                return line.split("=", 1)[1].strip().strip("'\"") or None
    return None


def missing_keys(home: pathlib.Path) -> list[str]:
    return [name for name, path in profiles(home).items() if not api_key(path)]


def add_api_key(home: pathlib.Path, is_default: bool, key: str) -> None:
    """Adds what the API server needs and leaves every other line of the file alone."""
    env = home / ".env"
    lines = env.read_text().splitlines() if env.exists() else []
    lines = [line for line in lines if not line.startswith("API_SERVER_KEY=")]
    if is_default:
        have = {line.split("=", 1)[0] for line in lines if "=" in line}
        defaults = {"API_SERVER_ENABLED": "true", "API_SERVER_HOST": "127.0.0.1", "API_SERVER_PORT": API_PORT}
        lines += [f"{name}={value}" for name, value in defaults.items() if name not in have]
    lines.append(f"API_SERVER_KEY={key}")
    env.touch(mode=0o600)
    env.write_text("\n".join(lines) + "\n")
    env.chmod(0o600)


def tailnet_host(status: dict) -> str | None:
    if status.get("BackendState") != "Running":
        return None
    return ((status.get("Self") or {}).get("DNSName") or "").rstrip(".") or None


def launch_agent(python: str, bridge: str, log: str, command: list[str] | None = None) -> bytes:
    return plistlib.dumps({"Label": LABEL, "ProgramArguments": command or [python, bridge], "RunAtLoad": True,
                           "KeepAlive": True, "StandardOutPath": log, "StandardErrorPath": log})


def bridge_command(home: pathlib.Path, bridge: str, hermes: str | None) -> list[str]:
    """How the service starts the bridge. An older Hermes has a venv whose Python can run it directly. A
    newer one keeps its packages where only its own launcher finds them, so the bridge is started through
    Hermes (`hermes hermit bridge`), which also survives Hermes moving things in an update."""
    python = home / "hermes-agent/venv/bin/python3"
    if python.exists():
        return [str(python), bridge]
    if hermes and (REPO / "plugin.yaml").exists():
        return [hermes, "hermit", "bridge"]
    return [sys.executable, bridge]


def systemd_quote(word: str) -> str:
    """One word of a unit's command: quoted, with systemd's own specials (backslash, quote, percent) escaped."""
    for special, escaped in (("\\", "\\\\"), ('"', '\\"'), ("%", "%%")):
        word = word.replace(special, escaped)
    return f'"{word}"'


def systemd_unit(command: list[str], log: str) -> str:
    """A service of the user's own, so it needs no root and can't touch anything the user can't."""
    return "\n".join([
        "[Unit]", "Description=Hermit bridge: connects the Hermit app to Hermes", "After=network-online.target", "",
        "[Service]", "ExecStart=" + " ".join(systemd_quote(word) for word in command),
        "Restart=always", "RestartSec=2", f"StandardOutput=append:{log}", f"StandardError=append:{log}",
        # Hermes's own modules can restart whoever imports them to finish an install. Not in a service.
        "Environment=HERMES_DISABLE_LAZY_INSTALLS=1", "",
        "[Install]", "WantedBy=default.target", ""])


def user_systemd_works() -> bool:
    try:
        return subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def lingers() -> bool:
    """Whether this user's services keep running with nobody logged in, which a server needs."""
    import getpass
    try:
        name = getpass.getuser()
    except (KeyError, OSError):
        return False
    return pathlib.Path("/var/lib/systemd/linger", name).exists()


def pairing_code(home: pathlib.Path, url: str) -> str:
    bots = [{"profile": name, "key": key} for name, path in profiles(home).items() if (key := api_key(path))]
    return base64.b64encode(json.dumps({"url": url, "bots": bots}).encode()).decode()


def current_host() -> str | None:
    binary = tailscale_binary()
    if not binary:
        return None
    result = subprocess.run([binary, "status", "--json"], capture_output=True, text=True)
    try:
        return tailnet_host(json.loads(result.stdout))
    except ValueError:
        return None


def platform_problem(platform: str) -> str | None:
    """The bridge runs as a launch agent on a Mac and a systemd user service on Linux. Anything else has to
    stop before changes are made."""
    if platform == "darwin" or platform.startswith("linux"):
        return None
    return "  MISSING  System: Hermit's setup works with Hermes on a Mac or on Linux. Nothing was changed."


def checks(home: pathlib.Path, public_url: str | None = None) -> list[Check]:
    import hermes_app_bridge as bridge  # Here so a missing Python package is reported, not a crash.
    found = bridge.hermes_compatibility()
    version = found.get("version") or "unknown version"
    host = current_host()
    reach = (Check("Your address", True, public_url) if public_url
             else Check("Tailscale", bool(host), host or "Install Tailscale and sign in, or pass --url with your own HTTPS address."))
    found_checks = [
        Check("Hermes", found["compatible"], version if found["compatible"] else found["problem"]),
        reach,
        Check("Node", bool(find_tool("node", *nvm_folders())), "Draws bot faces", required=False),
        Check("rsvg-convert", bool(find_tool("rsvg-convert")),
              "Draws bot faces: " + ("brew install librsvg" if IS_MAC else "install librsvg2-bin"), required=False),
        Check("gog", bool(find_tool("gog")), "Sends email from cards", required=False),
    ]
    if not IS_MAC:
        works = user_systemd_works()
        found_checks.append(Check("systemd", works, "Runs the bridge as your own service" if works else
                                  "Your user has no systemd session. Log in over SSH, or run `loginctl enable-linger $USER` first."))
        found_checks.append(Check("Stays running", lingers(), "After you log out. If it says optional, an administrator runs: loginctl enable-linger <your user>", required=False))
    return found_checks


def nvm_folders() -> list[str]:
    return [str(path) for path in sorted(pathlib.Path.home().glob(".nvm/versions/node/*/bin"))]


def confirm(question: str, assume_yes: bool) -> bool:
    return assume_yes or input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def allow_device(bridge, what: str = "terminal", ask=input, say=print, tty: bool | None = None) -> int:
    """The first device allowed the terminal, or the computer, is chosen here, by someone at the keyboard. A
    device can't allow itself, since a pairing code is all it takes to become one."""
    if not (sys.stdin.isatty() if tty is None else tty):
        say(f"Run this yourself, in a terminal on this {HERE}: {bridge.ALLOWANCES[what]}")
        return 1
    devices = sorted(bridge.load_access()["devices"].items(), key=lambda item: -float(item[1].get("seen") or 0))
    if not devices:
        say("No device has a key of its own yet. Pair Hermit first, then run this again.")
        return 1
    if what == "computer":
        say(f"The device you choose can see and use this {HERE}'s screen, the bot browser and your saved logins, and")
        say("choose what Hermit watches.")
    if what == "mail":
        say("The device you choose can send the emails and invitations on your cards, from your Google accounts.")
    say("Devices paired with Hermit, most recently seen first:")
    for number, (_, entry) in enumerate(devices, 1):
        seen = time.strftime("%d %b %H:%M", time.localtime(float(entry.get("seen") or 0)))
        # The terminal reaches everything the computer's allowance covers, and that reaches sending, so the most is said alone.
        allowed = next((f", {word} allowed" for name, word in (("terminal", "terminal"), ("computer", "computer"), ("mail", "sending"))
                        if entry.get(name) is True), "")
        say(f"  {number}. {entry.get('name') or 'A device'} (seen {seen}{allowed})")
    try:
        answer = ask(f"Allow {'sending' if what == 'mail' else f'the {what}'} on which one? Its number, or Return to leave it: ").strip()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if not answer.isdigit() or not 1 <= int(answer) <= len(devices):
        say("Nothing changed.")
        return 1
    name = bridge.allow_device_here(devices[int(answer) - 1][0], what)
    say(f"{name} may {'send' if what == 'mail' else f'use the {what}'}, and may allow it on your other devices in Settings, under Devices.")
    if what != "mail":
        say("What it opens still has a switch of its own in Settings, under Integrations.")
    return 0


def run(*command: str) -> None:
    subprocess.run(command, check=True)


def plugin_version() -> str:
    for path in (REPO / "plugin.yaml", REPO / "plugin/hermes-cards/plugin.yaml"):
        if path.exists():
            for line in path.read_text().splitlines():
                if line.startswith("version:"):
                    return line.split(":", 1)[1].strip().strip("'\"")
    return "unknown"


def setup_fingerprint(home: pathlib.Path, version: str) -> dict:
    found = {"version": version, "profiles": sorted(profiles(home))}
    # Turning off an older copy only takes effect after a restart, so its presence is part of what changed.
    if (REPO / "plugin.yaml").exists() and any(has_legacy_plugin(home, path) for path in profiles(home).values()):
        found["legacy_off"] = True
    return found


def needs_restart(stamp: pathlib.Path, fingerprint: dict, keys_added: bool) -> bool:
    """Restarting takes every bot offline for minutes, so only do it when the gateway has something new to load."""
    if keys_added:
        return True
    try:
        return json.loads(stamp.read_text()) != fingerprint
    except (OSError, ValueError):
        return True


def link_plugin(link: pathlib.Path, target: pathlib.Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() and not link.exists():
        link.unlink()
    if not link.exists():
        link.symlink_to(target)


LEGACY_PLUGIN = "hermes-cards"


def has_legacy_plugin(home: pathlib.Path, profile_home: pathlib.Path) -> bool:
    return (home / "plugins" / LEGACY_PLUGIN).exists() or (profile_home / "plugins" / LEGACY_PLUGIN).exists()


def install_plugin(home: pathlib.Path, hermes: str) -> None:
    # Installed through `hermes plugins install`, this folder already is the plugin.
    packaged = (REPO / "plugin.yaml").exists()
    plugin = "hermit" if packaged else "hermes-cards"
    target = REPO if packaged else home / "plugins/hermes-cards"
    if not packaged:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(REPO / "plugin/hermes-cards", target, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "test_*"))
    for name, path in profiles(home).items():
        # `hermes plugins install` only adds it to the profile that ran it, which may not be this one.
        link_plugin(path / f"plugins/{plugin}", target)
        run(hermes, "-p", name, "plugins", "enable", plugin)
        if packaged and has_legacy_plugin(home, path):
            # An older hand-installed copy does the same job. With both on, every streamed word arrives twice.
            subprocess.run([hermes, "-p", name, "plugins", "disable", LEGACY_PLUGIN], capture_output=True)
        run(hermes, "-p", name, "tools", "enable", "--platform", "api_server", "hermes_cards")


def bootstrap_with_retries(start, tries: int = 15, pause: float = 1, sleep=time.sleep) -> None:
    """launchd refuses a new load, with error 5, until the old process has finished exiting."""
    for attempt in range(tries):
        try:
            return start()
        except subprocess.CalledProcessError:
            if attempt == tries - 1:
                raise
            sleep(pause)


def reload_service(domain: str, agent: pathlib.Path) -> None:
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    bootstrap_with_retries(lambda: subprocess.run(["launchctl", "bootstrap", domain, str(agent)], check=True, capture_output=True))


def bridge_answers(tries: int = 30, pause: float = 1, sleep=time.sleep, fetch=None) -> bool:
    """Waits for the bridge to really serve, so a code is never handed out for something that isn't there."""
    def default_fetch() -> int:
        with urllib.request.urlopen(f"http://127.0.0.1:{BRIDGE_PORT}/health", timeout=2) as reply:
            return reply.status
    fetch = fetch or default_fetch
    for attempt in range(tries):
        try:
            if fetch() == 200:
                return True
        except (OSError, urllib.error.URLError):
            pass
        if attempt < tries - 1:
            sleep(pause)
    return False


def install_bridge(python: str, tailscale: str | None, api_port: str, hermes: str | None = None) -> None:
    (HOME / "logs").mkdir(exist_ok=True)
    bridge, log = str(REPO / "bridge/hermes_app_bridge.py"), str(HOME / "logs/app-bridge.log")
    command = bridge_command(HOME, bridge, hermes)
    if IS_MAC:
        agent = pathlib.Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
        agent.parent.mkdir(parents=True, exist_ok=True)
        agent.write_bytes(launch_agent(python, bridge, log, command))
        reload_service(f"gui/{os.getuid()}", agent)
    else:
        unit = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config") / "systemd/user" / UNIT
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(systemd_unit(command, log))
        run("systemctl", "--user", "daemon-reload")
        run("systemctl", "--user", "enable", UNIT)
        # Restart, not start: a bridge already running has to pick up the new copy.
        run("systemctl", "--user", "restart", UNIT)
    if not tailscale:
        return
    run(tailscale, "serve", "--bg", f"--https={HTTPS_PORT}", f"http://127.0.0.1:{api_port}")
    run(tailscale, "serve", "--bg", f"--https={HTTPS_PORT}", "--set-path=/app", f"http://127.0.0.1:{BRIDGE_PORT}")


def proxy_trust(options, url: str, bridge) -> dict | None:
    """What the bridge will take as the proxy's word. One of a signed token or a plain header with a secret."""
    allow = [email.strip().lower() for email in options.proxy_allow if email.strip()]
    trust: dict = {"allow": allow, "url": url}
    if options.proxy_jwks:
        trust["jwt"] = {"jwks": options.proxy_jwks, "header": options.proxy_jwt_header,
                        "issuer": options.proxy_issuer or "", "audience": options.proxy_audience or ""}
    elif options.proxy_email_header:
        try:
            kept = bridge.read_json(bridge.PROXY_TRUST).get("header", {}).get("secret")
        except (OSError, ValueError, AttributeError):
            kept = None
        # Running setup again keeps the secret, so the proxy's configuration doesn't have to change.
        trust["header"] = {"name": options.proxy_email_header, "secret": kept or secrets.token_urlsafe(32)}
    else:
        print("\n  MISSING  Sign-in proxy: give --proxy-jwks (a signed token) or --proxy-email-header (a plain header).")
        return None
    return trust


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Connect Hermit to the Hermes on this {HERE}.")
    parser.add_argument("--check", action="store_true", help="report what's ready and change nothing")
    parser.add_argument("--yes", action="store_true", help="don't ask before each change")
    parser.add_argument("--url", help="your own https:// address, instead of Tailscale")
    parser.add_argument("--no-restart", action="store_true", help="leave restarting the Hermes gateway to you")
    parser.add_argument("--terminal", action="store_true",
                        help="choose the first device allowed the terminal, and change nothing else")
    parser.add_argument("--computer", action="store_true",
                        help="choose the first device allowed the screen, bot browser and saved logins, and change nothing else")
    parser.add_argument("--mail", action="store_true",
                        help="choose the first device allowed to send mail and invites, and change nothing else")
    proxy = parser.add_argument_group("pairing through a sign-in proxy, with no code")
    proxy.add_argument("--proxy-allow", action="append", metavar="EMAIL",
                       help="who may pair once your proxy signs them in; repeat it, or use *@your.domain")
    proxy.add_argument("--proxy-jwks", metavar="URL", help="where your proxy or provider publishes the keys its tokens are signed with")
    proxy.add_argument("--proxy-jwt-header", metavar="NAME", default="Authorization",
                       help="the header carrying that signed token, such as Cf-Access-Jwt-Assertion")
    proxy.add_argument("--proxy-issuer", metavar="URL", help="the token's issuer, checked when given")
    proxy.add_argument("--proxy-audience", metavar="ID", help="the token's audience, checked when given")
    proxy.add_argument("--proxy-email-header", metavar="NAME",
                       help="a plain header with the email, such as X-Forwarded-Email; setup makes a secret your proxy adds as well")
    proxy.add_argument("--proxy-off", action="store_true", help="stop pairing through the proxy; codes still work")
    options = parser.parse_args()
    if options.terminal or options.computer or options.mail:
        import hermes_app_bridge as bridge
        return allow_device(bridge, "terminal" if options.terminal else "computer" if options.computer else "mail")
    public_url = options.url.rstrip("/") if options.url else None
    if public_url and not public_url.startswith("https://"):
        print("Your address has to start with https://.")
        return 1

    if problem := platform_problem(sys.platform):
        print(problem)
        return 1

    results = checks(HOME, public_url)
    for check in results:
        mark = "ok" if check.ok else "MISSING" if check.required else "optional"
        print(f"  {mark:9}{check.name}: {check.detail}")
    missing = missing_keys(HOME)
    print(f"  {'ok' if not missing else 'to add':9}API keys: {len(profiles(HOME)) - len(missing)} of {len(profiles(HOME))} profiles")
    if any(c.required and not c.ok for c in results):
        print("\nFix the items marked MISSING, then run this again.")
        return 1
    if options.check:
        return 0

    host = current_host()
    hermes = find_tool("hermes", str(pathlib.Path.home() / ".local/bin"), str(HOME / "bin"))
    if not hermes:
        print("Couldn't find the hermes command.")
        return 1
    keys_added = False
    if missing and confirm(f"Add an API key to {len(missing)} profile(s)?", options.yes):
        all_profiles = profiles(HOME)
        for name in missing:
            add_api_key(all_profiles[name], name == "default", secrets.token_urlsafe(32))
        keys_added = True
    if confirm("Install the hermes-cards plugin in every profile?", options.yes):
        install_plugin(HOME, hermes)
    python = str(HOME / "hermes-agent/venv/bin/python3")
    if confirm(f"Install the Hermit bridge, reachable at {public_url or host}?", options.yes):
        try:
            install_bridge(python if os.path.exists(python) else sys.executable, None if public_url else tailscale_binary(),
                           API_PORT, hermes)
        except subprocess.CalledProcessError as error:
            print(f"\n  MISSING  Bridge: couldn't start it ({error.cmd[0]} exit {error.returncode}). Run setup again.")
            return 1
        if not bridge_answers():
            print("\n  MISSING  Bridge: it didn't start. See ~/.hermes/logs/app-bridge.log, then run setup again.")
            return 1
    if public_url:
        print(f"\nPoint {public_url} at this {HERE}: / to 127.0.0.1:{API_PORT}, /app to 127.0.0.1:{BRIDGE_PORT}, and")
        print("/p/<profile> to any standalone profile. Your API keys are the only protection on a public address.")
    import hermes_app_bridge as bridge
    url = public_url or f"https://{host}:{HTTPS_PORT}"
    if options.proxy_off:
        bridge.PROXY_TRUST.unlink(missing_ok=True)
        print("\nPairing through the sign-in proxy is off. Codes still work.")
    elif options.proxy_allow:
        trust = proxy_trust(options, url, bridge)
        if trust and confirm(f"Let {', '.join(trust['allow'])} pair once your proxy signs them in, with no code?", options.yes):
            bridge.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
            bridge.write_json(bridge.PROXY_TRUST, trust)
            bridge.PROXY_TRUST.chmod(0o600)
            if "header" in trust:
                # Kept out of this output, which a bot running setup would read back into a chat.
                print(f"\nHave your proxy add the header {bridge.PROXY_SECRET_HEADER} to every request it passes on, with the")
                print(f"secret saved in {bridge.PROXY_TRUST} as header.secret, and remove any copy a request arrives with.")
            print("\nIn Hermit, open Other ways to connect, then Behind a sign-in proxy?, and sign in. No code needed.")
    code = bridge.new_pair_code(url)
    print(f"\nIn Hermit, enter\n  Address: {url}\n  Code: {code}\nThe code works once and expires in 10 minutes.")
    stamp = HOME / "app-bridge/setup.json"
    fingerprint = setup_fingerprint(HOME, plugin_version())
    if not needs_restart(stamp, fingerprint, keys_added):
        print("Nothing new for Hermes to load, so your bots keep running.")
    elif not options.no_restart:
        stamp.write_text(json.dumps(fingerprint))
        # Last and detached: when a bot runs this, the restart ends its own turn.
        print("Restarting Hermes in a few seconds so everything loads. Your bots may be offline for a few minutes.", flush=True)
        subprocess.Popen(["/bin/sh", "-c", f"sleep 8; '{hermes}' -p default gateway restart"], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0


if __name__ == "__main__":
    sys.exit(main())
