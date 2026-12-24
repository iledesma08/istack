# read-document

A skill that lets a coding agent read long PDF, Word, PowerPoint and Excel files without loading them whole. A script converts each file to Markdown once, and the agent searches that text and opens only the pages it needs.

- **It picks the tool.** `pdftotext` for PDFs with text, Tesseract OCR for scanned pages, and [MarkItDown](https://github.com/microsoft/markitdown) for Office files. Everything runs on your machine.
- **It keeps page numbers.** `<!-- page 412 -->` in the Markdown is page 412 of the PDF, or slide 412. Word files have no page marks, and Excel files get a heading per sheet.
- **It says what to distrust.** It names the pages with doubtful OCR, probably damaged equations or no text, so the agent looks at the original.
- **It skips the conversion when it isn't worth it.** For a PDF of one to three pages, or a page you name, the agent reads the text or looks at the page directly.
- **It converts once.** The Markdown stays in `~/Documents/markdown-library/`, and is reused even if you move or rename the file.
- **It asks about sensitive documents.** If a name suggests an ID, medical or bank document, it stops until you choose. It judges by the file and folder names, not the content. With `--private` the text stays out of the library.

Your original files are never changed.

## Install

```sh
npx skills add iledesma08/istack --skill read-document
```

Or copy the folder `skills/read-document` from `iledesma08/istack` into your agent's skills folder (`~/.claude/skills/` for Claude Code).

Then install the tools it uses. On Debian or Ubuntu, with [uv](https://docs.astral.sh/uv/):

```sh
sudo apt install poppler-utils tesseract-ocr tesseract-ocr-spa
uv tool install 'markitdown[pdf,pptx,docx,xlsx]'
```

On Windows, with [uv](https://docs.astral.sh/uv/):

```powershell
winget install oschwartz10612.Poppler
winget install UB-Mannheim.TesseractOCR
uv tool install 'markitdown[pdf,pptx,docx,xlsx]'
```

Then add the Tesseract folder to `PATH`, and save [`spa.traineddata`](https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/spa.traineddata) in its `tessdata` folder to read Spanish.

Without root, for example in a container, run [`scripts/install_tools.sh`](scripts/install_tools.sh). It needs `curl` and `uv`.

It also needs Python 3.9 or newer. It has been used on Linux (x86-64 and ARM64) and Windows 11.

## Use

Ask in your own words, for example "what does this manual say about the maximum pressure?". You can also run the script yourself:

```sh
python3 scripts/doc2md.py report.pdf ~/course-notes/
```

| Option | Effect |
| --- | --- |
| `--slow` | Allow OCR of more than 40 pages |
| `--private` | Keep the text out of the library; `--clean` deletes it, and later runs delete it after 24 hours |
| `--save` | Save it even though the name looks sensitive |
| `--force` | Convert again |
| `--forget FILE` | Remove that file's Markdown from the library |

| Variable | Default |
| --- | --- |
| `DOC_LIBRARY` | `~/Documents/markdown-library` |
| `DOC_LANGS` | `spa+eng`, the [Tesseract languages](https://tesseract-ocr.github.io/tessdoc/Data-Files-in-different-versions.html) for OCR |
| `DOC_OCR_TIMEOUT` | `120` seconds per page |
| `DOC_PRIVATE_DIR` | A folder in memory when the system has one |

## Limits

OCR can misread figures, and complex tables and equations often lose their layout. The skill tells the agent to check those against the original page.

## Tests

```sh
python3 scripts/test_doc2md.py
```

They generate their own sample files.

## License

[MIT](../../LICENSE)
