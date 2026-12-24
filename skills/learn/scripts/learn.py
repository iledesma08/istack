#!/usr/bin/env python3
"""Learning workspaces: lessons, evidence and spaced reviews. Standard library only.

A lesson holds its exercises as JSON. cards.json holds only the learner's dated attempts:
review dates and the status of each objective are worked out from them every time.
"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from html import escape
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, unquote
from urllib.request import urlopen
from uuid import uuid4
import zlib

KIT = Path(__file__).resolve().parent.parent / 'kit'
INTERVALS = [1, 3, 7, 16, 35, 75, 150]  # days until the next review, by stage
WEAK_GAP = 3                            # a weak answer comes back within these days
TEXTFOLD = '0.10.62'                     # the version this was tried with
FORMAT = 2                              # of cards.json and of the results block
SOLID_GAP = 7                           # days a memory must survive before it counts as solid
DEADLINE_SHARE = 0.2                    # largest gap, as a share of the days left to a deadline
GRADES = ('again', 'hard', 'good')
CONFIDENCE = ('guess', 'think', 'certain')
TYPES = ('choice', 'number', 'short', 'order', 'match', 'recall')
VISUALS = ('explorer', 'diagram', 'tour', '3d', 'chart', 'picture', 'simulation', 'fold')
CODE = re.compile(r'<script type="text/plain" data-code="([^"]+)" data-from="(\d+)">\n?(.*?)\n?[ \t]*</script>', re.S)
SLUG = re.compile(r'[a-z0-9][a-z0-9-]*')


class Problem(Exception):
    pass


def today():
    fixed = os.environ.get('LEARN_TODAY')
    return date.fromisoformat(fixed) if fixed else date.today()


def workspace(root, slug):
    if not SLUG.fullmatch(slug or ''):
        raise Problem(f'invalid topic name: {slug!r} (use lowercase letters, digits and hyphens)')
    path = root / slug
    if path.is_symlink():  # two names for one topic would overwrite each other's results
        raise Problem(f'{slug} is a link: use the name of the real topic')
    if not path.is_dir():
        raise Problem(f'no topic {slug!r} in {root}')
    return path


def topics(root):
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.is_symlink() and SLUG.fullmatch(p.name) and (p / 'cards.json').is_file())


def load_cards(ws):
    path = ws / 'cards.json'
    data = json.loads(path.read_text('utf-8')) if path.is_file() else {'format': FORMAT, 'cards': {}, 'seen': {}}
    if data.get('format') != FORMAT:
        raise Problem(f'{path} was written by another version of this skill (format {data.get("format")}, expected {FORMAT})')
    return data


def save_cards(ws, data):
    save_all([(ws, data)])


def save_all(stores):
    """All the topics of one paste, or none."""
    ready, done = [], []
    try:
        for ws, data in stores:
            text = json.dumps(data, ensure_ascii=False, indent=1) + '\n'
            with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=ws, prefix='.cards-', delete=False) as file:
                file.write(text)
            path = ws / 'cards.json'
            ready.append((Path(file.name), path, path.read_bytes() if path.is_file() else None))
        for new, path, old in ready:
            os.replace(new, path)
            done.append((path, old))
    except OSError:
        for path, old in done:
            path.write_bytes(old) if old is not None else path.unlink()
        raise
    finally:
        for new, _, _ in ready:
            new.unlink(missing_ok=True)


@contextmanager
def one_writer(root):
    """Two agents or two pastes at once must not overwrite each other's results."""
    with open(root / '.lock', 'w') as file:
        try:
            import fcntl
        except ImportError:  # Windows
            import msvcrt
            while True:
                try:
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except PermissionError:  # another process has it
                    time.sleep(0.05)
            try:
                yield
            finally:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield


def deadline(ws):
    path = ws / 'MISSION.md'
    found = re.search(r'^Deadline:\s*(\d{4}-\d\d-\d\d)', path.read_text('utf-8'), re.M) if path.is_file() else None
    try:
        return date.fromisoformat(found[1]) if found else None
    except ValueError:
        raise Problem(f'{path}: {found[1]} is not a date')


def objectives(ws):
    """Rows of MAP.md: | O1 | Can ... | O0, O2 | ... |"""
    path = ws / 'MAP.md'
    found = {}
    for line in path.read_text('utf-8').splitlines() if path.is_file() else []:
        cells = [c.strip().replace('\\|', '|') for c in re.split(r'(?<!\\)\|', line.strip().strip('|'))]
        if len(cells) >= 3 and re.fullmatch(r'O\d+', cells[0]):
            if cells[0] in found:
                raise Problem(f'{path}: {cells[0]} appears twice')
            if not re.fullmatch(r'(O\d+(\s*,\s*O\d+)*)?-?', cells[2]):
                raise Problem(f'{path}: {cells[0]} needs {cells[2]!r}: write IDs separated by commas')
            found[cells[0]] = {'can': cells[1], 'needs': re.findall(r'O\d+', cells[2])}
    for key, item in found.items():
        for need in item['needs']:
            if need not in found:
                raise Problem(f'{path}: {key} needs {need}, which is not in the map')
    free, left = set(), dict(found)
    while left:
        step = [key for key, item in left.items() if set(item['needs']) <= free]
        if not step:
            raise Problem(f'{path}: {", ".join(left)} need each other in a circle')
        free.update(step)
        for key in step:
            del left[key]
    return found


class Scripts(HTMLParser):
    """Where the live exercises script and the comments of a page are. A copy inside a comment is not live."""

    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.starts, self.found, self.comments, self.open = [0], [], [], None
        for line in text.splitlines(keepends=True):
            self.starts.append(self.starts[-1] + len(line))
        self.feed(text)

    def at(self):
        line, column = self.getpos()
        return self.starts[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and dict(attrs).get('id') == 'exercises':
            self.open = self.at() + len(self.get_starttag_text())

    def handle_endtag(self, tag):
        if tag == 'script' and self.open is not None:
            self.found.append((self.open, self.at()))
            self.open = None

    def handle_comment(self, data):
        self.comments.append((self.at(), self.at() + len(data) + 7))


def exercises(lesson):
    text = lesson.read_text('utf-8')
    found = Scripts(text).found
    if len(found) != 1:
        raise Problem(f'{lesson}: found {len(found)}, expected one <script type="application/json" id="exercises"> block')
    try:
        return json.loads(text[slice(*found[0])])
    except json.JSONDecodeError as error:
        raise Problem(f'{lesson}: exercises are not valid JSON: {error} (a TeX backslash is written \\\\ in JSON)')


def by_id(ws):
    """Every exercise of a topic: {id: [(lesson, item), ...]}, and what could not be read."""
    found, broken = {}, []
    for path in sorted((ws / 'lessons').glob('*.html')):
        try:
            items = exercises(path)
        except Problem as error:
            broken.append(str(error))
            continue
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and isinstance(item.get('id'), str) and (item.get('pre') or item.get('objective')):
                found.setdefault(item['id'], []).append((path.stem, item))
            else:
                broken.append(f'{path}: an exercise has no id or no objective')
    return found, broken


def locate(ws, key, lesson):
    """IDs are permanent, so an exercise is found even if its lesson was renamed after the learner opened it."""
    places = by_id(ws)[0].get(key, [])
    return places[0] if len(places) == 1 else (lesson, None)


def lesson_file(ws, name):
    if not re.fullmatch(r'\d{4}-[a-z0-9-]+', name or ''):
        raise Problem(f'invalid lesson name: {name!r}')
    path = ws / 'lessons' / f'{name}.html'
    if not path.is_file():
        raise Problem(f'no lesson {path}')
    return path


def plan(card, limit):
    """Stage, next review and proven retention, from the dated attempts alone.

    Only a review that was due moves the schedule forward. A weak answer comes back within days,
    and the success that repairs it is asked again the next day. Retention is proven by two successes
    in a row, SOLID_GAP days or more apart; anything else voids it."""
    stage, due, kept, before = 0, None, False, None
    for day, grade in ((date.fromisoformat(h['at'][:10]), h['grade']) for h in card['history']):
        on_time = due is None or day >= due
        repaired = before is not None and before[1] != 'good'
        kept = grade == 'good' and (kept or bool(before and before[1] == 'good' and (day - before[0]).days >= SOLID_GAP))
        if grade == 'good' and not on_time:
            due = min(due, day + timedelta(days=1)) if repaired else due
            before = (day, grade)
            continue
        if grade == 'good':
            stage = min(stage + (before is not None and not repaired), len(INTERVALS) - 1)
        else:
            stage = 0 if grade == 'again' else max(stage - 1, 0)
        days = 1 if grade == 'good' and repaired else INTERVALS[stage] if grade == 'good' else min(INTERVALS[stage], WEAK_GAP)
        if limit and limit > day:
            days = min(days, max(1, round((limit - day).days * DEADLINE_SHARE)))
        then = day + timedelta(days=days)
        due = then if on_time or grade == 'again' else min(due, then)
        before = (day, grade)
    return {'stage': stage, 'due': due or date.fromisoformat(card['born']) + timedelta(days=1), 'kept': kept}


def new_card(lesson, item, day):
    return {'lesson': lesson, 'objective': item['objective'], 'rev': revision(item), 'scoring': scoring(item),
            'born': day, 'history': [], 'pending': []}


def add_attempt(card, attempt, grade):
    """Help and guesses are not unaided success, whoever graded them."""
    if grade == 'good' and (attempt['hints'] or attempt['confidence'] == 'guess'):
        grade = 'hard'
    kept = {k: attempt.get(k) for k in ('id', 'at', 'confidence', 'hints', 'answer', 'variant', 'visual')}
    card['history'] = sorted([*card['history'], {**kept, 'grade': grade}], key=lambda h: (h['at'], h['id']))
    return grade


def fingerprint(parts):
    h, data = 2166136261, '\x1f'.join(parts).encode('utf-16-le')
    for at in range(0, len(data), 2):
        h = (h ^ int.from_bytes(data[at:at + 2], 'little')) * 16777619 & 0xffffffff
    return f'{h:08x}'


def number_text(value):
    return struct.pack('>d', value).hex() if isinstance(value, (int, float)) and not isinstance(value, bool) else ''


def scoring_parts(form):
    return [form.get('type') or '', form.get('objective') or '', form.get('unit') or '', 'exact' if form.get('exact') else '',
            number_text(form.get('answer')), number_text(form.get('tol')), ''.join('+' if o.get('ok') else '-' for o in form.get('options') or []),
            *(form.get('accept') or []), *(form.get('items') or []), *(form.get('rubric') or []),
            *(side for pair in form.get('pairs') or [] for side in pair), *(form.get('extra') or [])]


def revision(item):
    """What the learner was asked and how it is judged. The kit computes the same value in the page."""
    return fingerprint([part for form in versions(item) for part in (
        form.get('prompt') or '', *(o.get('text') or '' for o in form.get('options') or []), *scoring_parts(form), '')])


def scoring(item):
    """How it is judged, apart from the wording."""
    return fingerprint([part for form in versions(item) for part in (*scoring_parts(form), '')])


def versions(item):
    """The exercise as written, then each variant laid over it."""
    base = {k: v for k, v in item.items() if k != 'variants'}
    return [base, *({**base, **v} for v in item.get('variants', []))]


def objective_status(cards):
    """open: never practised · taught: evidence missing · shown: every last attempt right without help
    · solid: also right after a gap of SOLID_GAP days or more."""
    if not cards:
        return 'open'
    if any(c['trouble'] or c['pending'] or not c['history'] or c['history'][-1]['grade'] != 'good' for c in cards):
        return 'taught'
    return 'solid' if all(c['kept'] for c in cards) else 'shown'


def live_cards(ws, goals):
    """The stored cards with their schedule, and what is wrong with those whose question changed."""
    limit, found, places = deadline(ws), {}, by_id(ws)[0]
    mapped = (ws / 'MAP.md').is_file()
    for key, card in load_cards(ws)['cards'].items():
        here = places.get(key, [])
        lesson, item = here[0] if len(here) == 1 else (card['lesson'], None)
        trouble = ''
        if len(here) > 1:
            trouble = f'TWICE {key}: in {" and ".join(name for name, _ in here)}. Give the newer exercise another ID'
        elif item is None:
            trouble = f'LOST {key}: no lesson that can be read has it. Restore it, or retire its objective'
        elif item.get('pre'):
            trouble, item = f'LOST {key}: it is now a prediction. Give the prediction another ID', None
        elif scoring(item) != card['scoring']:
            trouble = f'EDITED {key}: what counts as right changed, so its results no longer count. Ask it again'
        elif revision(item) != card['rev']:
            trouble = f'EDITED {key}: its text changed, so its results no longer count. If it still asks the same: L same {ws.name} {key}'
        active = not mapped or (item or card)['objective'] in goals
        found[key] = {**card, **plan(card, limit), 'lesson': lesson, 'objective': (item or card)['objective'], 'item': item,
                      'trouble': trouble if active else '', 'active': active}
    return found


def summary(root, slug):
    ws = workspace(root, slug)
    goals = objectives(ws)
    cards = live_cards(ws, goals)
    state = {key: objective_status([c for c in cards.values() if c['objective'] == key]) for key in goals}
    reached = {k for k, s in state.items() if s in ('shown', 'solid')}
    ready = [k for k in goals if k not in reached and set(goals[k]['needs']) <= reached]
    asked = {k: c for k, c in cards.items() if c['active'] and c['item'] and not c['pending']}
    due = [k for k, c in asked.items() if c['due'] <= today() or c['trouble']]
    later = [c['due'] for k, c in asked.items() if k not in due]
    return {'objectives': goals, 'state': state, 'ready': ready, 'due': due, 'next': min(later) if later else None, 'cards': cards, 'broken': by_id(ws)[1],
            'pending': {k: c['pending'] for k, c in cards.items() if c['pending']}, 'deadline': deadline(ws)}


def unstyled(lang):
    """Shown by a viewer that serves the page without its kit (lesson.css hides it)."""
    text = ('Acá no cargan los dibujos ni los ejercicios. Pedile a tu agente que abra esta página en el navegador.'
            if lang.lower().startswith('es') else
            'The drawings and the exercises do not load here. Ask your agent to open this page in the browser.')
    return f'<p class="nokit"><strong>{text}</strong></p>'


def install_kit(root):
    target = root / '_kit'
    shutil.copytree(KIT, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns('template.html'))


def cmd_new(root, args):
    if not SLUG.fullmatch(args.topic):
        raise Problem('use lowercase letters, digits and hyphens for the topic name')
    ws = root / args.topic
    if ws.exists():
        raise Problem(f'{ws} already exists')
    for name in ('lessons', 'reference', 'assets'):
        (ws / name).mkdir(parents=True)
    save_cards(ws, load_cards(ws))
    install_kit(root)
    print(ws)


def cmd_status(root, args):
    names = [args.topic] if args.topic else topics(root)
    print(f'Today: {today()} · root: {root}')
    if not names:
        print('No topics yet.')
    for name in names:
        try:
            info = summary(root, name)
        except Problem as error:
            print(f'\n{name}: FIX THIS FIRST: {error}')
            continue
        limit = info['deadline']
        extra = f' · deadline {limit} ({(limit - today()).days} days)' if limit else ''
        print(f'\n{name}: {len(info["due"])} due · next review {info["next"] or "none"}{extra}')
        for key, goal in info['objectives'].items():
            mark = ' <- ready' if key in info['ready'] else ''
            if args.topic or mark:
                print(f'  {key} [{info["state"][key]}] {goal["can"]}{mark}')
        for text in info['broken']:
            print(f'  UNREADABLE {text}')
        for card in info['cards'].values():
            if card['trouble']:
                print(f'  {card["trouble"]}')
        for key, attempts in info['pending'].items():
            show_pending(name, key, attempts)


def show_pending(slug, key, attempts):
    """One answer at a time, with the ID that `grade` asks for: a decision cannot land on an answer nobody read."""
    attempt, more = attempts[0], len(attempts) - 1
    print(f'\nGRADE THIS {slug} {key} --attempt {attempt["id"]} ({attempt["at"][:10]}, {attempt["confidence"]}, {attempt["hints"]} hints, '
          f'self-graded {attempt["self"]})\n  asked: {attempt["prompt"]}\n  answer: {attempt["answer"]}')
    for point in attempt['rubric']:
        print(f'  - {point}')
    if more:
        print(f'  ({more} more answer{"s" if more > 1 else ""} to this one after it)')


def cmd_lesson(root, args):
    ws = workspace(root, args.topic)
    if not SLUG.fullmatch(args.name):
        raise Problem('use lowercase letters, digits and hyphens for the lesson name')
    install_kit(root)
    numbers = [int(p.name[:4]) for p in (ws / 'lessons').glob('[0-9][0-9][0-9][0-9]-*.html')]
    number = f'{max(numbers, default=0) + 1:04d}'
    path = ws / 'lessons' / f'{number}-{args.name}.html'
    text = (KIT / 'template.html').read_text('utf-8')
    for key, value in {'%TITLE%': escape(args.title), '%TOPIC%': args.topic, '%LESSON%': path.stem,
                       '%NUMBER%': number, '%LANG%': escape(args.lang), '%UNSTYLED%': unstyled(args.lang)}.items():
        text = text.replace(key, value)
    path.write_text(text, 'utf-8')
    print(f'{path}\n\nVisuals so far:')
    cmd_visuals(root, args)


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.placed, self.after, self.links, self.remote, self.sources = [], [], [], [], 0
        self.figures, self.excerpts, self.no_visual = [], 0, ''

    in_style, in_title, title, lesson, lang = False, False, '', '', 'en'

    def styles(self, css):
        self.links += [u for u in re.findall(r"""url\(\s*["']?([^"')]+)""", css) if not re.match(r'(https?:|data:|#)', u)]

    def handle_data(self, data):
        if self.in_style:
            self.styles(data)
        if self.in_title:
            self.title += data

    def handle_endtag(self, tag):
        self.in_style = self.in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'figure' and 'data-visual' in a:
            self.figures.append((a.get('id') or '', a['data-visual'] or ''))
        if tag == 'html':
            self.lesson = a.get('data-lesson') or ''
            self.lang = a.get('lang') or 'en'
        if tag == 'main':
            self.no_visual = a.get('data-no-visual') or ''
        self.excerpts += 'data-code' in a
        if 'data-ex' in a:
            self.placed.append(a['data-ex'])
        if 'data-after' in a:
            self.after += (a['data-after'] or '').split()
        for part in (a.get('srcset') or '').split(','):
            if part.strip() and not re.match(r'(https?:|data:)', part.strip()):
                self.links.append(part.split()[0])
        self.styles(a.get('style') or '')
        self.in_style, self.in_title = tag == 'style', tag == 'title' and not self.title
        for key in ('src', 'href', 'poster', 'data'):
            value = a.get(key) or ''
            if tag == 'a' and value and value[0] != '#' and 'src' in (a.get('class') or '').split():
                self.sources += 1
            if value and not re.match(r'(https?:|#|data:|mailto:)', value):
                self.links.append(value)
            if re.match(r'(https?:)?//', value) and tag != 'a':
                self.remote.append(value)


def exercise_problems(item, number, goals):
    name = item.get('id', '?')
    out = []
    if not re.fullmatch(number + r'-[a-z0-9-]+', str(name)):
        out.append(f'id must start with {number}-')
    if item.get('type') not in TYPES:
        out.append(f'type must be one of {", ".join(TYPES)}')
    for key in ('prompt', 'solution', 'proof'):
        if not str(item.get(key) or '').strip():
            out.append(f'missing {key}')
    if not item.get('pre'):
        if item.get('objective') not in goals:
            out.append(f'objective {item.get("objective")!r} is not in MAP.md')
        if not item.get('hints') and not item.get('exam'):
            out.append('missing hints (or "exam": true, for practice in exam conditions)')
        if item.get('type') == 'number' and not item.get('variants'):
            out.append('number needs a variant, or the review trains the memory of one result')
    for at, version in enumerate(versions(item)):
        kind = version.get('type')
        if at:
            changed = item['variants'][at - 1]
            if any(not str(changed.get(k) or '').strip() or changed[k] == item.get(k) for k in ('prompt', 'solution', 'proof')):
                out.append('each variant needs its own prompt, solution and proof')
            if {'id', 'type', 'pre', 'objective'} & set(changed):
                out.append('a variant cannot change id, type, pre or objective')
        if kind == 'choice':
            options = version.get('options') or []
            if len(options) < 2 or not any(o.get('ok') for o in options) or all(o.get('ok') for o in options):
                out.append('choice needs right and wrong options')
            if any(not o.get('why') for o in options):
                out.append('every option needs a why')
        if kind == 'number' and (isinstance(version.get('answer'), bool)
                                 or not isinstance(version.get('answer'), (int, float))):
            out.append('number needs a numeric answer')
        elif kind == 'number' and abs(version['answer']) >= 2 ** 53:
            out.append('the answer is too large for number: use short with exact')
        if kind == 'short' and not version.get('accept'):
            out.append('short needs an accept list')
        if kind == 'order' and len(version.get('items') or []) < 3:
            out.append('order needs three or more items')
        if kind == 'match':
            pairs = version.get('pairs') or []
            if len(pairs) < 3 or any(not isinstance(q, list) or len(q) != 2 for q in pairs) or len({q[1] for q in pairs}) != len(pairs):
                out.append('match needs three or more pairs [left, right], with every right different')
        if kind == 'recall' and len(version.get('rubric') or []) < 2:
            out.append('recall needs a rubric with two or more points')
    if re.search(r'[\x00-\x09\x0b-\x1f]|\\\([^)]*\n', _strings(item)):
        out.append('has a control character: a TeX backslash is written \\\\ in JSON')
    return [f'{name}: {text}' for text in out]


def figure_problems(page, number):
    out = []
    for key, kind in page.figures:
        if not re.fullmatch(number + r'-v[a-z0-9-]+', key):
            out.append(f'figure id {key!r} must start with {number}-v')
        if kind not in VISUALS:
            out.append(f'{key}: data-visual must be one of {", ".join(VISUALS)}')
    ids = [key for key, _ in page.figures]
    out += [f'{key}: figure id used {ids.count(key)} times' for key in sorted(set(ids)) if ids.count(key) > 1]
    if all(kind == 'fold' for _, kind in page.figures) and not page.no_visual:  # a fold is text
        out.append('no visual: add a <figure data-visual>, or say why none helps in <main data-no-visual="...">')
    return out


def code_problems(ws, text, expected):
    """Each excerpt must be, line for line, what the repository says."""
    found = CODE.findall(text)
    if len(found) != expected:
        return ['an excerpt is malformed: write <script type="text/plain" data-code="path" data-from="12">']
    if not found:
        return []
    sources = ws / 'SOURCES.md'
    line = re.search(r'^Repo: (.+) @ (\S+)\s*$', sources.read_text('utf-8') if sources.is_file() else '', re.M)
    if not line:
        return ['excerpts need the line "Repo: /absolute/path @ commit" in SOURCES.md']
    out, repo = [], Path(line[1]).expanduser()
    for name, start, body in found:
        shown = subprocess.run(['git', '-C', str(repo), 'show', f'{line[2]}:{name}'], capture_output=True, timeout=30)
        real = shown.stdout.decode('utf-8', 'replace') if shown.returncode == 0 else None
        if real is None:
            out.append(f'{name}: not in {line[0].strip()}')
            continue
        lines = re.sub(r'<\\/script', '</script', body, flags=re.I).splitlines()
        if not lines or real.splitlines()[int(start) - 1:int(start) - 1 + len(lines)] != lines:
            out.append(f'{name}:{start}: the excerpt differs from the repository; copy it again')
    return out


def rendered(item):
    """The HTML the page shows of an exercise, in each of its forms. Proofs and plain-text answers are not HTML."""
    for form in versions(item):
        yield from (form.get(k) or '' for k in ('prompt', 'solution', 'unit'))
        yield from (o.get(k) or '' for o in form.get('options') or [] for k in ('text', 'why'))
        yield from (text for k in ('hints', 'items', 'rubric') for text in form.get(k) or [])
        yield from (pair[0] for pair in form.get('pairs') or [])


URL_AT = re.compile(r"""(\b(?:src|href|poster|data)\s*=\s*["']?|url\(\s*["']?)\.\./""", re.I)
SRCSET = re.compile(r"""(\bsrcset\s*=\s*)("[^"]*"|'[^']*'|[^\s"'>]+)""", re.I)


def localize(item, topic):
    """The review page sits two folders above the lesson, so what it loads is found from there.

    Only inside tags: the same text shown as code, or an accepted answer, stays as it is."""
    def tag(m):
        text = SRCSET.sub(lambda n: n[1] + re.sub(r'(^["\']?\s*|,\s*)\.\./', lambda q: f'{q[1]}{topic}/', n[2]), m[0])
        return URL_AT.sub(lambda n: f'{n[1]}{topic}/', text)

    def move(html):
        return re.sub(r'<[a-zA-Z][^<>]*>', tag, html)

    made = {**item, **{k: move(item[k]) for k in ('prompt', 'solution', 'unit') if item.get(k)},
            **{k: [move(text) for text in item[k]] for k in ('hints', 'items', 'rubric') if item.get(k)}}
    if item.get('options'):
        made['options'] = [{**o, **{k: move(o[k]) for k in ('text', 'why') if o.get(k)}} for o in item['options']]
    if item.get('pairs'):
        made['pairs'] = [[move(left), right] for left, right in item['pairs']]
    return made


def local_urls(html):
    """Files that a piece of HTML loads or links to."""
    page = Page()
    page.feed(html)
    return page.links


def clean_url(url):
    return unquote(url.split('#')[0].split('?')[0])


def missing(url, folder):
    """A kit file must be in the kit of this skill, not left over in an old copy."""
    path = Path(os.path.normpath(folder / clean_url(url)))
    return not (KIT / path.relative_to(path.parents[len(path.parts) - path.parts.index('_kit') - 2])).exists() if '_kit' in path.parts else not path.exists()


def _strings(value):
    """All the text inside a JSON value."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        value = list(value.values())
    return ' '.join(map(_strings, value)) if isinstance(value, list) else ''


def find_browser():
    if os.environ.get('CHROME_PATH'):
        return os.environ['CHROME_PATH']
    cache = Path.home() / '.cache/ms-playwright'
    for pattern in ('chromium_headless_shell-*/*/*headless*shell', 'chromium-*/chrome-linux*/chrome'):
        found = sorted(p for p in cache.glob(pattern) if os.access(p, os.X_OK) and p.is_file())
        if found:
            return str(found[-1])
    for base in filter(None, map(os.environ.get, ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'))):  # Windows
        chrome = Path(base) / 'Google/Chrome/Application/chrome.exe'
        if chrome.is_file():
            return str(chrome)
    return next((shutil.which(n) for n in ('google-chrome', 'chromium', 'chromium-browser') if shutil.which(n)), None)


def browse(browser, url, *flags):
    with tempfile.TemporaryDirectory() as profile:
        return subprocess.run([browser, '--headless', '--no-sandbox', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--hide-scrollbars',
                               '--allow-file-access-from-files', f'--user-data-dir={profile}',
                               '--virtual-time-budget=4000', *flags, url],
                              capture_output=True, encoding='utf-8', errors='replace', timeout=90)


def cmd_check(root, args):
    lesson = Path(args.lesson).resolve()
    if lesson.name == 'review.html':
        return check_page(root, lesson, args, [])
    ws = lesson.parent.parent
    install_kit(ws.parent)  # the page is checked, and read, with today's kit
    text = lesson.read_text('utf-8')
    page = Page()
    page.feed(text)
    lookup = lesson.parent.name == 'reference'  # a page to consult: no exercises, no learner's verdict
    items = [] if lookup else exercises(lesson)
    goals = objectives(ws)
    problems = [p for item in items for p in exercise_problems(item, lesson.name[:4], goals)]
    ids = [i.get('id') for i in items]
    problems += [f'{i}: defined {ids.count(i)} times' for i in sorted(set(map(str, ids))) if ids.count(i) > 1]
    problems += [f'{i}: placed {page.placed.count(i)} times in the page, expected once' for i in ids
                 if page.placed.count(i) != 1]
    problems += [f'{i}: placed but not defined' for i in page.placed if i not in ids]
    problems += [f'data-after points to {i}, which is not an exercise' for i in page.after if i not in ids]
    problems += [f'loads from the network: {u}' for u in page.remote]
    problems += [f'broken link: {u}' for u in page.links if missing(u, lesson.parent)]
    if not lookup:
        if page.lesson != lesson.stem:
            problems.append(f'the page says data-lesson="{page.lesson}" and the file is {lesson.stem}: write the same')
        elsewhere = by_id(ws)[0]
        problems += [f'{i.get("id")}: also in {name}. IDs are permanent and unique in the topic' for i in items for name, _ in elsewhere.get(i.get('id'), []) if name != lesson.stem]
        scheduled = load_cards(ws)['cards']
        problems += [f'{i["id"]}: has results as an exercise, so a prediction needs another ID' for i in items if i.get('pre') and i.get('id') in scheduled]
    if 'TODO' in text:
        problems.append('TODO left from the template')
    if 'class="nokit"' not in text:
        problems.append(f'no notice for viewers that cannot load the kit: put this first in <body>: {unstyled(page.lang)}')
    if not page.sources:
        problems.append('no source: cite claims with <a class="src" href="https://...">')
    problems += code_problems(ws, text, page.excerpts)
    if not lookup:
        problems += figure_problems(page, lesson.name[:4])
    known = {key for key, _ in page.figures}
    problems += [f'{i.get("id")}: visual {i["visual"]!r} is not a figure of the page' for i in items if i.get('visual') and i['visual'] not in known]
    problems += [f'{i.get("id")}: picture not found: {u}' for i in items for html in rendered(i) for u in local_urls(html) if missing(u, lesson.parent)]
    if not lookup and known and not any(i.get('visual') for i in items):
        problems.append('no exercise says which figure prepares it: add "visual": "<figure id>", or nobody will know whether the figure worked')
    if not lookup and not any(i.get('pre') for i in items):
        problems.append('no prediction: add an exercise with "pre": true before the explanation')
    if not lookup and sum(not i.get('pre') for i in items) < 2:
        problems.append('fewer than two scheduled exercises')
    if not lookup and not any(i.get('transfer') for i in items):
        problems.append('no transfer: mark with "transfer": true an exercise where the idea appears in a new context')
    return check_page(root, lesson, args, problems)


def check_page(root, lesson, args, problems):
    """What only a browser can tell."""
    browser = find_browser()
    if not browser:
        print('SKIPPED browser check: no Chrome or Chromium. Set CHROME_PATH, or open the lesson and look.')
    else:
        shots = Path(args.shots or tempfile.mkdtemp(prefix='learn-shots-')).resolve()  # Chrome on Windows needs the whole path
        shots.mkdir(parents=True, exist_ok=True)
        def look(name, width, theme):
            shot = shots / f'{lesson.stem}-{name}.png'
            url = f'{lesson.as_uri()}#theme={theme}&open'
            dom = browse(browser, url, f'--window-size={width},900', '--dump-dom').stdout
            size = re.search(r'data-learn="ready" data-size="(\d+) (\d+) (\d+)"', dom)
            found = [f'{name}: page error: {e}' for e in re.findall(r'data-learn-error="([^"]*)"', dom)]
            if 'data-no3d="1"' in dom:
                print(f'SKIPPED 3D in {name}: this browser has no WebGL. Open the page and look.')
            if not size:
                return [*found, f'{name}: the page did not finish loading in the browser']
            if int(size[1]) > int(size[2]):
                found.append(f'{name}: content is {size[1]} px wide in a {size[2]} px window')
            if shot.is_file():
                shot.unlink()  # an old one must not pass for this run's
            browse(browser, url, f'--window-size={width},{size[3]}', f'--screenshot={shot}')
            if shot.is_file():
                print(f'Look at: {shot}')
            else:
                found.append(f'{name}: the screenshot was not saved')
            return found

        with ThreadPoolExecutor(2) as pool:
            for found in pool.map(look, ('desktop-light', 'phone-dark'), (1200, 400), ('light', 'dark')):
                problems += found
    for problem in problems:
        print(f'FAIL {problem}')
    print('FAILED' if problems else 'OK' if browser else 'OK, except that nobody has seen the page: the browser check was skipped')
    return 1 if problems else 0


def port_of(root):
    """The same for a folder every time: a browser keeps the answers by address."""
    return 20000 + int(hashlib.sha256(str(root.resolve()).encode()).hexdigest(), 16) % 12000


def serves(root):
    try:
        with urlopen(f'http://127.0.0.1:{port_of(root)}/.learn', timeout=2) as reply:
            return reply.read().decode('utf-8') == str(root.resolve())
    except (OSError, ValueError):
        return False


def cmd_serve(root, args):
    """Only for this computer. `open` starts it."""
    port = port_of(root)

    class Pages(SimpleHTTPRequestHandler):
        def __init__(self, *rest):
            super().__init__(*rest, directory=str(root.resolve()))

        def send_head(self):
            if self.headers.get('Host') != f'127.0.0.1:{port}':  # another site cannot pass for this one
                return self.send_error(403)
            if self.path == '/.learn':
                data = str(root.resolve()).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                return io.BytesIO(data)
            return super().send_head()

        def end_headers(self):
            self.send_header('Cache-Control', 'no-cache')
            super().end_headers()

        def log_message(self, *_):
            pass

    ThreadingHTTPServer(('127.0.0.1', port), Pages).serve_forever()


def detached(*command):
    """It outlives this command, and does not keep the agent's terminal waiting."""
    subprocess.Popen([sys.executable, *command], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def cmd_open(root, args):
    """A sandboxed browser (Flatpak, Snap) reads the page from disk but not its kit, so it goes through a local address."""
    page = Path(args.page).resolve()
    if not page.is_file() or not page.is_relative_to(root.resolve()):
        raise Problem(f'{page} is not a page inside {root}')
    install_kit(root)
    if not serves(root):
        detached(str(Path(__file__).resolve()), '--root', str(root.resolve()), 'serve')
        for _ in range(50):
            if serves(root):
                break
            time.sleep(0.1)
        else:
            raise Problem(f'could not serve {root} at port {port_of(root)}: another program may be using it')
    url = f'http://127.0.0.1:{port_of(root)}/{quote(page.relative_to(root.resolve()).as_posix())}'
    print(url)
    if not args.print:
        detached('-m', 'webbrowser', url)


def cmd_model(root, args):
    """A page opened from disk cannot fetch a GLB, so it travels inside a script."""
    ws, source = workspace(root, args.topic), Path(args.file)
    data = source.read_bytes()
    if data[:4] != b'glTF':
        raise Problem(f'{source} is not a GLB file')
    if not SLUG.fullmatch(source.stem):
        raise Problem('use lowercase letters, digits and hyphens for the file name')
    try:
        size = int.from_bytes(data[12:16], 'little')
        scene = json.loads(data[20:20 + size])
        whole = int.from_bytes(data[8:12], 'little') == len(data) and data[16:20] == b'JSON' and len(data) >= 20 + size
    except ValueError:
        whole = False
    if not whole:
        raise Problem(f'{source} is cut or damaged')
    path = ws / 'assets' / f'{source.stem}.js'
    fresh = path.with_suffix('.new')
    fresh.write_text(f'(window.LEARN_MODELS ||= {{}})["{source.stem}"] = "{base64.b64encode(data).decode()}";\n', 'ascii')
    fresh.replace(path)
    print(f'{path} ({path.stat().st_size // 1024} KB)\nparts: '
          + ', '.join(n['name'] for n in scene.get('nodes', []) if 'mesh' in n and n.get('name')))


def textfold(*command):
    program = shutil.which('textfold')
    if not program:
        raise Problem(f'TextFold is not installed. Ask the learner, then run: uv tool install textfold=={TEXTFOLD}')
    done = subprocess.run([program, *command], capture_output=True, encoding='utf-8')
    if done.returncode:
        raise Problem(f'textfold {command[0]}: {(done.stderr or done.stdout).strip()[-600:]}')
    return done.stdout


LIVE = re.compile(r'^!\[([^\]\n]+)\]\(([\w.-]+\.html)\)[ \t]*$', re.M)
DATA = re.compile(r'(<script type="application/json" id="paper-data">)(.*?)(</script>)', re.S)


def grey_png():
    """What TextFold sees where a live figure will go: it reads the caption and keeps the place."""
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    row = b'\0' + b'\xdd' * 640
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 640, 360, 8, 0, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(row * 360)) + chunk(b'IEND', b'')


def height_of(page, width):
    browser = find_browser()
    dom = browse(browser, page.as_uri(), f'--window-size={width},100', '--dump-dom').stdout if browser else ''
    errors = re.findall(r'data-learn-error="([^"]*)"', dom)
    if errors:
        raise Problem(f'{page.name}: page error: {errors[0]}')
    size = re.search(r'data-learn="ready" data-size="\d+ \d+ (\d+)"', dom)
    return int(size[1]) + 16 if size else 640


def put_live(html, live, assets):
    """The grey pictures of a folded text, replaced by the pages they stand for."""
    found = DATA.search(html)
    data = json.loads(found[2]) if found else {'blocks': []}
    spots = [b for b in data['blocks'] if b.get('k') == 'fig' and '<img' in b.get('html', '')]
    rules = []
    for number, (caption, name) in enumerate(live):
        spot = next((b for b in spots if f'alt="{escape(caption)}"' in b['html'] or f'alt="{caption}"' in b['html']), None)
        if spot is None:
            raise Problem(f'TextFold did not keep the place of {name}: write its caption as plain words, different from the others')
        spots.remove(spot)
        spot['html'] = f'<div class="embed pf-embed"><iframe class="live{number}" src="{escape(name)}" title="{escape(caption)}"></iframe></div>'
        wide, narrow = height_of(assets / name, 660), height_of(assets / name, 340)
        rules.append(f'.live{number}{{height:{wide}px}}@media(max-width:640px){{.live{number}{{height:{narrow}px}}}}')
    text = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    html = html[:found.start(2)] + text + html[found.end(2):]
    links = ''.join(f'<link rel="prefetch" href="{escape(name)}">' for _, name in live)  # so that check and site find them
    # TextFold shrinks figures level by level; a live one stays whole down to Takeaway, and Topic is only the map
    whole = 'figure.fig:has(.embed)[data-l="{}"]'
    style = 'figure.fig .embed iframe{border:0;border-radius:0;background:none}' + ''.join(
        f'{whole.format(n)}{{display:block;margin:12px 0 18px}}{whole.format(n)} .fbody{{display:block;width:auto;max-width:none}}' for n in (1, 2, 3)) + ''.join(rules)
    return html.replace('</head>', f'{links}<style>{style}</style></head>', 1)


def cmd_fold(root, args):
    """A text to read at five levels of detail, as one page that needs nothing else."""
    assets = workspace(root, args.topic) / 'assets'
    if not SLUG.fullmatch(args.name):
        raise Problem('use lowercase letters, digits and hyphens for the name')
    lang = ['--lang', args.lang] if args.lang else []
    source, live = Path(args.source).expanduser(), []
    with tempfile.TemporaryDirectory() as folder:
        if source.suffix.lower() == '.md' and source.is_file():
            text = source.read_text('utf-8')
            live = LIVE.findall(text)
            lost = [name for _, name in live if not (assets / name).is_file()]
            if lost:
                raise Problem(f'not in {assets}: {", ".join(lost)}')
            if live:
                source = Path(folder) / source.name
                source.write_text(LIVE.sub(r'![\1](live.png)', text), 'utf-8')
                (Path(folder) / 'live.png').write_bytes(grey_png())
        doc = json.loads(textfold('get', str(source) if source.is_file() else args.source, '--json', *lang))
    if doc['provenance']['local']:
        raise Problem('no model wrote the levels, so they are only cut sentences. Run `textfold serve` and connect one in Settings')
    made = Path(textfold('export', doc['id']).strip().splitlines()[-1])
    target = assets / f'fold-{args.name}.html'
    if live:
        install_kit(root)
        target.write_text(put_live(made.read_text('utf-8'), live, assets), 'utf-8')
    else:
        shutil.copyfile(made, target)
    hashes = '#level=takeaway' + (f'&lang={args.lang}' if args.lang else '')
    print(f"""{target} ({target.stat().st_size // 1024} KB)
{len(doc['sections'])} sections, {sum(len(s['units']) for s in doc['sections'])} paragraphs. {doc['provenance']['model']} wrote Key, Takeaway and Topic: compare them with the text before teaching with them:
  textfold get {doc['id']} --level key{' ' + ' '.join(lang) if lang else ''}

<figure class="wide" id="NNNN-v-{args.name}" data-visual="fold">
<iframe src="../assets/{target.name}{escape(hashes)}" title="{escape(doc['title'])}"></iframe>
<figcaption>TODO what to look for. <a href="../assets/{target.name}{escape(hashes)}">TODO open it full size</a></figcaption>
</figure>""")


def without_comments(svg):
    return re.sub(r'<!--.*?(-->|$)', '', svg, flags=re.S)


def public_page(path):
    """The page without what only the tutor needs: proofs and comments."""
    text = path.read_text('utf-8')
    scripts = Scripts(text)
    if len(scripts.found) > 1:
        raise Problem(f'{path}: more than one exercises script')
    cuts = [(a, b, '') for a, b in scripts.comments]
    if scripts.found:
        items = exercises(path)
        for item in items:
            if any('<!--' in html for html in rendered(item)):  # without it the page would ask another question
                raise Problem(f'{path}: {item.get("id")} has a hidden comment. Take it out of the lesson')
            for form in [item, *item.get('variants', [])]:
                form.pop('proof', None)
        cuts.append((*scripts.found[0], json.dumps(items, ensure_ascii=False).replace('</', '<\\/')))
    for a, b, new in sorted(cuts, reverse=True):
        text = text[:a] + new + text[b:]
    return text.replace('<head>', '<head>\n<meta name="robots" content="noindex">', 1)


def cmd_site(root, args):
    """A copy of the chosen topics that can go on the web: their pages and only the files those pages use."""
    site, problems, files, sections = root / '_site', [], {}, []
    for slug in args.topics:
        ws = workspace(root, slug).resolve()
        sources = ws / 'SOURCES.md'
        quotes = sources.is_file() and re.search(r'^Repo:', sources.read_text('utf-8'), re.M)
        waiting = [p for part in ('lessons', 'reference') for p in sorted((ws / part).glob('*.html'))]
        rows = []
        listed = {p.resolve() for p in waiting}
        while waiting:
            path = waiting.pop()
            name = path.relative_to(ws) if path.is_relative_to(ws) else path
            real = path.resolve()
            if not real.is_relative_to(ws) or path.is_symlink():
                problems.append(f'{slug}/{name}: leads out of the topic')
                continue
            if f'{slug}/{name}' in files:
                continue
            if path.suffix.lower() != '.html':
                files[f'{slug}/{name}'] = without_comments(path.read_text('utf-8')).encode('utf-8') if path.suffix.lower() == '.svg' else path.read_bytes()
                continue
            text = public_page(path)
            page = Page()
            page.feed(text)
            quotes = quotes or page.excerpts
            if path.resolve() in listed:
                back = 'Todas las lecciones' if page.lang.lower().startswith('es') else 'All lessons'
                text = text.replace('<main', f'<nav class="back"><a href="{"../" * len(Path(slug, name).parent.parts)}index.html">\u2190 {back}</a></nav>\n<main', 1)
            files[f'{slug}/{name}'] = text.encode('utf-8')
            if path.resolve() in listed:
                rows.append((f'{slug}/{name}', page.title.strip() or path.stem))
            shown = json.loads(text[slice(*Scripts(text).found[0])]) if Scripts(text).found else []
            used = page.links + [u for item in shown for html in rendered(item) for u in local_urls(html)]
            for url in used:
                target = Path(os.path.normpath(path.parent / clean_url(url)))
                if target.is_relative_to(root.resolve() / '_kit') and not missing(url, path.parent):
                    continue
                if target.is_relative_to(ws / 'assets') and target.is_file():
                    waiting.append(target)
                elif target.resolve() not in listed:
                    problems.append(f'{slug}/{name}: uses or links to something that is not published: {url}')
        if quotes and not args.with_code:
            raise Problem(f'{slug} quotes code from a repository. The site is public: ask the learner, then add --with-code')
        sections.append(f'<section class="beat"><h2>{escape(slug)}</h2><ul>'
                        + ''.join(f'<li><a href="{escape(to)}">{escape(text)}</a></li>' for to, text in sorted(rows)) + '</ul></section>')
    title = {'es': 'Lecciones', 'en': 'Lessons'}.get(args.lang, 'Lessons')
    if not sections:
        sections.append({'es': '<p>Todavía no hay lecciones.</p>'}.get(args.lang, '<p>No lessons yet.</p>'))
    files['index.html'] = f'''<!doctype html>
<html lang="{escape(args.lang)}" data-topic="site" data-lesson="index"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>{title}</title>
<link rel="stylesheet" href="_kit/lesson.css"></head><body><main><header><h1>{title}</h1></header>
{"".join(sections)}</main><script src="_kit/lesson.js"></script></body></html>
'''.encode('utf-8')
    for name, data in files.items():
        if name.lower().endswith(('.html', '.js', '.svg', '.css', '.json', '.txt', '.md')):
            for private in sorted({m[0] for m in re.finditer(r'file://\S{0,60}|/(?:home|Users)/[\w.-]+/?[^\s"\'<]{0,60}', data.decode('utf-8', 'replace'))}):
                problems.append(f'{name}: shows a path of this computer: {private}')
    if problems:
        print('\n'.join(f'FAIL {p}' for p in problems) + '\nFAILED: nothing was written')
        return 1
    if site.exists() and not (site / '.learn-site').is_file():
        raise Problem(f'{site} was not made by this command')
    site.mkdir(exist_ok=True)
    for old in site.iterdir():  # .git stays: the folder may be the repository that is published
        if old.name not in ('.git', 'README.md'):
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    (site / '.learn-site').touch()
    (site / '.nojekyll').touch()  # without it GitHub Pages leaves out _kit
    install_kit(site)
    for name, data in files.items():
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_bytes(data)
    print(f'{site}/index.html\n' + '\n'.join(f'  {name}' for name in sorted(files)) + '\nOK: these files and the kit are all that would be public')
    return 0


def cmd_blind(root, args):
    for item in exercises(Path(args.lesson)):
        for version in versions(item):
            pairs = version.get('pairs', [])
            choices = [o['text'] for o in version.get('options', [])] or list(version.get('items', [])) or [q[1] for q in pairs] + version.get('extra', [])
            random.Random(version['prompt']).shuffle(choices)
            print(json.dumps({'id': item['id'], 'type': version['type'], 'prompt': version['prompt'],
                              'unit': version.get('unit'), 'choices': choices,
                              **({'match': [q[0] for q in pairs]} if pairs else {})}, ensure_ascii=False))


def blocks(text):
    """Every results block in what was pasted, checked before anything is saved."""
    found, at = [], text.find('{"learn"')
    while at >= 0:
        try:
            data, size = json.JSONDecoder().raw_decode(text[at:])
        except json.JSONDecodeError as error:
            raise Problem(f'a results block is cut or damaged ({error}): ask for a new copy')
        found.append(data)
        at = text.find('{"learn"', at + size)
    if not found:
        raise Problem('no results block found: it starts with {"learn"')

    def answer_ok(a):
        try:
            datetime.fromisoformat(a['at'])
            return (all(isinstance(a[k], str) and (a[k] or k == 'answer') for k in ('topic', 'lesson', 'id', 'answer', 'attempt', 'rev'))
                    and isinstance(a['visual'], (str, type(None))) and a['grade'] in (None, *GRADES) and a['confidence'] in CONFIDENCE
                    and all(type(a[k]) is int and a[k] >= 0 for k in ('hints', 'variant')))
        except (KeyError, TypeError, ValueError):
            return False

    for data in found:
        if data['learn'] != FORMAT:
            raise Problem(f'these results come from another version of the page (format {data["learn"]}): run `check` on the lesson, reload it and copy them again')
        votes, skipped = data.get('visuals') or [], data.get('skipped') or []
        if not (isinstance(data.get('answers'), list) and all(map(answer_ok, data['answers'])) and data.get('stamp')
                and isinstance(votes, list) and all(isinstance(k, str) for k in skipped)
                and all(isinstance(v, dict) and isinstance(v.get('id'), str) and v.get('kind') in VISUALS
                        and v.get('vote') in (None, 'helped', 'confused') for v in votes)):
            raise Problem('a results block has fields this version does not know: ask for a new copy from the page')
    return found


def cmd_record(root, args):
    text = sys.stdin.read() if args.file == '-' else Path(args.file).read_text('utf-8')
    stores, waiting, out, fresh = {}, [], [], 0

    def opened(slug):
        if slug not in stores:
            ws = workspace(root, slug)
            stores[slug] = (ws, load_cards(ws))
        return stores[slug]

    for data in blocks(text):
        for answer in data['answers']:
            slug, key = answer['topic'], answer['id']
            ws, store = opened(slug)
            now = f'{today()}T23:59:59'  # the day they studied counts, but a wrong clock cannot invent the future
            attempt = {**{k: answer[k] for k in ('confidence', 'hints', 'answer', 'variant', 'visual')}, 'id': answer['attempt'], 'at': min(answer['at'], now)}
            same = fingerprint([key, answer['answer'], answer['confidence'], str(answer['hints']), answer['rev']])
            if attempt['id'] in store['seen']:
                if store['seen'][attempt['id']] != same:
                    raise Problem(f'{slug} {key}: two different answers claim to be the same attempt. Ask for a new copy from the page')
                continue
            place, item = locate(ws, key, answer['lesson'])
            if item is None or answer['variant'] >= len(versions(item)):
                raise Problem(f'{slug}: expected one exercise {key} with that form in the topic, and nothing was saved. It was answered in {answer["lesson"]}: restore it, or remove the copy')
            lesson = [i for places in by_id(ws)[0].values() for name, i in places if name == place]
            asked, day = versions(item)[answer['variant']], attempt['at'][:10]
            store['seen'][attempt['id']] = same
            fresh += 1
            for other in lesson:  # a skipped exercise is evidence still missing, so it gets a card too
                if not other.get('pre'):
                    card = store['cards'].setdefault(other['id'], new_card(place, other, day))
                    card['born'] = min(card['born'], day)
            tail = f'{answer["confidence"]}, {answer["hints"]} hints: {json.dumps(answer["answer"], ensure_ascii=False)}'
            if answer['rev'] != revision(asked):
                store.setdefault('uncounted', []).append({**attempt, 'exercise': key, 'why': 'the question changed after they answered'})
                out.append(f'NOT COUNTED {slug} {key}: the question changed after they answered. {tail}')
                continue
            if item.get('pre'):
                store.setdefault('predictions', []).append({**attempt, 'exercise': key, 'grade': answer['grade']})
                out.append(f'prediction {slug} {key} [{answer["grade"] or "open"}] {tail}')
                continue
            card = store['cards'][key]
            if card['rev'] != revision(item):
                for left in card['pending']:
                    out.append(f'OLD ANSWER {slug} {key}, to a question that has changed: comment it, it does not count\n'
                               f'  asked: {left["prompt"]}\n  answer: {left["answer"]}')
                old = {k: card[k] for k in ('rev', 'objective', 'history', 'pending')}
                card = store['cards'][key] = {**new_card(place, item, day), 'old': [*card.get('old', []), old]}
            card['lesson'] = place
            if item['type'] == 'recall':
                card['pending'] = sorted([*card['pending'], {**attempt, 'prompt': asked['prompt'], 'rubric': asked['rubric'],
                                                             'self': answer['grade']}], key=lambda a: (a['at'], a['id']))
                if (slug, key) not in waiting:
                    waiting.append((slug, key))
                continue
            if answer['grade'] is None:
                raise Problem(f'{slug} {key} came without a result: ask for a new copy from the page')
            grade = add_attempt(card, attempt, answer['grade'])
            flag = '  << CERTAIN BUT WRONG' if grade == 'again' and answer['confidence'] == 'certain' else ''
            out.append(f'{grade:5} {slug} {key} (answered {day}, next {plan(card, deadline(ws))["due"]}) {tail}{flag}')
        fresh += save_votes(data, opened, out)
        if data.get('skipped'):
            out.append(f'\nNot attempted: {", ".join(data["skipped"])}')
        if data.get('unclear'):
            seen = opened(data['topic'])[1]['seen'] if data.get('topic') in topics(root) else {}
            mark = f'{data["stamp"]}?{data["unclear"]}'
            if mark not in seen:
                seen[mark] = ''
                out.append(f'\nStill unclear to the learner: {data["unclear"]}')
                fresh += 1
    if not fresh:
        raise Problem('nothing new in these results: they were already recorded, or no exercise was attempted')
    save_all(stores.values())
    print('\n'.join(out))
    for r in visual_results(root):
        if r['topic'] in stores and worth_saving(r):
            print(f'\nWORTH SAVING {r["topic"]} {r["id"]}: it helped and its practice was right at the first attempt. See "Improving with use"')
    for slug, key in waiting:
        show_pending(slug, key, stores[slug][1]['cards'][key]['pending'])


def save_votes(data, opened, out):
    """What the learner said of each visual. The latest vote counts, in whatever order they are pasted."""
    rows, changes = [v for v in data.get('visuals') or [] if isinstance(v, dict)], 0
    if not rows or not SLUG.fullmatch(data.get('topic') or ''):
        return 0
    kept = opened(data['topic'])[1].setdefault('visuals', {})
    for row in rows:
        old, at = kept.get(row['id'], {}), row.get('at') or ''
        if row['vote'] is None or at < old.get('at', ''):
            kept.setdefault(row['id'], {'lesson': data['lesson'], 'kind': row['kind'], 'from': row.get('from') or '', 'vote': None})
            continue
        if row['vote'] != old.get('vote') or (row.get('why') or '') != old.get('why'):
            changes += 1
            if row['vote'] == 'confused':
                out.append(f'CONFUSING VISUAL {data["topic"]} {row["id"]} ({row["kind"]}): show the idea in another form. They saw: {row.get("why") or "(ask them)"}')
        kept[row['id']] = {'lesson': data['lesson'], 'kind': row['kind'], 'from': row.get('from') or '', 'vote': row['vote'], 'at': at, 'why': row.get('why') or ''}
    return changes


def visual_results(root):
    """Each figure the learner has seen, with their vote and the first attempts at the exercises it prepares."""
    for slug in topics(root):
        try:
            store = load_cards(root / slug)
        except Problem:
            continue  # `status` says what is wrong with it
        for key, seen in store.get('visuals', {}).items():
            seen_with = [[h for part in (*c.get('old', []), c) for h in part['history'] if h.get('visual') == key] for c in store['cards'].values()]
            first = [min(list_, key=lambda h: (h['at'], h['id']))['grade'] for list_ in seen_with if list_]
            yield {**seen, 'topic': slug, 'id': key, 'right': first.count('good'), 'tried': len(first),
                   'path': root / slug / 'lessons' / f'{seen["lesson"]}.html'}


def cmd_visuals(root, args):
    """The library with its record, then what is known by kind, then every opinion."""
    rows = list(visual_results(root))
    saved = sorted((root / '_visuals').glob('*.js')) if (root / '_visuals').is_dir() else []

    def record(group):
        votes = [r['vote'] for r in group]
        return (f'used {len(group)}, helped {votes.count("helped")}, confused {votes.count("confused")}, '
                f'first attempts right {sum(r["right"] for r in group)}/{sum(r["tried"] for r in group)}')

    if not rows and not saved:
        print('No visual has results yet.')
        return
    for path in saved:
        lines = path.read_text('utf-8').strip().splitlines() or ['']
        print(f'SAVED {path.stem}: {lines[0].strip("/* ")}\n  {path}\n  {record([r for r in rows if r.get("from") == path.stem])}')
    for kind in sorted({r['kind'] for r in rows}):
        print(f'{kind}: {record([r for r in rows if r["kind"] == kind])}')
    for r in rows:
        if r['vote']:
            print(f'  {r["vote"]}: {r["topic"]} {r["id"]} ({r["kind"]}) {r["path"]}' + (f' · they saw: {r["why"]}' if r.get('why') else ''))
        if worth_saving(r):
            print(f'  WORTH SAVING {r["topic"]} {r["id"]}: it helped and its practice was right at the first attempt')


def worth_saving(r):
    return r['vote'] == 'helped' and not r.get('from') and r['tried'] and r['right'] == r['tried']


def cmd_grade(root, args):
    ws = workspace(root, args.topic)
    store = load_cards(ws)
    if args.card not in store['cards']:
        raise Problem(f'no card {args.card} in {args.topic}: a card exists once its lesson results are recorded')
    card = store['cards'][args.card]
    if card['pending']:
        attempt = card['pending'][0]
        if args.attempt != attempt['id']:
            show_pending(args.topic, args.card, card['pending'])
            raise Problem(f'read the answer above, then grade it with --attempt {attempt["id"]}')
        card['pending'].pop(0)
    elif args.answer:
        now = f'{today()}T{datetime.now():%H:%M:%S.%f}'
        try:
            at = min(datetime.fromisoformat(args.at).isoformat(), now) if args.at else now
        except ValueError:
            raise Problem(f'{args.at} is not a date and time: write 2027-01-31T18:30')
        attempt = {'id': f'chat-{uuid4().hex[:10]}', 'at': at, 'confidence': args.confidence, 'hints': args.hints,
                   'answer': args.answer, 'variant': None}
    else:
        raise Problem(f'nothing to grade in {args.card}. For an attempt made in chat, add --answer "what you asked and what they said"')
    grade = add_attempt(card, attempt, args.grade)
    save_cards(ws, store)
    note = ' (good needs an answer without hints or guessing)' if grade != args.grade else ''
    print(f'{args.card}: {grade}{note}, next review {plan(card, deadline(ws))["due"]}')
    if grade == 'again' and attempt['confidence'] == 'certain':
        print('CERTAIN BUT WRONG: ask what they were thinking')
    if card['pending']:
        show_pending(args.topic, args.card, card['pending'])


def cmd_same(root, args):
    """The wording of an exercise changed but not what it asks: its results still count."""
    ws = workspace(root, args.topic)
    store = load_cards(ws)
    live = live_cards(ws, objectives(ws)).get(args.card)
    if not live or not live['item']:
        raise Problem(f'no exercise {args.card} with results in {args.topic}')
    card = store['cards'][args.card]
    if scoring(live['item']) != card['scoring']:
        raise Problem(f'what counts as right changed in {args.card}, so the old results answer another question. Ask it again')
    card['rev'] = revision(live['item'])
    save_cards(ws, store)
    print(f'{args.card}: its results count again')


def due_items(root, names, limit):
    """Most overdue first, then mixed so that neighbours come from different objectives."""
    found = []
    for slug in names:
        try:
            info = summary(root, slug)
        except Problem as error:
            print(f'SKIPPED {slug}: {error}', file=sys.stderr)
            continue
        found += [(info['cards'][key]['due'], slug, key, info['cards'][key]) for key in info['due']]
    groups = {}
    for _, slug, key, card in sorted(found, key=lambda f: f[:3])[:limit]:
        forms = versions(card['item'])
        asked = [h['variant'] for h in card['history'] if h['variant'] is not None]  # chat attempts had no form of their own
        at = (asked[-1] + 1) % len(forms) if asked else 0
        item = {**localize(forms[at], slug), 'visual': None, 'rev': revision(forms[at]), 'variant': at, 'topic': slug, 'lesson': card['lesson']}
        groups.setdefault((slug, card['objective']), []).append(item)
    lanes = list(groups.values())
    random.Random(today().isoformat()).shuffle(lanes)
    mixed = []
    while any(lanes):
        mixed += [lane.pop(0) for lane in lanes if lane]
    return mixed, len(found)


def cmd_review(root, args):
    names = args.topics or topics(root)
    items, total = due_items(root, names, args.limit)
    path = root / 'review.html'
    if not items:
        path.unlink(missing_ok=True)
        print('Nothing is due.')
        return
    install_kit(root)
    data = json.dumps(items, ensure_ascii=False).replace('</', '<\\/')
    title = {'es': 'Repaso', 'en': 'Review'}.get(args.lang, 'Review')
    places = '\n'.join(f'<div data-ex="{escape(i["id"])}" data-topic="{escape(i["topic"])}"></div>' for i in items)
    path.write_text(f'''<!doctype html>
<html lang="{escape(args.lang)}" data-topic="review" data-lesson="review-{today()}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} {today()}</title>
<link rel="stylesheet" href="_kit/katex/katex.min.css"><link rel="stylesheet" href="_kit/lesson.css"></head><body>
{unstyled(args.lang)}<main>
<header><p class="where">{today()}</p><h1>{title}</h1></header>
<section class="beat">{places}</section></main>
<script type="application/json" id="exercises">{data}</script>
<script src="_kit/katex/katex.min.js"></script><script src="_kit/katex/auto-render.min.js"></script>
<script src="_kit/lesson.js"></script></body></html>
''', 'utf-8')
    print(f'{path}\n{len(items)} of {total} due')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', default='~/learning', help='folder with all topics (default: ~/learning)')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('new', help='create a topic')
    p.add_argument('topic')
    p = sub.add_parser('status', help='what is due, reached and ready to learn')
    p.add_argument('topic', nargs='?')
    p = sub.add_parser('open', help='open a page in the browser of the learner')
    p.add_argument('page')
    p.add_argument('--print', action='store_true', help='only print the address')
    sub.add_parser('serve', help='used by open')
    p = sub.add_parser('lesson', help='create the next lesson from the template')
    p.add_argument('topic')
    p.add_argument('name')
    p.add_argument('title')
    p.add_argument('--lang', default='es')
    p = sub.add_parser('check', help='validate a lesson and take screenshots')
    p.add_argument('lesson')
    p.add_argument('--shots', help='folder for the screenshots')
    p = sub.add_parser('model', help='pack a GLB so that lessons can show it')
    p.add_argument('topic')
    p.add_argument('file')
    p = sub.add_parser('fold', help='a text to read at five levels of detail, made with TextFold')
    p.add_argument('topic')
    p.add_argument('name')
    p.add_argument('source', help='a link, an arXiv ID or DOI, or a file: Markdown, PDF, EPUB, Word, HTML')
    p.add_argument('--lang', help='translate it, only if they do not read its language')
    p = sub.add_parser('site', help='copy topics to a folder that can be published on the web')
    p.add_argument('topics', nargs='*')
    p.add_argument('--with-code', action='store_true', help='include topics that quote a repository')
    p.add_argument('--lang', default='es')
    p = sub.add_parser('blind', help='print the exercises without their answers')
    p.add_argument('lesson')
    p = sub.add_parser('record', help='store the results the learner pasted')
    p.add_argument('file', nargs='?', default='-')
    sub.add_parser('visuals', help='which kinds of visual have worked for this learner')
    p = sub.add_parser('grade', help='grade one card')
    p.add_argument('topic')
    p.add_argument('card')
    p.add_argument('grade', choices=GRADES)
    p.add_argument('--attempt', help='the ID printed with the answer that is waiting')
    p.add_argument('--answer', help='what you asked and what they said, for an attempt made in chat')
    p.add_argument('--at', help='when they said it, if it was not now: 2027-01-31T18:30')
    p.add_argument('--confidence', choices=CONFIDENCE, default='think')
    p.add_argument('--hints', type=int, default=0)
    p = sub.add_parser('same', help='keep the results of an exercise whose wording was corrected')
    p.add_argument('topic')
    p.add_argument('card')
    p = sub.add_parser('review', help='build a page with what is due, mixing topics')
    p.add_argument('topics', nargs='*')
    p.add_argument('--limit', type=int, default=20)
    p.add_argument('--lang', default='es')
    args = parser.parse_args(argv)
    try:
        root, run = Path(args.root).expanduser().resolve(), globals()[f'cmd_{args.command}']
        if args.command in ('record', 'grade', 'same'):
            with one_writer(root):
                return run(root, args) or 0
        return run(root, args) or 0
    except (Problem, KeyError, OSError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):  # Windows would use a code page that lacks many characters
        stream.reconfigure(encoding='utf-8')
    sys.exit(main())
