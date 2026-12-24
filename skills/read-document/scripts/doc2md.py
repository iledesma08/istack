#!/usr/bin/env python3
"""Convert PDF, DOCX, PPTX and XLSX files to Markdown, once, and print where the text is.

Exit status: 0 done, 1 a file failed, 3 a file needs a decision (the output names the flag).
"""
import argparse, csv, hashlib, io, json, os, re, shutil, signal, subprocess, sys, tempfile, textwrap, time, unicodedata, zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

LIBRARY = Path(os.environ.get('DOC_LIBRARY') or '~/Documents/markdown-library').expanduser()
LANGUAGES = os.environ.get('DOC_LANGS', 'spa+eng')
OFFICE = {'.docx', '.pptx', '.xlsx'}
PRIVATE_FOLDERS = {'private', 'privado', 'privada', 'privados', 'privadas'}
SENSITIVE = re.compile(
    r'\b(dni|cuil|pasaporte|passport|cedula|(partida|acta|certificado) de (nacimiento|matrimonio|defuncion)|'
    r'(birth|marriage|death) certificate|medic[ao]s?|medical|historia clinica|receta|diagnosis|diagnostico medico|'
    r'banco|bancari[ao]s?|bank|payslip|recibo de sueldo|nomina|password|contrasenas?)\b')
SLOW_PAGES = 40       # OCR of more pages than this can outlast an agent's command timeout
SPARSE, STAMP = 50, 250   # characters: almost no text; possibly just a header stamped on a scan
LOW_CONFIDENCE = 75
OCR_TIMEOUT = float(os.environ.get('DOC_OCR_TIMEOUT', 120))   # seconds for one page; noise can keep tesseract busy
RUNNING = set()
# Agents started as services often lack these folders in PATH.
os.environ['PATH'] += ''.join(f'{os.pathsep}{Path(home) / ".local/bin"}' for home in (Path.home(), os.environ.get('HERMES_HOME')) if home)
MATH = re.compile(r'[∂∇∫∬∮∑∏√∞≈≠≤≥±∈∀∃⊗⊕α-ωΓΔΘΛΞΠΣΦΨΩ\U0001D400-\U0001D7FF\ue000-\uf8ff]')


class Problem(Exception):
    """This file cannot be converted."""


class Decision(Exception):
    """Someone has to choose before this file is converted."""


def run(*command):
    try:
        process = subprocess.Popen([str(c) for c in command], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   encoding='utf-8', errors='replace',
                                   env={**os.environ, 'OMP_THREAD_LIMIT': '1', 'PYTHONUTF8': '1'})
    except FileNotFoundError:
        raise Problem(f'{command[0]} is not installed. install_tools.sh, next to this script, installs it without root') from None
    RUNNING.add(process)
    try:
        output, errors = process.communicate(timeout=OCR_TIMEOUT if command[0] == 'tesseract' else None)
    except subprocess.TimeoutExpired:
        raise Problem(f'{command[0]} took too long') from None
    finally:
        RUNNING.discard(process)
        if process.poll() is None:
            process.kill()
            process.wait()
    if process.returncode:
        lines = errors.strip().splitlines() or ['no message']
        raise Problem(f'{command[0]} failed: {lines[-1][:200]}')
    return output


def stop(*_):
    """End now, letting the temporary folders be removed."""
    for process in list(RUNNING):
        process.kill()
    sys.exit(143)


def plain(text):
    text = unicodedata.normalize('NFKD', text)
    return re.sub(r'[\W_]+', ' ', ''.join(c for c in text if not unicodedata.combining(c)).lower()).strip()


def ranges(numbers):
    parts, numbers = [], sorted(numbers)
    for n in numbers:
        if parts and parts[-1][1] == n - 1:
            parts[-1][1] = n
        else:
            parts.append([n, n])
    shown = ', '.join(f'{a}' if a == b else f'{a}-{b}' for a, b in parts[:12])
    more = f' and more ({len(numbers)} in total)' if len(parts) > 12 else ''
    return f'page{"s" if len(numbers) > 1 else ""} {shown}{more}'


def size(text):
    return len(re.sub(r'\s', '', text))


def garbled(text):
    bad = len(re.findall(r'[\ufffd\x00-\x08\x0e-\x1f\ue000-\uf8ff]|\(cid:\d+\)', text))
    return bad > 0.1 * max(size(text), 1)


def tidy(text):
    text = '\n'.join(line.rstrip() for line in text.replace('\r', '').split('\n'))
    return re.sub(r'\n{3,}', '\n\n', textwrap.dedent(text)).strip('\n')


def ocr_page(source, number, languages, tmp):
    base = tmp / f'p{number}'
    image = base.with_suffix('.pgm')
    # A fixed pixel size (A4 at 300 dpi) keeps memory flat for posters and odd page sizes.
    run('pdftoppm', '-gray', '-scale-to', '3500', '-f', number, '-l', number, '-singlefile', source, base)
    try:
        run('tesseract', image, base, '-l', languages, '--psm', '1', '-c', 'preserve_interword_spaces=1', 'txt', 'tsv')
        text = base.with_suffix('.txt').read_text('utf-8', errors='replace').replace('\f', '')
        rows = csv.DictReader(io.StringIO(base.with_suffix('.tsv').read_text('utf-8', errors='replace')),
                              delimiter='\t', quoting=csv.QUOTE_NONE)
        scores = [float(r['conf']) for r in rows if (r['text'] or '').strip() and float(r['conf']) >= 0]
    except Problem:
        return '', None
    finally:
        for made in tmp.glob(f'p{number}.*'):
            made.unlink()
    return text, sum(scores) / len(scores) if scores else 0


def convert_pdf(source, slow, tmp):
    info = run('pdfinfo', source)
    count = int(re.search(r'^Pages:\s+(\d+)', info, re.M)[1])
    pages = run('pdftotext', '-layout', '-enc', 'UTF-8', source, '-').split('\f')
    pages = (pages + [''] * count)[:count]
    todo = {n for n, text in enumerate(pages, 1) if size(text) < SPARSE or garbled(text)}
    if any(SPARSE <= size(text) < STAMP for text in pages):
        for row in run('pdfimages', '-list', source).splitlines()[2:]:
            cell = row.split()
            if size(pages[int(cell[0]) - 1]) < STAMP and int(cell[3]) * int(cell[4]) > 1_000_000:
                todo.add(int(cell[0]))
    if len(todo) > SLOW_PAGES and not slow:
        raise Decision(f'{len(todo)} of {count} pages need OCR, which can take minutes. '
                       'Run again with --slow, in the background')
    notes, warnings, read, weak, failed = {}, [], [], [], []
    if todo:
        installed = set(run('tesseract', '--list-langs').split())
        languages = '+'.join(x for x in LANGUAGES.split('+') if x in installed) or 'eng'
        if languages != LANGUAGES:
            warnings.append(f'OCR ran with {languages}; {LANGUAGES} is not fully installed')
        pool = ThreadPoolExecutor(os.cpu_count() or 2)
        try:
            for n, text, confidence in pool.map(lambda n: (n, *ocr_page(source, n, languages, tmp)), sorted(todo)):
                if confidence is None:
                    failed.append(n)
                    notes[n] = 'OCR failed here, look at the original'
                elif size(text) > size(pages[n - 1]) or garbled(pages[n - 1]):
                    pages[n - 1] = text
                    read.append(n)
                    if confidence < LOW_CONFIDENCE:
                        weak.append(n)
                        notes[n] = 'OCR is unreliable here, look at the original'
        finally:
            pool.shutdown(cancel_futures=True)
    if not any(size(p) for p in pages):
        raise Problem('no text found, not even with OCR. Look at the original')
    if read:
        warnings.append(f'read with OCR: {ranges(read)}')
    if weak:
        warnings.append(f'OCR unreliable (handwriting or bad scan), look at the original: {ranges(weak)}')
    if failed:
        warnings.append(f'OCR failed, look at the original: {ranges(failed)}')
    empty = [n for n, p in enumerate(pages, 1) if not size(p) and n not in failed]
    if empty:
        warnings.append(f'empty: {ranges(empty)}')
    math = [n for n, p in enumerate(pages, 1) if n not in weak and len(MATH.findall(p)) >= 5]
    if math:
        warnings.append(f'equations probably damaged, look at the original: {ranges(math)}')
        notes.update(dict.fromkeys(math, 'equations probably damaged, look at the original'))
    body = '\n\n'.join(f'<!-- page {n} -->' + (f'\n<!-- {notes[n]} -->' if n in notes else '') + f'\n{tidy(p)}'
                       for n, p in enumerate(pages, 1))
    used = 'pdftotext' if len(read) < count else ''
    return body, count, ' + '.join(filter(None, [used, read and 'tesseract'])), warnings


def convert_office(source, tmp):
    body = tidy(run('markitdown', source))
    if not size(re.sub(r'<!--.*?-->|!\[.*?\]\(.*?\)|^#.*$', '', body, flags=re.M)) and not re.search(r'^#+ \S', body, re.M):
        raise Problem('no text found. Look at the original')
    warnings, kind = [], source.suffix.lower()
    with zipfile.ZipFile(source) as z:
        names = z.namelist()
        app = z.read('docProps/app.xml').decode(errors='replace') if 'docProps/app.xml' in names else ''
    if kind == '.pptx':
        body, count = re.subn(r'<!-- Slide number: (\d+) -->', r'<!-- page \1 -->', body)
    elif kind == '.xlsx':
        count = sum(bool(re.fullmatch(r'xl/worksheets/[^/]+\.xml', n)) for n in names)
        warnings.append('pages counts sheets; each sheet is a ## heading')
    else:
        found = re.search(r'<Pages>(\d+)</Pages>', app)
        count = int(found[1]) if found else 'unknown'
        warnings.append('Word files have no page marks; search by heading or text')
    images = sum('/media/' in n for n in names)
    if images:
        warnings.append(f'{images} image(s) in the original are not in the text')
    return body, count, 'markitdown', warnings


def header(path):
    """The fields at the top of a library file, or {} if it is not one."""
    fields = {}
    with open(path, encoding='utf-8', errors='replace') as f:
        if f.readline() != '---\n':
            return {}
        for line in f:
            if line == '---\n':
                return fields
            key, _, value = line.partition(': ')
            try:
                fields[key] = json.loads(value)
            except ValueError:
                return {}
    return {}


def write(path, fields, body):
    text = '---\n' + ''.join(f'{k}: {json.dumps(v, ensure_ascii=False)}\n' for k, v in fields.items()) + '---\n\n' + body
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, partial = tempfile.mkstemp(dir=path.parent, prefix='.partial-')
    try:
        with open(handle, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(partial, path)
    except BaseException:
        os.unlink(partial)
        raise


def saved_copy(digest):
    for path in LIBRARY.glob(f'*--{digest[:8]}*.md'):
        fields = header(path)
        if fields.get('sha256') == digest:
            return path, fields
    return None, None


def private_dir():
    chosen = os.environ.get('DOC_PRIVATE_DIR')
    if os.name == 'nt':   # no folder in memory; the user's temporary folder is closed to other users
        path = Path(chosen or f'{tempfile.gettempdir()}/doc2md-private')
        path.mkdir(exist_ok=True)
        return path
    if not chosen:
        memory = [os.environ.get('XDG_RUNTIME_DIR'), f'/run/user/{os.getuid()}', '/dev/shm', tempfile.gettempdir()]
        base = next(d for d in memory if d and os.access(d, os.W_OK))
        chosen = f'{base}/doc2md-private-{os.getuid()}'
    path = Path(chosen)
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.getuid():
        raise Problem(f'{path} belongs to someone else')
    path.chmod(0o700)
    return path


def clean_private(older_than=0):
    for path in private_dir().iterdir():
        if time.time() - path.lstat().st_mtime >= older_than:
            shutil.rmtree(path) if path.is_dir() else path.unlink()


def convert(source, options):
    if not source.is_file():
        raise Problem('no such file')
    kind = source.suffix.lower()
    if kind != '.pdf' and kind not in OFFICE:
        raise Problem(f'{kind or "this type"} is not supported. For .doc, .ppt, .xls or OpenDocument, make a temporary '
                      'copy in a new format with `soffice --headless --convert-to`')
    parts = [plain(p) for p in source.parts]
    private = options.private or any(p in PRIVATE_FOLDERS for p in parts[:-1])
    if not private and not options.save and any(SENSITIVE.search(p) for p in parts):
        raise Decision('the name suggests a sensitive document. Ask the user, then use --private (nothing is saved) or --save')
    with open(source, 'rb') as f:
        digest = hashlib.sha256()
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    digest = digest.hexdigest()

    if not private and not options.force:
        path, fields = saved_copy(digest)
        if path:
            if fields['source'] != str(source) and not Path(fields['source']).exists():
                body = path.read_text(encoding='utf-8').split('---\n', 2)[2].removeprefix('\n')
                fields['source'] = str(source)
                write(path, fields, body)
            return path, fields, 'reused'

    with tempfile.TemporaryDirectory(prefix='doc2md-', dir=private_dir() if private else None) as tmp:
        if kind == '.pdf':
            body, count, used, warnings = convert_pdf(source, options.slow, Path(tmp))
        else:
            body, count, used, warnings = convert_office(source, Path(tmp))
    fields = {'source': str(source), 'sha256': digest, 'converted': date.today().isoformat(), 'tool': used,
              'pages': count, 'warnings': warnings}
    slug = plain(source.stem).replace(' ', '-')[:80].strip('-') or 'document'
    path = (private_dir() if private else LIBRARY) / f'{slug}--{digest[:8]}.md'
    if path.exists() and header(path).get('sha256') != digest:
        path = path.with_name(f'{slug}--{digest}.md')
    write(path, fields, body + '\n')
    if private:
        return path, fields, 'private copy, not saved. Run with --clean when you finish'
    for old in LIBRARY.glob('*.md'):
        if old != path and header(old).get('source') == str(source):
            old.unlink()
    return path, fields, 'new'


def forget(source):
    path = saved_copy(hashlib.sha256(source.read_bytes()).hexdigest())[0] if source.is_file() else None
    found = [path] if path else [p for p in LIBRARY.glob('*.md') if header(p).get('source') == str(source)]
    for path in found:
        path.unlink()
        print(f'{path}\n  removed from the library; the original was not touched')
    if not found:
        print(f'{source}\n  not in the library')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('paths', nargs='*', type=Path, help='files, or folders to search for documents')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--private', action='store_true', help='sensitive: keep the text in memory, not in the library')
    mode.add_argument('--save', action='store_true', help='save it even though the name looks sensitive')
    mode.add_argument('--forget', action='store_true', help='remove the Markdown of these files from the library')
    parser.add_argument('--slow', action='store_true', help=f'allow OCR of more than {SLOW_PAGES} pages')
    parser.add_argument('--force', action='store_true', help='convert again')
    parser.add_argument('--clean', action='store_true', help='delete the private copies')
    options = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):   # Windows would use a code page that lacks many characters
        stream.reconfigure(encoding='utf-8')
    if not options.paths and not options.clean:
        parser.error('give at least one file or folder')
    signal.signal(signal.SIGTERM, stop)
    clean_private(0 if options.clean else 24 * 3600)

    status = 0
    for given in options.paths:
        given = Path(os.path.abspath(given.expanduser()))
        if options.forget:
            forget(given)
            continue
        files = sorted(p for p in given.rglob('*') if p.suffix.lower() in OFFICE | {'.pdf'} and p.is_file()
                       and not p.name.startswith(('~$', '.'))) if given.is_dir() else [given]
        if not files:
            print(f'{given}\n  no documents in this folder')
        for source in files:
            try:
                path, fields, state = convert(source, options)
                print(f'{path}\n  pages: {fields["pages"]} | {state}')
                if given.is_dir():
                    print(f'  source: {source}')
                for warning in fields['warnings']:
                    print(f'  warning: {warning}')
            except Decision as decision:
                print(f'{source}\n  decision needed: {decision}')
                status = status or 3
            except (Problem, OSError, zipfile.BadZipFile) as error:
                print(f'{source}\n  error: {error}')
                status = 1
            sys.stdout.flush()
    return status


if __name__ == '__main__':
    sys.exit(main())
