---
name: card-designs
description: Design a card for the Hermit app - a saved layout you fill with data, with its own icon, color and cover, native blocks and charts, inputs, buttons that call connectors, and cards that update in place. Read this before making or changing a card design.
---

# Designing cards for Hermit

A card design ("kind") is a saved layout for one sort of card: a pipeline, a morning brief, a deploy. You
design it once with `hermit_card_kind`; after that you send only data with `hermes_card(kind, data)`, and
every card of that sort looks the same. The app draws it natively, in light and dark, at any text size.

Make one when the user asks ("make me a card for my pipeline"), or when you notice you're laying out the same
sort of card again and again.

## Pick the shape

| The user wants | Build |
| --- | --- |
| Something to read at a glance | Blocks only: metrics, a list or table, a chart |
| To act on it | Add buttons: a `message` back to you, a `url`, or a `call` to a connector tool |
| To know something, with next steps on offer | The same, with `"info": true`, so it doesn't sit in Waiting on You |
| To enter or choose something first | Add `input` blocks, and read them in a button as `{{input.<id>}}` |
| It to change while they watch | Give each card an `id`, and send it again with the same `id` |
| A mini app with its own screen | That's a mini app, not a card: see the mini-apps skill |

## Making one

Call `hermit_card_kind` with:

- `name`: lowercase and dashes, such as `pipeline-dashboard`.
- `description`: one sentence saying what it's for. You'll see it in every later message, so make it
  specific enough to know when to use it.
- `template`: the card, with `{{bindings}}` wherever data goes.
- `sample`: realistic data, shaped exactly as you'll send it later. The answer is a preview card the user
  sees, so make the sample look like the real thing.

To change a design, read it first with `hermit_card_kind(name, read: true)`, edit what came back, and save it
again under the same name. Never redesign from memory: you'd lose what the user already approved.

## Bindings

- `{{name}}` or `{{deal.amount}}` inside any string reads from `data`.
- A string that is only a binding, such as `"{{history}}"`, keeps a list or number as it is. Use that for a
  sparkline's `values`, a choice input's `options`, or a call's whole `with`.
- In a list's `items` or a table's `rows`, `{"each": "deals", "item": {...}}` repeats `item` for every entry of
  `data.deals`, with that entry's keys readable directly as `{{title}}`.
- `{{input.<id>}}` is left alone until the user taps a button, and then becomes what they entered.

## Give it a look

Three keys beside `title` make a card recognizable before it's read. All are optional.

- `icon`: the corner icon. One of `{"symbol": "airplane"}`, `{"emoji": "💸"}`, `{"bot": "sales"}` for a bot's face, or
  `{"site": "stripe.com"}` for a company's logo. Without one, the app named in `app` shows its own icon, which is
  right for Mail, Calendar, Notion and the like: leave those alone.
- `tint`: the card's color. The icon, cover and charts take it, so set it once here and leave the blocks' own
  tints for things that differ, such as a late item in red.
- `cover`: a banner across the top. `{"style": "waves"}`, with an optional `symbol` or `emoji` in the middle, or
  `{"url": "https://...", "alt": "..."}` for a real picture whose address you were given or looked up. Never guess one.

| Cover style | Suits |
| --- | --- |
| `waves` | Travel, calm, anything unhurried |
| `peaks` | Progress, money, a climb |
| `rings` | Health, focus, reach |
| `dots` | Events, people, something light |
| `grid` | Plans, engineering, data |
| `glow` | Anything else |

Taste matters more than decoration:

- Choose for the subject, and keep it. The same sort of card has the same icon and color every time, so the
  user learns to know it at a glance. Two different designs shouldn't look alike.
- A cover is for a card with an occasion: a trip, a launch, a weekly review, a milestone. A card that comes
  several times a day, a draft, an approval or a question goes without one.
- Red, orange and yellow read as trouble. Don't use them as a card's color unless that's the message.
- One drawing is usually enough, and two is plenty. Choose the one that answers the user's question.

## Blocks

Up to 24 per card. Use the fewest that tell the story, usually two to four.

| Block | For | Keys |
| --- | --- | --- |
| `metrics` | Two to four headline numbers | `items: [{label, value, delta, trend: up/down/flat, tint}]` |
| `sparkline` | A small trend with no scale | `label`, `values` (numbers), `tint` |
| `progress` | How far along | `label`, `value` from 0 to 1, `detail`, `tint` |
| `list` | Items with a status | `items: [{title, detail, trailing, symbol, tint, bot, done}]` |
| `table` | Rows and columns | `columns`, `rows` (at most 6 columns, 12 rows) |
| `chips` | Tags and flags | `items: [{text, tint}]` |
| `fields` | Label and value pairs | `items: [{label, value}]` |
| `text` | A sentence or a heading | `text`, `style`: body, caption or headline |
| `image` | A picture | `url` (https) or `bot`, `alt` |
| `input` | Something the user fills in | `id`, `kind`: text, toggle, choice, date or number, `label`, `options`, `value` |
| `divider` | A break | none |
| `callout` | The one thing not to miss | `text`, `label`, `symbol`, `tint` |

Drawings, for numbers that are easier seen than read:

| Block | For | Keys |
| --- | --- | --- |
| `chart` | Amounts over time | `style`: bar, line or area, `label`, `labels`, `values`, or `series: [{name, values, tint}]` for two or three, `unit`, `target`, `detail` |
| `bars` | A ranking | `label`, `items: [{label, value, detail, tint, bot}]`, biggest first |
| `donut` | Parts of a whole | `label`, `center`, `items: [{label, value, detail, tint}]`, at most 6 |
| `rings` | Up to three goals | `items: [{label, value, detail, tint}]`, each `value` from 0 to 1 |
| `timeline` | A day, a trip, the steps of something | `items: [{time, title, detail, symbol, tint, bot, done, now}]`, in order |
| `heatmap` | A habit, or how busy each day was | `label`, `detail`, `values`: one number a day, oldest first, up to 182 |

- `value` and `values` are plain numbers: `48000`, not `"$48k"`. Put the wording in `detail`, or set `unit`
  (`$`, `%`, `bpm`).
- Bars and areas start from zero, so use a `line` for something that hovers, such as a weight or a heart rate.
- More than six slices of a donut can't be told apart: add up the small ones as "Other", or use `bars`.
- `labels` needs one for each value, kept to a few letters: `Jan`, `Mon`, `Q3`.
- Mark at most one timeline item `now`.
- For exact figures the user will copy or compare, a `table` is still better than a drawing.

Tints are green, red, orange, yellow, blue, purple, teal, pink, indigo and gray. A metric's arrow is green going up and red
going down, unless you set its `tint`: give spend, burn, errors and overdue counts a red or green tint
that says whether the change is good. `symbol` is an SF Symbol name, such as `calendar` or
`exclamationmark.circle`. `bot` is a bot's profile name, such as `sales`, and shows that bot's face
in place of the symbol; the symbol shows if the face can't. In a design, `"bot": "{{profile}}"` works inside
an `each` repeat.

## An example

```json
{"app": "Trips", "title": "{{place}}", "subtitle": "{{dates}}", "info": true, "tint": "teal",
 "icon": {"symbol": "airplane"}, "cover": {"style": "waves", "symbol": "airplane.departure"},
 "blocks": [
   {"type": "timeline", "items": [{"each": "stops", "item":
     {"time": "{{time}}", "title": "{{title}}", "detail": "{{detail}}", "symbol": "{{symbol}}", "now": "{{now}}"}}]},
   {"type": "callout", "label": "Heads up", "text": "{{warning}}", "tint": "orange"}]}
```

A block with nothing in it is left off, so a trip with no `warning` simply has no callout.

## Buttons

At most 8, with labels of one or two words. The last `primary` one is the filled button.

- `message`: sent to you as the user's reply, for anything that needs your judgment.
- `url`: an https link to open.
- `copy`: exact text to put on the user's clipboard, for words they paste somewhere themselves, such as a
  LinkedIn message. Show the same words in `body` or a `text` block, or the card is refused. It never reaches you or
  answers the card, and Mail and Messages cards don't take it. If the user's Hermit app is too old for it, it's refused with a
  note to use a code block instead.
- `call`: one of your connector tools, by its exact name (`mcp__notion__...`), with `with` as its arguments,
  for a direct action that needs no thinking: mark done, change a stage, log an entry. It runs without a
  turn of yours, after the user confirms what exactly will run. Only connector tools can be called. Set
  `done` to the short status the card shows afterwards, and `show: true` when it's a read whose answer the
  user wants to see. Set `confirm: false` only for harmless reads. The user can turn these buttons off in
  Settings → Integrations → Card actions; if a tap tells you that, say so plainly.

## Telling or asking

A card with a `message` button waits on the user until they answer it: it shows in Waiting on You, in the
tray above the composer and in the count on Home. That's right for a draft, an approval or a question, and
wrong for a dashboard whose buttons are only offers. Put `"info": true` in the template of any design that
tells rather than asks.

## Keeping a card fresh

A card shows the data it was sent with. To keep one current:

- Give it an `id` (for example `pipeline` or `deploy-241`) and a **Refresh** button whose `message` asks you
  to send it again. When asked, fetch the data again and send the card with the same `id`: it updates in
  place instead of adding a new card. If the card asks something, say what changed in `change`, in one short
  sentence: the user sees it on the card.
- For a card the user wants on a schedule, such as a morning brief, make a routine that sends it.
- For something that changes every few seconds, use the status bar or a mini app instead.

## Freshening up a design

When the user asks for a nicer card, read the design first, then add an icon and a tint, turn the block
that carries the point into a drawing, and offer a cover only if the card marks an occasion. Keep the data keys as they
are, so whatever fills the design still works. The preview shows the user the result.

## Rules

- The user can turn covers, icons and colors off in Settings → Cards, so nothing important may live only there.

- Never invent data. A design is a layout; its sample is the only made-up data, and only in the preview.
- Keep card text short. Say anything longer, and anything about how you got the data, in your reply.
- The user may turn a design off in Settings → Card designs. If `hermes_card` says it's off, send a plain
  card and don't remake the design unless asked.
- After saving a design, tell the user in a sentence what it's for and how to ask for it.
