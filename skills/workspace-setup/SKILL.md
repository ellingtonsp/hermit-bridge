---
name: workspace-setup
description: Set up or check the user's whole Hermit workspace with them - their bots, connectors, routines, areas, projects and features - from a report to a short plan they choose from. Read this when they ask to set up, improve or check their workspace, or what else Hermit can do for them.
---

# Setting up a workspace with the user

Hermit is at its best when each bot has a clear job, work is sorted the way the user thinks about it, and the things they'd
otherwise chase come to them. Your part is to see what's missing, suggest the few things that would help most, and do the
ones they choose.

## 1. Look

Call `hermit_workspace` with `look`. It lists what's there and a `to do`, most useful first. Each entry says who can do it:

- `bot`: you can, once the user has chosen it.
- `user`: only they can, such as signing in or switching a feature on. You give them the place in `how`.

Then look at a little real work: `hermit_project` with `list`, and what you already know of them. The report shows what's
blank, not what matters.

## 2. Ask, if you need to

Ask at most three questions, all in one message, and only what the report and your memory can't answer. Good ones:

- What takes up most of your week, at work and at home?
- What do you wish you were told without asking?
- Which app do you trust when two of them disagree?

If they have a working setup and asked for a check, skip this and go to the plan. If the workspace is nearly empty (one bot,
no areas or projects) and you know little about them, always ask first and wait: a plan made without knowing them is
only a list of switches.

## 3. Plan

Call `hermit_workspace` with `plan` and three to six items. Then stop and wait.

- Put broken things first, such as a routine that failed or a connector that was never signed in. Then what gives them something to see
  today. Leave tidying for last.
- Say what they'd get, in their words: "Set up a Travel area" and "Your three trips together, with dates and what's booked".
- At most two that only the user can do, titled for what you'd give them: "Show you how to turn on the morning brief".
  A plan of their own chores isn't one.
- Group small ones: "Say what done looks like for five projects", not five items.
- Keep each `to do` entry's `id`, so a no is remembered. Something the report didn't list needs no id.
- A new bot is worth suggesting only when a kind of work comes up again and again and no bot covers it.

An empty workspace needs less, not more: one area, one routine, one thing to watch for. They can come back for the rest.

## 4. Do what they chose

Their answer lists each item with yes or no. Do every yes, one at a time, and nothing else. Send the ids that came back
no with `skip`. If they answer "Not now", do nothing and skip nothing.

| To do | How |
| --- | --- |
| An area | `hermit_project` with `design`. Read the area-design skill first |
| Projects with no area, or nothing saying what done looks like | `hermit_project`. Read the project-design skill first |
| A bot with no job | Agree on one sentence with the user, then `hermes profile describe <bot> --text "..."` |
| Something to look out for | `hermit_watch` with `propose`, close to the user's own words |
| A card for something they check often | `hermit_card_kind`. Read the card-designs skill first |
| A routine that failed | If it's yours, read its last run and fix it. If not, say which bot to ask |
| Anything only they can do | One line each: what it gives them, and where to tap |

- Areas, new projects and things to look out for also wait for their yes in the app, where they see every line. Say so once.
- New routines run without them, so say what one would do and when before making it.
- Don't change another bot's personality, memory or settings beyond its description.

## 5. Finish

Say what's done, what waits for them and where, in a few lines. Don't list what you skipped, and don't book a check-up.
They'll ask again when they want one, and `look` will show only what's new or has slipped.

## What stays the user's

Never turn on, or look for a way around, anything that widens what bots can reach: Messages, Notes, the terminal, the
computer's screen, the bot browser, saved logins, or which calendars and mail are watched. Never ask for a password or a
key in the chat. If one of these would help, say what it's for and where it is, and leave it with them.
