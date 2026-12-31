"""Profile-local durable cards. Transcript rows are aliases, never lifecycle owners.

Only stdlib: the bridge and plugin use the same SQLite transactions across processes.
This store never executes a card action.
"""
from contextlib import contextmanager
import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import uuid

TERMINAL = {'answered', 'dismissed', 'superseded', 'expired'}
DONE = {'dismissed': 'Not needed', 'answered': 'Answered', 'superseded': 'Replaced', 'expired': 'Expired',
        'working': 'Working', 'uncertain': 'Check result'}
SETTLED = (*sorted(TERMINAL), 'working')  # nothing left for a dismissal to change
MORNING = 7  # the hour a card that waited for its day starts asking
TRANSCRIPT_DAYS = 6  # a card known only from the chat is let go after a week


# Raise the version with any change to the tables.
SCHEMA_VERSION = 2
SCHEMA = '''
CREATE TABLE IF NOT EXISTS identity (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
    session TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
    state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', replacement TEXT,
    created REAL NOT NULL, updated REAL NOT NULL, managed INTEGER NOT NULL,
    PRIMARY KEY(session,id));
CREATE TABLE IF NOT EXISTS revisions (
    session TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
    payload TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL,
    created REAL NOT NULL, PRIMARY KEY(session,id,revision),
    UNIQUE(session,id,fingerprint));
CREATE TABLE IF NOT EXISTS aliases (
    session TEXT NOT NULL, row_id TEXT NOT NULL, id TEXT NOT NULL,
    revision INTEGER NOT NULL, PRIMARY KEY(session,row_id));
CREATE INDEX IF NOT EXISTS aliases_by_card ON aliases(session,id,revision);
CREATE TABLE IF NOT EXISTS cursors (session TEXT PRIMARY KEY, row_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS claims (session TEXT NOT NULL, id TEXT NOT NULL,
    revision INTEGER NOT NULL, label TEXT NOT NULL, PRIMARY KEY(session,id,revision));
CREATE TABLE IF NOT EXISTS moves (session TEXT NOT NULL, id TEXT NOT NULL, day TEXT NOT NULL,
    was TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(session,id));
CREATE TABLE IF NOT EXISTS notes (session TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
    kind TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(session,id,revision,kind));
CREATE TABLE IF NOT EXISTS told (session TEXT NOT NULL, id TEXT NOT NULL, day TEXT NOT NULL,
    PRIMARY KEY(session,id));
'''


WHY = 200  # characters of a reason worth keeping


def said(text):
    """A reason as one short line, or '' for anything else."""
    return ' '.join(text.split())[:WHY] if isinstance(text, str) else ''


def day_of(value):
    """A day as YYYY-MM-DD, or None for anything else."""
    try:
        text = str(value or '')
        return text if datetime.date.fromisoformat(text).isoformat() == text else None
    except ValueError:
        return None


def is_held(due, since, now=None):
    """Whether a card still waits for its day. One sent on that day or after it asks at once."""
    if not due or due <= datetime.date.fromtimestamp(since).isoformat():
        return False
    opens = datetime.datetime.combine(datetime.date.fromisoformat(due), datetime.time(MORNING))
    return (time.time() if now is None else now) < opens.timestamp()


def canonical(card):
    return json.dumps({k: v for k, v in card.items() if k != 'decision'}, sort_keys=True, separators=(',', ':'))


def asking(card):
    return bool(card.get('browser') or card.get('message') or
                (not card.get('info') and any(a.get('message') for a in card.get('actions', []))))


class DecisionStore:
    def __init__(self, home):
        self.path = Path(home) / 'hermit' / 'decisions.sqlite3'

        self._kept, self._keeping = None, False

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            self.path.chmod(0o600)
            db.row_factory = sqlite3.Row
            # The file says which tables it has, so they're only made once, not on every look.
            if db.execute('PRAGMA user_version').fetchone()[0] < SCHEMA_VERSION:
                db.executescript(SCHEMA)
                db.execute('BEGIN IMMEDIATE')
                db.execute("INSERT OR IGNORE INTO identity VALUES ('namespace', ?)", (uuid.uuid4().hex,))
                db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
                db.commit()
            self.namespace = db.execute("SELECT value FROM identity WHERE key='namespace'").fetchone()[0]
        except BaseException:
            db.close()
            raise
        return db

    @contextmanager
    def keep(self):
        """One connection for everything done inside, each step still a transaction of its own. Opened when first
        needed. For one thread, on a store nobody else holds."""
        self._keeping = True
        try:
            yield self
        finally:
            self._keeping = False
            kept, self._kept = self._kept, None
            if kept:
                kept.close()

    @contextmanager
    def db(self, write=True):
        """One transaction. A look (`write=False`) sees one moment and doesn't make a bot that's writing wait its turn."""
        db = self._kept or self._open()
        if self._keeping:
            self._kept = db
        try:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            if db is not self._kept:
                db.close()

    def token(self, ident, revision, session):
        namespace = hashlib.sha256((self.namespace + "\0" + session).encode()).hexdigest()[:20]
        return f'decision:{namespace}:{ident}:{revision}'

    def _resolve(self, db, session, ref):
        if str(ref).startswith('decision:'):
            parts = str(ref).split(':')
            if len(parts) != 4 or not parts[3].isdigit():
                raise ValueError('Unknown decision')
            ident, revision = parts[2], int(parts[3])
            if str(ref) != self.token(ident, revision, session):
                raise ValueError('Unknown decision in this profile or session')
        else:
            alias = db.execute('SELECT id,revision FROM aliases WHERE session=? AND row_id=?', (session, str(ref))).fetchone()
            if alias:
                ident, revision = alias
            else:
                row = db.execute('SELECT id,revision FROM decisions WHERE session=? AND id=?', (session, str(ref))).fetchone()
                if not row:
                    raise ValueError('Unknown decision in this session')
                ident, revision = row
        row = db.execute('SELECT * FROM decisions WHERE session=? AND id=?', (session, ident)).fetchone()
        if not row:
            raise ValueError('Unknown decision in this session')
        if row['revision'] != revision:
            raise ValueError('This decision changed. Review its latest version.')
        return row

    def _card(self, db, row):
        version = db.execute('SELECT payload FROM revisions WHERE session=? AND id=? AND revision=?',
                             (row['session'], row['id'], row['revision'])).fetchone()
        card = json.loads(version[0])
        if row['managed']:
            card['decision'] = {'token': self.token(row['id'], row['revision'], row['session']), 'revision': row['revision'],
                                'state': row['state']}
        return card

    def _due(self, db, row, card):
        """(day, since when): the owner's own move, until the bot gives the card a different day; else the card's."""
        said = day_of(card.get('due'))
        moved = db.execute('SELECT * FROM moves WHERE session=? AND id=?', (row['session'], row['id'])).fetchone()
        if moved and moved['was'] == (said or ''):
            return moved['day'] or None, moved['at']
        return said, row['updated']

    def _record(self, db, row, now=None):
        card = self._card(db, row)
        due, since = self._due(db, row, card)
        return {**dict(row), 'card': card, 'token': self.token(row['id'], row['revision'], row['session']),
                'due': due, 'held': row['state'] == 'open' and is_held(due, since, now)}

    def move(self, session, ref, day, now=None):
        """The owner's choice of when a card asks: a day, or None for now."""
        now = time.time() if now is None else now
        if day is not None and day_of(day) is None:
            raise ValueError('Which day?')
        with self.db() as db:
            row = self._resolve(db, session, ref)
            if row['state'] != 'open':
                raise ValueError('This card is no longer waiting')
            if day and not row['managed']:
                last = datetime.date.fromtimestamp(row['updated'] + TRANSCRIPT_DAYS * 86400).isoformat()
                if day > last:
                    raise ValueError('This older card can only wait until ' + last)
            said = day_of(self._card(db, row).get('due')) or ''
            db.execute('INSERT OR REPLACE INTO moves VALUES (?,?,?,?,?)', (session, row['id'], day or '', said, now))
            db.execute('DELETE FROM told WHERE session=? AND id=?', (session, row['id']))

    def came_due(self, now=None):
        """The cards whose day has come since they were put off, each once."""
        now = time.time() if now is None else now
        with self.db() as db:
            found = []
            for row in db.execute("SELECT * FROM decisions WHERE state='open' ORDER BY updated,id").fetchall():
                due, since = self._due(db, row, self._card(db, row))
                # Never held: it asked from the start.
                if not is_held(due, since, since) or is_held(due, since, now):
                    continue
                told = db.execute('SELECT day FROM told WHERE session=? AND id=?', (row['session'], row['id'])).fetchone()
                if told and told[0] == due:
                    continue
                db.execute('INSERT OR REPLACE INTO told VALUES (?,?,?)', (row['session'], row['id'], due))
                found.append(self._record(db, row, now))
            return found

    def _put(self, db, session, card, stamp, managed, row_id=None, why=''):
        if not session or not isinstance(card, dict) or not card.get('app') or not card.get('title'):
            raise ValueError('A session and complete card are required')
        payload = canonical(card)
        fingerprint = hashlib.sha256(payload.encode()).hexdigest()
        ident = str(card.get('id') or ('auto-' + fingerprint[:32]))
        if ':' in ident or len(ident) > 200:
            raise ValueError('Invalid decision id')
        previous = db.execute('SELECT * FROM decisions WHERE session=? AND id=?', (session, ident)).fetchone()
        known = db.execute('SELECT revision FROM revisions WHERE session=? AND id=? AND fingerprint=?',
                           (session, ident, fingerprint)).fetchone()
        if managed and previous and previous['state'] in TERMINAL | {'working', 'uncertain'}:
            raise ValueError('This decision is closed. Use a new id for a new decision.')
        metadata = card.get('decision')
        if metadata and previous:
            if not known or metadata.get('token') != self.token(ident, known[0], session):
                raise ValueError('Conflicting durable revision in transcript')
        if known:
            revision = known[0]
            # A replay of an older revision is an alias, never a rollback.
        else:
            revision = previous['revision'] + 1 if previous else 1
            state = 'open' if asking(card) else 'information'
            if previous:
                db.execute("UPDATE revisions SET state='superseded' WHERE session=? AND id=? AND revision=? AND state IN ('open','information')",
                           (session, ident, previous['revision']))
            db.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?,?)',
                       (session, ident, revision, payload, fingerprint, state, stamp))
            db.execute('INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(session,id) DO UPDATE SET '
                       'revision=excluded.revision,state=excluded.state,reason=\'\',replacement=NULL,updated=excluded.updated,managed=max(decisions.managed,excluded.managed)',
                       (session, ident, revision, state, '', None, stamp, stamp, int(managed)))
        if row_id is not None:
            db.execute('INSERT OR IGNORE INTO aliases VALUES (?,?,?,?)', (session, str(row_id), ident, revision))
        row = db.execute('SELECT * FROM decisions WHERE session=? AND id=?', (session, ident)).fetchone()
        # Not on a first version, which changed nothing, nor on an old one sent again, which isn't the one showing.
        if why and 1 < revision == row['revision']:
            self._note(db, row, 'revised', why)
        return self._card(db, row)

    def _note(self, db, row, kind, text):
        # Said once: a repeat of the same request, or of the same tap, doesn't rewrite it.
        if text := said(text):
            db.execute('INSERT OR IGNORE INTO notes VALUES (?,?,?,?,?,?)',
                       (row['session'], row['id'], row['revision'], kind, text, time.time()))

    def publish(self, session, card, why=''):
        """`why` is what changed since the version before, in the bot's words. It's kept beside the card, not in it."""
        with self.db() as db:
            # Give anonymous cards a stable id in the payload, so all display surfaces can deduplicate them.
            card = dict(card)
            card.setdefault('id', 'auto-' + hashlib.sha256(canonical(card).encode()).hexdigest()[:32])
            return self._put(db, session, card, time.time(), True, why=why)

    def ingest(self, session, row_id, card, stamp):
        with self.db() as db:
            return self._put(db, session, card, stamp, False, row_id)

    def _cursor(self, db, session):
        row = db.execute('SELECT row_id FROM cursors WHERE session=?', (session,)).fetchone()
        return row[0] if row else 0

    def sync(self, home, session):
        """Incrementally import transcript aliases, including archived rows, without modifying Hermes DB."""
        path = Path(home) / 'state.db'
        if not path.exists():
            return
        with self.db(write=False) as db:
            seen = self._cursor(db, session)
        source = sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True, timeout=2)
        try:
            rows = source.execute("SELECT id,content,timestamp FROM messages WHERE session_id=? AND id>? "
                                  "AND tool_name IN ('hermes_card','hermit_browser_help') ORDER BY id",
                                  (session, seen)).fetchall()
        finally:
            source.close()
        if not rows:
            return
        with self.db() as db:
            # Another look may have brought some of them in meanwhile.
            seen = self._cursor(db, session)
            rows = [row for row in rows if row[0] > seen]
            for row_id, content, stamp in rows:
                try:
                    card = json.loads(content or '{}').get('card')
                    if isinstance(card, dict):
                        self._put(db, session, card, float(stamp or 0), False, row_id)
                except (ValueError, TypeError, AttributeError):
                    continue
            if rows:
                db.execute('INSERT INTO cursors VALUES (?,?) ON CONFLICT(session) DO UPDATE SET row_id=excluded.row_id',
                           (session, rows[-1][0]))

    def get(self, session, ref):
        with self.db(write=False) as db:
            row = self._resolve(db, session, ref)
            return self._record(db, row)

    def managed_cards(self, since):
        with self.db(write=False) as db:
            rows = db.execute("SELECT * FROM decisions WHERE managed=1 AND (updated>? OR state='open') "
                              "ORDER BY updated DESC,id", (since,)).fetchall()
            return [self._record(db, row) for row in rows]

    def list(self, session, state=None):
        with self.db(write=False) as db:
            rows = db.execute('SELECT * FROM decisions WHERE session=? ORDER BY updated DESC,id', (session,)).fetchall()
            return [self._record(db, row) for row in rows if state is None or row['state'] == state]

    def _close(self, db, row, state, reason, replacement=None):
        if row['state'] == 'working':
            raise ValueError('This decision is already being handled')
        if row['state'] in TERMINAL:
            if row['state'] == state:
                return
            raise ValueError('This decision is already closed')
        values = (state, str(reason)[:500], replacement, time.time(), row['session'], row['id'])
        db.execute('UPDATE decisions SET state=?,reason=?,replacement=?,updated=? WHERE session=? AND id=?', values)
        db.execute('UPDATE revisions SET state=? WHERE session=? AND id=? AND revision=?',
                   (state, row['session'], row['id'], row['revision']))

    def close(self, session, ref, state, reason, why=''):
        """`why` is the owner's own reason for dismissing it, beside the `reason` every device shows as the answer."""
        if state not in TERMINAL - {'superseded'}:
            raise ValueError('Invalid decision state')
        with self.db() as db:
            row = self._resolve(db, session, ref)
            self._close(db, row, state, reason)
            if state == 'dismissed':
                self._note(db, row, 'dismissed', why)

    def dismiss(self, session, refs):
        """Closes the cards put away in the app, all at once. One that's unknown, already settled, being handled or
        since revised is left as it is."""
        refs = set(refs)
        if not refs:
            return
        with self.db(write=False) as db:
            # From the few cards still open, not from every card ever put away.
            marks, names = ','.join('?' * len(SETTLED)), set()
            for row in db.execute(f'SELECT * FROM decisions WHERE session=? AND state NOT IN ({marks})',
                                  (session, *SETTLED)).fetchall():
                names |= {row['id'], self.token(row['id'], row['revision'], session)}
                names |= {alias[0] for alias in db.execute('SELECT row_id FROM aliases WHERE session=? AND id=? AND revision=?',
                                                           (session, row['id'], row['revision']))}
            waiting = [ref for ref in refs & names if self._closable(db, session, ref)]
        if not waiting:
            return
        with self.db() as db:
            for ref in waiting:
                if self._closable(db, session, ref):
                    self._close(db, self._resolve(db, session, ref), 'dismissed', 'Not needed')

    def _closable(self, db, session, ref):
        try:
            return self._resolve(db, session, ref)['state'] not in SETTLED
        except ValueError:
            return False

    def supersede(self, session, ref, replacement, reason):
        with self.db() as db:
            old, new = self._resolve(db, session, ref), self._resolve(db, session, replacement)
            if old['id'] == new['id'] or new['state'] != 'open':
                raise ValueError('Choose a different open replacement decision')
            self._close(db, old, 'superseded', reason, self.token(new['id'], new['revision'], session))

    def action(self, session, ref, label):
        with self.db(write=False) as db:
            row = self._resolve(db, session, ref)
            if row['state'] not in ('open', 'information'):
                raise ValueError('This decision is closed')
            card = self._card(db, row)
            matches = [a for a in card.get('actions', []) if a.get('label') == label]
            if len(matches) != 1:
                raise ValueError('The action is missing or ambiguous')
            return card, matches[0]

    def turned_down(self, session, since):
        """What the owner dismissed here and said why, latest first."""
        with self.db(write=False) as db:
            rows = db.execute("SELECT n.text,v.payload FROM notes n JOIN revisions v ON v.session=n.session AND v.id=n.id "
                              "AND v.revision=n.revision WHERE n.session=? AND n.kind='dismissed' AND n.at>? "
                              "ORDER BY n.at DESC", (session, since)).fetchall()
            return [{'title': str(json.loads(row['payload']).get('title', ''))[:100], 'why': row['text']} for row in rows]

    def history(self, session):
        """Why cards changed and how they closed, for those with something to say, by every name the app may know
        the version showing by."""
        with self.db(write=False) as db:
            changes, whys = {}, {}
            for note in db.execute('SELECT * FROM notes WHERE session=? ORDER BY at DESC', (session,)).fetchall():
                if note['kind'] == 'revised':
                    changes.setdefault(note['id'], []).append({'at': note['at'], 'why': note['text']})
                else:
                    whys[note['id'], note['revision']] = note['text']
            found = {}
            for row in db.execute('SELECT * FROM decisions WHERE session=?', (session,)).fetchall():
                closed = None
                if row['state'] in ('dismissed', 'superseded'):
                    # Anything but the owner's own "Not needed" is the reason it was closed with.
                    why = whys.get((row['id'], row['revision'])) or (row['reason'] if row['reason'] != DONE['dismissed'] else '')
                    if why:
                        closed = {'how': 'replaced' if row['state'] == 'superseded' else
                                  'dismissed' if row['reason'] == DONE['dismissed'] else 'closed', 'why': why, 'at': row['updated']}
                        if row['replacement'] and (next_card := self._latest(db, session, row['replacement'])):
                            closed['next'] = next_card
                if not closed and row['id'] not in changes:
                    continue
                entry = {'changes': changes.get(row['id'], []), **({'closed': closed} if closed else {})}
                names = [self.token(row['id'], row['revision'], session)]
                names += [str(a[0]) for a in db.execute('SELECT row_id FROM aliases WHERE session=? AND id=? AND revision=?',
                                                        (session, row['id'], row['revision']))]
                found.update(dict.fromkeys(names, entry))
            return found

    def _latest(self, db, session, token):
        """The card a token names, by its version now: a replacement can change after it took over."""
        ident = str(token).split(':')[2:3]
        row = db.execute('SELECT id,revision FROM decisions WHERE session=? AND id=?', (session, *ident)).fetchone() if ident else None
        return self.token(row['id'], row['revision'], session) if row else None

    def answers(self, session, states=None):
        """What each closed card says it was closed with. `states` keeps to some ways of closing one."""
        states = tuple(states or DONE)
        with self.db(write=False) as db:
            result = {}
            marks = ','.join('?' * len(states))
            rows = db.execute('SELECT v.id,v.revision,v.state,d.revision AS latest,d.reason,a.row_id FROM revisions v '
                              'JOIN decisions d ON d.session=v.session AND d.id=v.id '
                              'LEFT JOIN aliases a ON a.session=v.session AND a.id=v.id AND a.revision=v.revision '
                              f'WHERE v.session=? AND v.state IN ({marks})', (session, *states)).fetchall()
            for row in rows:
                label = (row['reason'] if row['latest'] == row['revision'] else '') or DONE[row['state']]
                result[self.token(row['id'], row['revision'], session)] = label
                if row['row_id'] is not None:
                    result[row['row_id']] = label
            return result

    def claim(self, session, ref, label, answered=False, kind=None):
        """Accept a decision once across devices/processes before any side effect. A crash stays working."""
        with self.db() as db:
            row = self._resolve(db, session, ref)
            if row['state'] not in ('open', 'information') and not (
                    answered and row['state'] == 'answered' and row['reason'] == label):
                raise ValueError('This decision is closed or already being handled')
            card = self._card(db, row)
            matches = [a for a in card.get('actions', []) if a.get('label') == label]
            if len(matches) != 1:
                raise ValueError('The action is missing or ambiguous')
            if kind and not matches[0].get(kind):
                raise ValueError('This button requires a different action handler')
            try:
                db.execute('INSERT INTO claims VALUES (?,?,?,?)', (session, row['id'], row['revision'], label))
            except sqlite3.IntegrityError:
                raise ValueError('This decision was already accepted; it will not run twice')
            db.execute("UPDATE decisions SET state='working',reason='' WHERE session=? AND id=?", (session, row['id']))
            db.execute("UPDATE revisions SET state='working' WHERE session=? AND id=? AND revision=?",
                       (session, row['id'], row['revision']))
            return card, matches[0]

    def finish(self, session, ref, success, reason):
        with self.db() as db:
            row = self._resolve(db, session, ref)
            if row['state'] != 'working':
                return
            # A failed connector may already have performed a side effect. Do not retry automatically.
            state = 'answered' if success else 'uncertain'
            db.execute('UPDATE decisions SET state=?,reason=?,updated=? WHERE session=? AND id=?',
                       (state, str(reason)[:500], time.time(), session, row['id']))
            db.execute('UPDATE revisions SET state=? WHERE session=? AND id=? AND revision=?',
                       (state, session, row['id'], row['revision']))

    def claim_native(self, session, ref, kind):
        with self.db() as db:
            row = self._resolve(db, session, ref)
            if row['state'] not in ('open', 'information'):
                raise ValueError('This decision is closed or already being handled')
            card = self._card(db, row)
            valid = (str(card.get('app', '')).lower() in ('mail', 'email', 'gmail') if kind == 'mail'
                     else isinstance(card.get(kind), dict))
            if not valid:
                raise ValueError('This card does not support that action')
            try:
                db.execute('INSERT INTO claims VALUES (?,?,?,?)', (session, row['id'], row['revision'], kind))
            except sqlite3.IntegrityError:
                raise ValueError('This decision was already accepted; check its result')
            db.execute("UPDATE decisions SET state='working',reason='' WHERE session=? AND id=?", (session, row['id']))
            db.execute("UPDATE revisions SET state='working' WHERE session=? AND id=? AND revision=?",
                       (session, row['id'], row['revision']))

