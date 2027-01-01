#!/usr/bin/env python3
"""How this Hermes is set up for Hermit, and what would make it more useful. `hermes hermit checkup` prints it, and
bots read it through the plugin's hermit_workspace tool. It only reads files, needs no bridge and changes nothing.

It holds no keys, no messages and nothing from inside a routine or a file: names, counts and what's blank."""
import argparse
import contextlib
import json
import pathlib
import re
import sqlite3
import sys
import time

HOME = pathlib.Path.home() / ".hermes"
PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
HIDDEN = {"tidings"}  # Tidings has a bot of its own behind the feed. It isn't one to set up.
NAMES = 6  # how many names one gap gives before it only counts
BRIEF = "Morning brief"
STARTER = ("You are Hermes Agent, built by Nous Research.", "You are Hermes Agent, an intelligent AI assistant created by")


def read_json(path: pathlib.Path):
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def read_yaml(path: pathlib.Path) -> dict:
    try:
        try:
            import yaml
            load = yaml.safe_load
        except ImportError:  # a newer Hermes ships ruamel.yaml and no PyYAML
            from ruamel.yaml import YAML
            load = YAML(typ="safe").load
        found = load(path.read_text())
    except Exception:  # missing, unreadable or half written: the same as saying nothing
        return {}
    return found if isinstance(found, dict) else {}


def rows(value) -> dict:
    return {k: v for k, v in value.items() if isinstance(v, dict)} if isinstance(value, dict) else {}


def words(value, limit: int = 120) -> str:
    return " ".join(str(value or "").split())[:limit]


def and_more(names: list) -> str:
    names = [str(name) for name in names]
    if len(names) > NAMES:
        return ", ".join(names[:NAMES]) + f" and {len(names) - NAMES} more"
    return ", ".join(names)


def bot_homes(home: pathlib.Path) -> dict:
    folder = home / "profiles"
    found = {"default": home}
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if PROFILE.fullmatch(path.name) and (path / ".env").exists() and path.name not in HIDDEN:
            found[path.name] = path
    return found


def has_job(home: pathlib.Path, about: str) -> bool:
    """Whether anyone has said what this bot is for: a description, or a personality that isn't the starter one."""
    if about:
        return True
    try:
        soul = (home / "SOUL.md").read_text(errors="replace")
    except OSError:
        return False
    soul = words(re.sub(r"<!--.*?-->", "", soul, flags=re.S), 4000)
    return bool(soul) and soul != "# Hermes Agent Persona" and not soul.startswith(STARTER)


def connectors(home: pathlib.Path) -> list:
    """Each connector that's on, and whether it still needs its first sign-in. An expired one can't be told from here."""
    found = []
    for name, server in rows(read_yaml(home / "config.yaml").get("mcp_servers")).items():
        if server.get("enabled") is False:
            continue
        kept = home / "mcp-tokens" / (re.sub(r"[^\w\-]", "_", str(name)).strip("_")[:128] + ".json")
        found.append({"name": str(name), "needs sign-in": server.get("auth") == "oauth" and not kept.exists()})
    return found


def routines(home: pathlib.Path) -> list:
    try:
        saved = json.loads((home / "cron" / "jobs.json").read_text())
    except (OSError, ValueError):
        return []
    jobs = saved.get("jobs") if isinstance(saved, dict) else saved
    return [{"name": words(job.get("name"), 80) or "Unnamed", "when": words(job.get("schedule_display"), 60),
             "on": job.get("enabled") is not False, "failing": job.get("enabled") is not False and job.get("last_status") == "error"}
            for job in jobs if isinstance(job, dict) and job.get("state") != "completed"] if isinstance(jobs, list) else []


def last_used(home: pathlib.Path):
    """Days since someone last talked with this bot. Its own scheduled runs don't count."""
    try:
        with contextlib.closing(sqlite3.connect(f"{(home / 'state.db').as_uri()}?mode=ro", uri=True, timeout=2)) as database:
            stamp = database.execute("select max(started_at) from sessions where source is not 'cron'").fetchone()[0]
    except sqlite3.Error:
        return None
    return max(0, int((time.time() - stamp) // 86400)) if isinstance(stamp, (int, float)) else None


def is_private(project: dict) -> bool:
    return project["private"] if isinstance(project.get("private"), bool) else project.get("seems_private") is True


def report(home: pathlib.Path = HOME) -> dict:
    state = home / "app-bridge"
    switches = read_json(state / "integrations.json")
    bots = []
    for name, folder in bot_homes(home).items():
        meta = read_yaml(folder / "profile.yaml")
        look = rows(meta.get("ui_meta")).get("hermes-bots") or {}
        about = words(meta.get("description"), 160)
        bots.append({"bot": name, "name": words(look.get("title"), 60) or name, "for": about,
                     "has a job": has_job(folder, about), "connectors": connectors(folder), "routines": routines(folder),
                     "days since you talked": last_used(folder)})
    saved = read_json(state / "projects.json")
    areas = {slug: area for slug, area in rows(saved.get("areas")).items() if area.get("name")}
    projects = [p for p in rows(saved.get("projects")).values()
                if p.get("name") and not p.get("merged") and p.get("state") != "archived"]
    guide = read_json(state / "watch-guide.json")
    tidings = read_json(state / "tidings.json")
    watching = read_json(state / "watching.json")
    designs = sum(len(list(folder.glob("*.json"))) for folder in
                  [home / "hermit" / "shared-cards", *(f / "hermit" / "cards" for f in bot_homes(home).values())] if folder.is_dir())
    return {
        "bots": bots,
        "areas": [{"name": words(a["name"], 60), "projects": sum(1 for p in projects if p.get("area") == slug),
                   "bots": [b for b in a.get("bots") or [] if isinstance(b, str)],
                   "blank": [label for key, label in (("project_is", "what a project is"), ("stages", "stages"),
                                                      ("finished", "which stages mean it's over"), ("apps", "where its work lives"))
                             if not a.get(key)]} for slug, a in areas.items()],
        "projects": {"on": switches.get("subjects") is True, "count": len(projects),
                     **{label: {"count": len(found), "names": [words(p["name"], 60) for p in found if not is_private(p)][:NAMES]}
                        for label, found in (
                            ("with no area", [p for p in projects if p.get("area") not in areas] if areas else []),
                            ("with nothing saying what done looks like", [p for p in projects if not p.get("outcome")]))},
                     "suggestions waiting": len([s for s in saved.get("suggestions") or [] if isinstance(s, dict) and s.get("id")])},
        "features": {
            "morning brief": any(r["name"] == BRIEF and r["on"] for b in bots for r in b["routines"]),
            "watch guide": bool(words(guide.get("owner")) or [e for e in guide.get("entries") or [] if isinstance(e, dict)
                                                               and e.get("status") == "active"]),
            "tidings": tidings.get("on") is not False,
            "tidings reads": len([b for b in tidings.get("allowed") or [] if isinstance(b, str)]),
            "watched sources": sum(1 for kind in ("sources", "connectors") if isinstance(watching.get(kind), dict)
                                   for on in watching[kind].values() if on is True),
            "card designs": designs,
            "card buttons that act": switches.get("cardActions") is True}}


def gaps(found: dict) -> list:
    """What's worth doing, most useful first. `who` is who can do it: a bot, or only the user. The ids stay the same
    between runs, so one turned down is remembered."""
    out = []

    def gap(ident: str, what: str, who: str, how: str) -> None:
        out.append({"id": ident, "what": what, "who": who, "how": how})

    for bot in found["bots"]:
        for connector in bot["connectors"]:
            if connector["needs sign-in"]:
                gap(f"sign-in:{bot['bot']}/{connector['name']}", f"{bot['name']}'s {connector['name']} connector was never signed in",
                    "user", "Your Bots (…) → Connectors")
    for bot in found["bots"]:
        for routine in bot["routines"]:
            if routine["failing"]:
                gap(f"routine:{bot['bot']}/{routine['name']}", f"{bot['name']}'s routine \"{routine['name']}\" failed last time",
                    "bot", f"Only {bot['name']} can look into it. Read its last run, then say what's wrong and offer a fix.")
    projects, features = found["projects"], found["features"]
    if not projects["on"]:
        gap("projects-off", "Projects is off, so ongoing work has no page of its own", "user", "Settings → Features → Projects")
    else:
        if projects["suggestions waiting"]:
            gap("suggestions", f"Suggested areas and projects waiting for a yes or no: {projects['suggestions waiting']}", "user", "Projects")
        if not found["areas"]:
            gap("no-areas", "There are no areas, so projects aren't grouped and don't share stages", "bot",
                "hermit_project design, with the area-design skill")
        for area in found["areas"]:
            if area["blank"]:
                gap(f"area:{area['name'].lower()}", f"The {area['name']} area doesn't say {and_more(area['blank'])}", "bot",
                    "hermit_project design, with the area-design skill")
            if not area["bots"]:
                gap(f"area-bots:{area['name'].lower()}", f"No bot works in the {area['name']} area", "user",
                    f"Projects → {area['name']} → Edit area")
    for bot in found["bots"]:
        if bot["bot"] != "default" and not bot["has a job"]:
            gap(f"job:{bot['bot']}", f"Nothing says what {bot['name']} is for", "bot",
                f"hermes profile describe {bot['bot']} --text \"...\", in the user's words")
    if projects["on"]:
        for label, ident in (("with no area", "projects-area"), ("with nothing saying what done looks like", "projects-outcome")):
            if (some := projects[label])["count"]:
                named = f": {and_more(some['names'])}" if some["names"] else ""
                gap(ident, f"{some['count']} project{'s' if some['count'] > 1 else ''} {label}{named}", "bot", "hermit_project, with the project-design skill")
    if not features["morning brief"]:
        gap("morning-brief", "There's no morning brief", "user", "Settings → Get more from Hermit → Morning brief")
    if not features["watch guide"]:
        gap("watch-guide", "Nothing says what to look out for", "bot", "hermit_watch propose, in the user's words")
    if features["tidings"] and not features["tidings reads"]:
        gap("tidings-bots", "Tidings has no bots chosen, so it has nothing to notice", "user", "Tidings → its settings")
    if not features["watched sources"]:
        gap("watching", "No calendar, mail or app is watched", "user", "Settings → Get more from Hermit → What's watched")
    if not features["card designs"]:
        gap("card-designs", "No cards have been designed for what comes up often", "bot", "hermit_card_kind, with the card-designs skill")
    if not features["card buttons that act"]:
        gap("card-actions", "Card buttons can't act in connected apps", "user", "Settings → Cards → Card actions")
    return out


def notes_file(home: pathlib.Path = HOME) -> pathlib.Path:
    return home / "hermit" / "checkup.json"


def checkup(home: pathlib.Path = HOME, everything: bool = False) -> dict:
    """The report, without what the user turned down unless asked for everything."""
    found = report(home)
    skipped = read_json(notes_file(home)).get("skipped") or {}
    every = gaps(found)
    left = [g for g in every if everything or g["id"] not in skipped]
    return {**found, "to do": left, "turned down before": len(every) - len(left)}


def skip(idents: list, home: pathlib.Path = HOME) -> int:
    """Remembers what the user said no to, so it isn't raised again. Only real gaps are kept."""
    path = notes_file(home)
    notes = read_json(path)
    known = {g["id"] for g in gaps(report(home))}
    # One that's been dealt with is dropped, so if it slips again later it's news.
    kept = {k: v for k, v in (notes.get("skipped") or {}).items() if k in known}
    fresh = [i for i in idents if i in known]
    kept.update({i: time.strftime("%Y-%m-%d") for i in fresh})
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({**notes, "skipped": kept}))
    temporary.replace(path)
    return len(fresh)


def main() -> int:
    parser = argparse.ArgumentParser(prog="hermes hermit checkup", description="What would make Hermit more useful here. Changes nothing.")
    parser.add_argument("--json", action="store_true", help="the whole report")
    parser.add_argument("--all", action="store_true", help="include what you turned down before")
    options = parser.parse_args()
    found = checkup(HOME, options.all)
    if options.json:
        print(json.dumps(found, indent=2, ensure_ascii=False))
        return 0
    print(f"{len(found['bots'])} bots, {len(found['areas'])} areas, {found['projects']['count']} projects")
    if not found["to do"]:
        print("Nothing to suggest.")
    for who, title in (("user", "\nFor you"), ("bot", "\nA bot can do these with you. Ask one to set up your Hermit workspace.")):
        if (some := [g for g in found["to do"] if g["who"] == who]):
            print(title)
            for g in some:
                print(f"  - {g['what']}" + (f"\n    {g['how']}" if who == "user" else ""))
    if found["turned down before"]:
        print(f"\n{found['turned down before']} you turned down before. Add --all to see them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
