# ilandisco

A quiet, retro search page for Türkiye’s Official Gazette announcements.

**Keyword → Today / Last 3 days / Last 7 days / Last 15 days → Search.**

Results show a title, publication date, short preview and official source link. Search runs in the browser; there are no API keys or accounts for visitors.

## Architecture

- `rgagent/core.py`: rate-limited Python collector, PDF/OCR extraction and SQLite archive.
- `scripts/build_pages.py`: exports the last 15 days into a static search index.
- `scripts/pages_search.js`: Turkish-aware keyword matching in the browser.
- `.github/workflows/pages.yml`: publishes the available archive immediately, then refreshes today, scheduled for 09:17 Europe/Istanbul. Scheduled Actions may run later than the requested minute.

Scope: the normal daily issue’s **Çeşitli İlanlar** section. Supplementary issues and external university sites are outside the index. Failed downloads and incomplete days are disclosed beside the results. Matches are excerpts, not confirmation of eligibility, application deadlines or available positions.

PDF text comes from Poppler; scanned pages can use Tesseract with Turkish and English. The first publication includes one previously read official PDF as an explicitly incomplete archive. Original documents remain at their official source. The Pages build publishes only announcement search text and source metadata, not local filesystem paths or credentials.

## Checks

```bash
python3 -m unittest discover -s tests -q
node tests/test_pages.cjs
```

## Local development

Python 3.10+ and Poppler are sufficient for text PDFs. For scanned pages install Tesseract and the Turkish language pack.

```bash
python3 -m rgagent --data data sync --days 15 --ocr
python3 scripts/build_pages.py --data data --out site
python3 -m http.server 8765 --directory site
```

The local Python UI and CLI are also retained in `rgagent/web.py` and `rgagent/__main__.py`.
