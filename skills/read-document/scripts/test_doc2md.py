#!/usr/bin/env python3
"""Tests for doc2md.py with generated sample files. Run: python3 test_doc2md.py"""
import hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, unittest, zipfile
from pathlib import Path

SCRIPT = Path(__file__).with_name('doc2md.py')
FILLER = [f'Line {n}: the lighthouse keeper wrote the weather in a blue notebook.' for n in range(12)]

os.environ['PATH'] += ''.join(f'{os.pathsep}{Path(home) / ".local/bin"}' for home in (Path.home(), os.environ.get('HERMES_HOME')) if home)


def pdf(path, pages):
    """pages: list of text lines (list of str) or JPEG bytes with (w, h)."""
    objs = ['<< /Type /Catalog /Pages 2 0 R >>', None, '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    kids = []
    for page in pages:
        if isinstance(page, tuple):
            data, w, h = page
            objs.append((f'<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB '
                         f'/BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>', data))
            res, body = f'<< /XObject << /I {len(objs)} 0 R >> >>', 'q 595 0 0 842 0 0 cm /I Do Q'
        else:
            res = '<< /Font << /F 3 0 R >> >>'
            body = 'BT /F 14 Tf 60 780 Td 20 TL ' + ' '.join(f'({line}) Tj T*' for line in page) + ' ET'
        objs.append((f'<< /Length {len(body)} >>', body.encode('latin-1')))
        objs.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources {res} /Contents {len(objs)} 0 R >>')
        kids.append(f'{len(objs)} 0 R')
    objs[1] = f'<< /Type /Pages /Count {len(kids)} /Kids [{" ".join(kids)}] >>'
    out, offsets = b'%PDF-1.4\n', []
    for n, obj in enumerate(objs, 1):
        offsets.append(len(out))
        head, stream = obj if isinstance(obj, tuple) else (obj, None)
        out += f'{n} 0 obj\n{head}\n'.encode()
        if stream is not None:
            out += b'stream\n' + stream + b'\nendstream\n'
        out += b'endobj\n'
    xref = len(out)
    out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode()
    out += b''.join(f'{o:010d} 00000 n \n'.encode() for o in offsets)
    out += f'trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    Path(path).write_bytes(out)


def scan(text_pdf, page, tmp):
    base = Path(tmp) / f'scan{page}'
    subprocess.run(['pdftoppm', '-jpeg', '-r', '200', '-f', str(page), '-l', str(page), '-singlefile',
                    text_pdf, base], check=True)
    data = base.with_suffix('.jpg').read_bytes()
    size = re.search(rb'\xff\xc0..\x08(..)(..)', data, re.S)
    h, w = (int.from_bytes(size[i], 'big') for i in (1, 2))
    return data, w, h


def docx(path, paragraphs):
    w = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument'
                   '.wordprocessingml.document.main+xml"/></Types>')
        z.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                   'officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr('word/document.xml', f'<w:document xmlns:w="{w}"><w:body>' + ''.join(
            f'<w:p><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs) + '</w:body></w:document>')


class Doc2mdTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.docs = self.tmp / 'docs'
        self.docs.mkdir()
        self.library = self.tmp / 'library'
        self.scratch = self.tmp / 'scratch'
        self.scratch.mkdir()
        self.env = {**os.environ, 'DOC_LIBRARY': str(self.library), 'TMPDIR': str(self.scratch),
                    'DOC_PRIVATE_DIR': str(self.tmp / 'ram')}

    def run_script(self, *args, code=0):
        result = subprocess.run([sys.executable, SCRIPT, *map(str, args)], env=self.env, capture_output=True, encoding='utf-8')
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def saved(self):
        return sorted(self.library.glob('*.md')) if self.library.exists() else []

    def fingerprint(self, path):
        stat = path.stat()
        return hashlib.sha256(path.read_bytes()).hexdigest(), stat.st_mtime_ns, stat.st_mode

    def test_text_pdf_is_saved_once_with_page_marks(self):
        source = self.docs / 'My Thesis (final).pdf'
        pdf(source, [FILLER, ['Chapter two'] + FILLER])
        before = self.fingerprint(source)
        out = self.run_script(source)
        [saved] = self.saved()
        self.assertRegex(saved.name, r'^my-thesis-final--[0-9a-f]{8}\.md$')
        self.assertIn(str(saved), out)
        self.assertIn('pages: 2', out)
        self.assertNotIn('lighthouse', out)
        text = saved.read_text('utf-8')
        self.assertIn(f'source: {json.dumps(str(source))}', text)
        self.assertLess(text.index('<!-- page 2 -->'), text.index('Chapter two'))
        stamp = saved.stat().st_mtime_ns
        self.assertIn('reused', self.run_script(source))
        self.assertEqual(saved.stat().st_mtime_ns, stamp)
        self.assertEqual(self.fingerprint(source), before)

    def test_scan_is_read_with_ocr_and_leaves_no_temporary_files(self):
        text = self.tmp / 'text.pdf'
        pdf(text, [FILLER, FILLER])
        source = self.docs / 'scan.pdf'
        pdf(source, [scan(text, 1, self.tmp), FILLER, []])
        before = self.fingerprint(source)
        out = self.run_script(source)
        body = self.saved()[0].read_text('utf-8')
        first = body.split('<!-- page 1 -->')[1].split('<!-- page 2 -->')[0]
        self.assertGreater(first.count('lighthouse keeper'), 9)
        self.assertRegex(out, r'OCR.*pages? 1\b')
        self.assertRegex(out, r'empty.*pages? 3\b')
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(self.fingerprint(source), before)

    def test_long_scan_asks_for_slow_first(self):
        source = self.docs / 'long.pdf'
        pdf(source, [[] for _ in range(41)])
        self.assertIn('--slow', self.run_script(source, code=3))
        self.assertEqual(self.saved(), [])
        self.assertIn('no text', self.run_script('--slow', source, code=1))

    @unittest.skipIf(os.name == 'nt', 'needs a shell script as tesseract, and SIGTERM')
    def test_unreadable_page_is_flagged_and_stopping_cleans_up(self):
        fake = self.tmp / 'bin'
        fake.mkdir()
        (fake / 'tesseract').write_text('#!/bin/sh\n[ "$1" = --list-langs ] && echo eng && exit\nexec sleep 30\n')
        (fake / 'tesseract').chmod(0o755)
        self.env['PATH'] = f'{fake}:{self.env["PATH"]}'
        source = self.docs / 'mixed.pdf'
        pdf(source, [FILLER] + [[]] * 30)
        process = subprocess.Popen([sys.executable, SCRIPT, source], env=self.env, stdout=subprocess.PIPE)
        time.sleep(2)
        process.terminate()
        started = time.time()
        process.communicate(timeout=20)
        self.assertLess(time.time() - started, 5)
        self.assertEqual(list(self.scratch.iterdir()), [])
        pdf(source, [FILLER, []])
        self.env['DOC_OCR_TIMEOUT'] = '1'
        self.assertRegex(self.run_script(source), r'OCR failed.*page 2\b')

    def test_office_files(self):
        docx(self.docs / 'notes.docx', ['Harbour report', 'The tide was high.'])
        if os.name == 'nt':   # uv leaves a launcher there, not a link
            tools = subprocess.run(['uv', 'tool', 'dir'], capture_output=True, encoding='utf-8', check=True).stdout.strip()
            python = Path(tools) / 'markitdown/Scripts/python.exe'
        else:
            python = Path(shutil.which('markitdown')).resolve().with_name('python')
        subprocess.run([python, '-c', '''
import sys, openpyxl, pptx
book = openpyxl.Workbook(); book.active.title = "Tides"; book.active.append(["day", "height"]); book.active.append([1, 42])
book.save(sys.argv[1] + "/tides.xlsx")
deck = pptx.Presentation()
for title in ("First slide", "Second slide"):
    deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = title
deck.save(sys.argv[1] + "/deck.pptx")
''', self.docs], check=True)
        before = {p: self.fingerprint(p) for p in self.docs.iterdir()}
        out = self.run_script(self.docs)
        text = {p.name.split('--')[0]: p.read_text('utf-8') for p in self.saved()}
        self.assertIn('The tide was high.', text['notes'])
        self.assertRegex(text['tides'], r'(?s)Tides.*\| 1 \| 42 \|')
        self.assertLess(text['deck'].index('<!-- page 2 -->'), text['deck'].index('Second slide'))
        self.assertIn('pages: 2', out)
        self.assertEqual(self.run_script(self.docs).count('reused'), 3)
        self.assertEqual({p: self.fingerprint(p) for p in self.docs.iterdir()}, before)

    def test_moved_file_is_recognised_and_changed_file_replaces_its_old_text(self):
        source = self.docs / 'a.pdf'
        pdf(source, [FILLER])
        self.run_script(source)
        moved = self.docs / 'b.pdf'
        source.rename(moved)
        self.assertIn('reused', self.run_script(moved))
        [saved] = self.saved()
        self.assertIn(f'source: {json.dumps(str(moved))}', saved.read_text('utf-8'))
        pdf(moved, [['Second edition'] + FILLER])
        self.run_script(moved)
        [saved] = self.saved()
        self.assertIn('Second edition', saved.read_text('utf-8'))

    def test_private_documents_never_reach_the_library(self):
        folder = self.docs / 'Private'
        folder.mkdir()
        source = folder / 'letter.pdf'
        pdf(source, [FILLER])
        out = self.run_script(source)
        self.assertEqual(self.saved(), [])
        [copy] = (self.tmp / 'ram').rglob('*.md')
        self.assertIn(str(copy), out)
        if os.name != 'nt':
            self.assertEqual(copy.stat().st_mode & 0o77, 0)
            self.assertEqual((self.tmp / 'ram').stat().st_mode & 0o77, 0)
        self.run_script('--clean')
        self.assertEqual(list((self.tmp / 'ram').rglob('*.md')), [])

    def test_sensitive_name_waits_for_a_decision(self):
        source = self.docs / 'Partida de nacimiento.pdf'
        pdf(source, [FILLER])
        self.assertIn('--private', self.run_script(source, code=3))
        self.assertEqual(self.saved(), [])
        self.run_script('--save', source)
        self.assertEqual(len(self.saved()), 1)
        self.run_script('--forget', source)
        self.assertEqual(self.saved(), [])
        self.assertTrue(source.exists())

    def test_failures_are_reported_and_do_not_stop_the_rest(self):
        (self.docs / 'broken.pdf').write_bytes(b'%PDF-1.4 nothing here')
        pdf(self.docs / 'good.pdf', [FILLER])
        out = self.run_script(self.docs, code=1)
        self.assertRegex(out, r'broken\.pdf\n  error: ')
        self.assertEqual(len(self.saved()), 1)
        self.assertIn('error', self.run_script(self.docs / 'missing.pdf', code=1))


if __name__ == '__main__':
    unittest.main()
