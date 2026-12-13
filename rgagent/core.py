from __future__ import annotations

import contextlib
import hashlib
import html
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://www.resmigazete.gov.tr"
UA = "ResmiGazeteAgent/0.1"
SECTIONS = {"2": "Yargı ilanları", "3": "İhale ilanları", "4": "Çeşitli ilanlar"}
MONTHS = "ocak subat mart nisan mayis haziran temmuz agustos eylul ekim kasim aralik".split()


def today():
    return datetime.now(ZoneInfo("Europe/Istanbul")).date()


def now():
    return datetime.now(ZoneInfo("Europe/Istanbul")).isoformat(timespec="seconds")


def norm(s):
    s = s.replace("İ", "i").replace("I", "ı").lower().replace("ı", "i")
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def compact(s):
    return re.sub(r"\s+", " ", norm(s)).strip()


def dates(start, end):
    if start > end or (end - start).days > 365:
        raise ValueError("Tarih aralığı 1–366 gün olmalı.")
    while start <= end:
        yield start
        start += timedelta(days=1)


def canonical(url, base=BASE):
    """Unwrap official main.aspx links; restrict both requests and redirects."""
    u = urllib.parse.urlsplit(urllib.parse.urljoin(base, html.unescape(url)))
    if u.scheme not in ("https", "http") or u.hostname not in ("www.resmigazete.gov.tr", "resmigazete.gov.tr"):
        raise ValueError("Resmî Gazete dışındaki bağlantı izlenmez.")
    if u.username or u.password or u.port not in (None, 80, 443):
        raise ValueError("Geçersiz kaynak adresi.")
    if u.path.lower().endswith("main.aspx"):
        target = urllib.parse.parse_qs(u.query).get("main", [None])[0]
        if target:
            if urllib.parse.urlsplit(target).path.lower().endswith("main.aspx"):
                raise ValueError("İç içe yönlendirme.")
            return canonical(target)
    return urllib.parse.urlunsplit(("https", "www.resmigazete.gov.tr", u.path, u.query, ""))


class Page(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.links, self.parts, self.current, self.hidden = [], [], None, 0
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.hidden += 1
        if self.hidden:
            return
        if tag == "a":
            self.current = [dict(attrs).get("href", ""), []]
        if tag in ("p", "div", "tr", "br", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.hidden = max(0, self.hidden - 1)
        if tag == "a" and self.current:
            self.links.append((self.current[0], " ".join("".join(self.current[1]).split())))
            self.current = None

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)
            if self.current:
                self.current[1].append(data)

    @property
    def text(self):
        return "".join(self.parts).strip()


def decode(data):
    m = re.search(br"charset\s*=\s*[\"']?([\w-]+)", data[:4096], re.I)
    encodings = ([m[1].decode("ascii")] if m else []) + ["utf-8-sig", "cp1254"]
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (UnicodeError, LookupError):
            pass
    raise ValueError("HTML karakter kodlaması çözülemedi.")


def document_links(page, base, day, section):
    pattern = rf"/{day:%Y%m%d}-{section}-\d+\.(?:pdf|html?|htm)$"
    found = {}
    for href, title in page.links:
        try:
            url = canonical(href, base)
        except ValueError:
            continue
        if re.search(pattern, urllib.parse.urlsplit(url).path, re.I):
            found[url] = title or Path(urllib.parse.urlsplit(url).path).name
    return found


def main_url(day):
    return f"{BASE}/eskiler/{day:%Y/%m/%Y%m%d}.htm"


def section_links(page, day):
    found = {}
    for href, _ in page.links:
        try:
            url = canonical(href, main_url(day))
        except ValueError:
            continue
        m = re.search(rf"/ilanlar/eskiilanlar/{day:%Y/%m/%Y%m%d}-([234])\.htm$", url)
        if m:
            found[m[1]] = url
    return found


class SourceError(RuntimeError):
    pass


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, canonical(newurl, req.full_url))


class Fetcher:
    def __init__(self, delay=1.5, timeout=15, attempts=2):
        self.delay, self.timeout, self.attempts = delay, timeout, attempts
        self.last = 0
        self.robot = None
        self.opener = urllib.request.build_opener(SafeRedirect())

    def raw(self, url):
        url = canonical(url)
        for attempt in range(self.attempts):
            time.sleep(max(0, self.delay - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
                with self.opener.open(req, timeout=self.timeout) as response:
                    data = response.read(30 * 1024 * 1024 + 1)
                    if len(data) > 30 * 1024 * 1024:
                        raise SourceError("Belge 30 MB sınırını aşıyor; manuel inceleme gerekiyor.")
                    return data
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503, 504) or attempt == self.attempts - 1:
                    raise
                retry = e.headers.get("Retry-After", "")
                if retry.isdigit() and int(retry) > 60:
                    raise SourceError("Sunucu uzun bekleme istedi; daha sonra tekrar deneyin.") from e
                time.sleep(int(retry) if retry.isdigit() else 2 ** (attempt + 1))
            except (urllib.error.URLError, TimeoutError):
                if attempt == self.attempts - 1:
                    raise
                time.sleep(2 ** (attempt + 1))

    def check_robots(self):
        robot = urllib.robotparser.RobotFileParser()
        try:
            data = self.raw(BASE + "/robots.txt")
            if b"<html" in data[:1024].lower() or b"<!doctype" in data[:1024].lower():
                raise SourceError("robots.txt yerine HTML geldi; erişim kontrolü doğrulanamadı.")
            robot.parse(data.decode("utf-8", "replace").splitlines())
        except urllib.error.HTTPError as e:
            if e.code not in (404, 410):
                raise SourceError(f"robots.txt okunamadı: HTTP {e.code}") from e
            robot.parse([])
        self.robot = robot
        self.delay = max(self.delay, robot.crawl_delay(UA) or 0)
        rate = robot.request_rate(UA)
        if rate and rate.requests:
            self.delay = max(self.delay, rate.seconds / rate.requests)

    def get(self, url):
        if self.robot is None:
            self.check_robots()
        if not self.robot.can_fetch(UA, canonical(url)):
            raise SourceError("robots.txt bu adresin otomatik taranmasına izin vermiyor.")
        return self.raw(url)


class Store:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "raw").mkdir(exist_ok=True)
        self.db = sqlite3.connect(self.root / "archive.sqlite3", timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS scans (
          day TEXT, section TEXT, status TEXT, found INTEGER, readable INTEGER,
          error TEXT, checked_at TEXT, PRIMARY KEY(day,section));
        CREATE TABLE IF NOT EXISTS documents (
          url TEXT PRIMARY KEY, day TEXT, section TEXT, title TEXT, status TEXT,
          sha256 TEXT, raw_path TEXT, checked_at TEXT, error TEXT, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS pages (
          url TEXT, number INTEGER, text TEXT, method TEXT, status TEXT,
          PRIMARY KEY(url,number));
        CREATE INDEX IF NOT EXISTS documents_day ON documents(day);
        ''')
        self.db.commit()

    def close(self):
        self.db.close()

    def scan(self, day, section, status, found=0, readable=0, error=""):
        self.db.execute("INSERT OR REPLACE INTO scans VALUES (?,?,?,?,?,?,?)",
                        (str(day), section, status, found, readable, error, now()))
        self.db.commit()

    def save_raw(self, data, suffix):
        digest = hashlib.sha256(data).hexdigest()
        path = self.root / "raw" / (digest + suffix)
        if not path.exists():
            path.write_bytes(data)
        return digest, path

    def save_doc(self, url, day, section, title, data, ocr=False, force_ocr=False):
        is_pdf = data.lstrip().startswith(b"%PDF-")
        if url.lower().endswith(".pdf") and not is_pdf:
            raise SourceError("PDF adresinden PDF gelmedi; engelleme/hata sayfası olabilir.")
        digest, path = self.save_raw(data, ".pdf" if is_pdf else ".html")
        if is_pdf:
            pages = extract_pdf(path, ocr=ocr, force_ocr=force_ocr)
        else:
            text = Page(decode(data)).text
            if len(text.strip()) < 60:
                raise SourceError("HTML belge metni yetersiz.")
            pages = [{"text": text, "method": "html", "status": "ok"}]
        status = "ok" if pages and all(p["status"] == "ok" for p in pages) else "partial"
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?,?,?,?,?,1)",
                            (url, str(day), section, title, status, digest, str(path.relative_to(self.root)), now(), ""))
            self.db.execute("DELETE FROM pages WHERE url=?", (url,))
            for number, page in enumerate(pages, 1):
                self.db.execute("INSERT INTO pages VALUES (?,?,?,?,?)",
                                (url, number, page["text"], page["method"], page["status"]))
        return status

    def prune(self, before):
        """Delete every day earlier than `before`, plus raw files no longer referenced."""
        with self.db:
            self.db.execute("DELETE FROM pages WHERE url IN (SELECT url FROM documents WHERE day < ?)", (str(before),))
            removed = self.db.execute("DELETE FROM documents WHERE day < ?", (str(before),)).rowcount
            self.db.execute("DELETE FROM scans WHERE day < ?", (str(before),))
        keep = {row[0] for row in self.db.execute("SELECT raw_path FROM documents WHERE raw_path IS NOT NULL")}
        cutoff = time.time() - 2 * 86400  # day/index HTML pages are unreferenced; keep recent ones
        for path in (self.root / "raw").iterdir():
            if str(path.relative_to(self.root)) not in keep and path.stat().st_mtime < cutoff:
                path.unlink()
        self.db.execute("VACUUM")
        return removed

    def doc_error(self, url, day, section, title, error):
        # Old successfully extracted text is retained, but explicitly marked stale.
        with self.db:
            self.db.execute('''INSERT INTO documents
                (url,day,section,title,status,checked_at,error) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(url) DO UPDATE SET status='error', error=excluded.error,
                checked_at=excluded.checked_at, active=1''',
                (url, str(day), section, title, "error", now(), str(error)))


def extract_pdf(path, ocr=False, force_ocr=False):
    if shutil.which("pdftotext"):
        result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
                                capture_output=True, timeout=120, check=True)
        texts = result.stdout.decode("utf-8").split("\f")
        if texts and not texts[-1].strip():
            texts.pop()
    else:
        try:
            from pypdf import PdfReader
        except ImportError as e:
            raise SourceError("PDF okumak için: brew install poppler veya python3 -m pip install pypdf") from e
        texts = [p.extract_text(extraction_mode="layout") or "" for p in PdfReader(path).pages]
    if not texts:
        raise SourceError("PDF sayfaları çıkarılamadı.")
    result = []
    for number, text in enumerate(texts, 1):
        method, status = "pdf-text", "ok"
        weak = sum(c.isalpha() for c in text) < 70 or text.count("\ufffd") > 3
        if force_ocr or weak:
            status = "needs_ocr"
            if ocr or force_ocr:
                if not shutil.which("pdftoppm") or not shutil.which("tesseract"):
                    method = "ocr-unavailable"
                else:
                    try:
                        with tempfile.TemporaryDirectory() as tmp:
                            prefix = str(Path(tmp) / "page")
                            subprocess.run(["pdftoppm", "-f", str(number), "-l", str(number),
                                            "-scale-to", "2400", "-singlefile", "-png", str(path), prefix],
                                           capture_output=True, timeout=90, check=True)
                            out = subprocess.run(["tesseract", prefix + ".png", "stdout", "-l", "tur+eng"],
                                                 capture_output=True, timeout=90, check=True)
                            text = out.stdout.decode("utf-8")
                            method = "ocr-tur-eng"
                            status = "ok" if sum(c.isalpha() for c in text) >= 70 else "needs_review"
                    except (subprocess.SubprocessError, OSError):
                        method = "ocr-failed"
        result.append({"text": text, "method": method, "status": status})
    return result


def reusable(status, ocr=False):
    """A downloaded document is final unless it failed, or OCR could now fill weak pages."""
    return status == "ok" or (status == "partial" and not ocr)


def day_done(store, day, section, ocr=False):
    scan = store.db.execute("SELECT status,found FROM scans WHERE day=? AND section=?",
                            (str(day), section)).fetchone()
    if not scan or scan["status"] not in ("ok", "partial") or not scan["found"]:
        return False
    statuses = [r[0] for r in store.db.execute(
        "SELECT status FROM documents WHERE day=? AND section=? AND active=1", (str(day), section))]
    return len(statuses) == scan["found"] and all(reusable(s, ocr) for s in statuses)


def sync(store, start, end, scope="various", fetcher=None, ocr=False, force_ocr=False, progress=print, refresh=False):
    requested = ["4"] if scope == "various" else list(SECTIONS)
    client = fetcher or Fetcher()
    failures = 0
    # A site-wide access failure affects every day; do not repeat it 15 times.
    requested_days = list(dates(start, end))
    if isinstance(client, Fetcher):
        try:
            client.check_robots()
        except Exception as e:
            progress(f"Kaynağa erişilemiyor: {e}")
            for day in requested_days:
                for section in requested:
                    store.scan(day, section, "error", error=str(e))
            return len(requested_days)
    for day in requested_days:
        # A past day's issue never changes: once every document was downloaded, skip it.
        if not refresh and not force_ocr and day < today() and all(
                day_done(store, day, section, ocr) for section in requested):
            progress(f"{day}: zaten tamamlandı, atlanıyor.")
            continue
        progress(f"{day}: sayı ve ilan bağlantıları kontrol ediliyor…")
        try:
            raw = client.get(main_url(day))
            page = Page(decode(raw))
            if not re.search(rf"\b{day.day}\s+{MONTHS[day.month-1]}\s+{day.year}\b", compact(page.text)):
                raise SourceError("Günlük sayı başlığı/tarihi doğrulanamadı.")
            store.save_raw(raw, ".html")
            sections = section_links(page, day)
        except Exception as e:
            for section in requested:
                store.scan(day, section, "error", error=str(e))
            progress(f"{day}: erişilemedi — {e}")
            failures += 1
            continue
        for section in requested:
            found, readable = 0, 0
            try:
                if section not in sections:
                    raise SourceError("Bu bölümün bağlantısı sayı sayfasında bulunamadı; yok kabul edilmedi.")
                index_url = sections[section]
                raw = client.get(index_url)
                index = Page(decode(raw))
                if not re.search(rf"\b{day.day}\s+{MONTHS[day.month-1]}\s+{day.year}\b", compact(index.text)):
                    raise SourceError("İlan bölümünün tarihi doğrulanamadı.")
                store.save_raw(raw, ".html")
                links = document_links(index, index_url, day, section)
                found = len(links)
                if not links:
                    # No links could mean format changed or direct HTML notices. Never claim empty.
                    raise SourceError("İlan bağlantısı çıkarılamadı; boş gün veya biçim değişikliği olabilir.")
                store.scan(day, section, "running", found=found)
                with store.db:
                    store.db.execute("UPDATE documents SET active=0 WHERE day=? AND section=?", (str(day), section))
                for number, (url, title) in enumerate(links.items(), 1):
                    progress(f"{day} · {SECTIONS[section]} · {number}/{found}: {title}")
                    try:
                        old = store.db.execute("SELECT * FROM documents WHERE url=?", (url,)).fetchone()
                        # Published PDFs do not change: reuse any successful extraction.
                        if old and reusable(old["status"], ocr) and not refresh and not force_ocr:
                            with store.db:
                                store.db.execute("UPDATE documents SET active=1 WHERE url=?", (url,))
                            status = "ok"
                        else:
                            status = store.save_doc(url, day, section, title, client.get(url), ocr, force_ocr)
                        readable += status == "ok"
                    except Exception as e:
                        store.doc_error(url, day, section, title, e)
                        progress(f"Belge okunamadı: {e}")
                status = "ok" if readable == found else "partial"
                store.scan(day, section, status, found, readable,
                           "" if status == "ok" else "Bazı belgeler/sayfalar okunamadı; belge ayrıntılarını kontrol edin.")
                failures += status != "ok"
            except Exception as e:
                store.scan(day, section, "error", found, readable, str(e))
                progress(f"{day} · {SECTIONS[section]}: {e}")
                failures += 1
    return failures


TOPICS = {
    "mimarlık": [r"\bmimar\w*", r"\barchitecture\b"],
    "iç mimarlık": [r"\bic\s*mimar\w*", r"\binterior\s+architecture\b"],
    "peyzaj": [r"\bpeyzaj\w*", r"\blandscape\b"],
    "şehir planlama": [r"\bsehir\s+ve\s+bolge\s+plan\w*", r"\bsehir\s+plan\w*", r"\bkent\s+plan\w*"],
    "inşaat": [r"\binsaat\w*"],
}
HIRING = re.compile(r"ogretim\s+(?:uyesi|elemani|gorevlisi)|arastirma\s+gorevlisi|"
                    r"personel\s+alim|personel\s+alin|sozlesmeli\s+personel|"
                    r"kadro\w*|istihdam\s+edil|memur\s+alim")
ROLES = {"araştırma görevlisi": r"arastirma\s+gorevlisi", "öğretim görevlisi": r"ogretim\s+gorevlisi",
         "doktor öğretim üyesi": r"(?:doktor|dr\.?)\s*(?:ogretim\s+uyesi|ogr\.?\s*uyesi)",
         "profesör": r"profesor|prof\.", "doçent": r"docent|doc\."}


def parse_question(question, anchor=None):
    anchor = anchor or today()
    q = compact(question)
    end, days = anchor, 10
    explicit = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", q)
    if explicit:
        if len(explicit) > 2:
            raise ValueError("En fazla iki ISO tarih kullan: 2026-12-04 2026-12-13.")
        start = date.fromisoformat(explicit[0])
        end = date.fromisoformat(explicit[-1])
    else:
        m = re.search(r"son\s+(\d+)\s*gun", q)
        if m:
            days = int(m[1])
        elif "bugun" in q:
            days = 1
        elif re.search(r"\bdun\b", q):
            end, days = anchor - timedelta(days=1), 1
        elif "son hafta" in q or "son bir hafta" in q:
            days = 7
        elif "son ay" in q or "son bir ay" in q:
            days = 30
        elif re.search(r"son\s+\w+\s*gun|gecen|bu hafta|bu ay", q):
            raise ValueError("Tarihi 'son 10 gün', 'bugün', 'dün' veya YYYY-AA-GG biçiminde yaz.")
        if not 1 <= days <= 366:
            raise ValueError("Gün sayısı 1–366 arasında olmalı.")
        start = end - timedelta(days=days - 1)
    list(dates(start, end))
    if end > anchor:
        raise ValueError("Gelecek tarihlerde yayımlanmış ilan aranamaz.")
    topic = next((t for t in ("iç mimarlık", "peyzaj", "şehir planlama", "inşaat", "mimarlık")
                  if any(re.search(p, q) for p in TOPICS[t])), None)
    roles = [r for r in ROLES if norm(r) in q]
    job = bool(re.search(r"kadro|alim|alin|personel|akademik|gorevlisi|ogretim|profesor|docent", q))
    terms = re.findall(r'["“]([^"”]+)["”]', question)
    if not topic and not terms and not job and not re.search(r"ilan|rapor", q):
        raise ValueError('Alanı belirt veya aranacak ifadeyi tırnak içine al. Örnek: son 10 günde "restorasyon" ilanları')
    return {"start": start.isoformat(), "end": end.isoformat(), "topic": topic,
            "job": job, "roles": roles, "terms": terms, "question": question,
            "interpretation": "Tırnak içindeki ifadeler ek filtredir. Tarih belirtilmezse bugün dahil son 10 gün. Konum/üniversite filtresini tırnak içinde yaz."}


def keyword_query(keyword, days=7, anchor=None):
    """Literal keyword search; no inferred topic, hiring intent or hidden filters."""
    if not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 200:
        raise ValueError("Bir keyword yaz (en fazla 200 karakter).")
    if type(days) is not int or days not in (1, 3, 5, 7, 15):
        raise ValueError("Today, Last 3 days, Last 7 days veya Last 15 days seç.")
    terms = re.findall(r"\w+", keyword, re.UNICODE)
    if not terms:
        raise ValueError("Aranacak bir kelime yaz.")
    end = anchor or today()
    return {"start": (end - timedelta(days=days - 1)).isoformat(), "end": end.isoformat(),
            "topic": None, "job": False, "roles": [], "terms": terms,
            "question": keyword.strip(), "keyword": keyword.strip(),
            "interpretation": "Kelimeler başlık ve sayfa metninde birlikte aranır."}


def search(store, query, scope="various"):
    sections = ["4"] if scope == "various" else list(SECTIONS)
    rows = store.db.execute('''SELECT d.*,p.number,p.text,p.method,p.status AS page_status
        FROM documents d JOIN pages p USING(url)
        WHERE d.day BETWEEN ? AND ? AND d.active=1 ORDER BY d.day DESC,d.url,p.number''',
        (query["start"], query["end"])).fetchall()
    hits = []
    topic_re = re.compile("|".join(TOPICS[query["topic"]])) if query["topic"] else None
    for row in rows:
        if row["section"] not in sections:
            continue
        text = row["text"]
        n = norm(text)
        # Do not merge qualifications across separate PDF documents or pages.
        if query["terms"] and not all(compact(t) in compact(row["title"] + " " + text) for t in query["terms"]):
            continue
        if query["roles"] and not any(re.search(ROLES[r], n) for r in query["roles"]):
            continue
        if query["job"] and not HIRING.search(compact(text)):
            continue
        matches = list(topic_re.finditer(n)) if topic_re else []
        if topic_re and not matches:
            continue
        # This is evidence retrieval, not an automatic eligibility or table-row decision.
        position = matches[0].start() if matches else (HIRING.search(n).start() if HIRING.search(n) else 0)
        if query.get("keyword"):
            # Preserve original character offsets while locating case/accent-insensitive hits.
            candidates = [re.search(re.escape(norm(term)), n) for term in query["terms"]]
            position = min((m.start() for m in candidates if m), default=0)
        # NFKD can shift indices slightly; include wide context around the match.
        before = 90 if query.get("keyword") else 250
        snippet = text[max(0, position - before):position + 900].strip()
        hits.append({"date": row["day"], "title": row["title"], "url": row["url"],
                     "page": row["number"], "source": row["url"] + f'#page={row["number"]}',
                     "snippet": snippet, "method": row["method"],
                     "status": "aday eşleşme — ilgili kadro satırını kontrol et" if query["job"] else "metin eşleşmesi",
                     "document_status": row["status"], "page_status": row["page_status"]})
    coverage = []
    for day in dates(date.fromisoformat(query["start"]), date.fromisoformat(query["end"])):
        for section in sections:
            row = store.db.execute("SELECT * FROM scans WHERE day=? AND section=?", (str(day), section)).fetchone()
            coverage.append(dict(row) if row else {"day": str(day), "section": section, "status": "not_scanned", "found": 0, "readable": 0, "error": "Henüz taranmadı", "checked_at": ""})
    incomplete = sum(c["status"] != "ok" for c in coverage)
    unique = len({h["url"] for h in hits})
    if hits:
        answer = f"{unique} belgede {len(hits)} sayfa eşleşmesi bulundu."
        if query["job"]:
            answer += " Bunlar kadro adayıdır; alan, unvan ve özel şartların aynı satıra ait olduğunu PDF'den doğrula."
    elif incomplete:
        answer = "Okunabilen belgelerde eşleşme bulunamadı; tarama eksik olduğu için 'ilan yok' denemez."
    else:
        answer = "Taranan kapsamda ve kullanılan arama terimleriyle eşleşme bulunamadı."
    if incomplete and hits:
        answer += f" Ayrıca {incomplete} gün/bölüm taraması eksik."
    return {"query": query, "scope": scope, "answer": answer, "hits": hits, "coverage": coverage,
            "incomplete": incomplete, "created_at": now(),
            "limitations": "Normal günlük sayının seçili ilan bölümleri. Mükerrer sayılar ve diğer kurum siteleri kapsam dışı. Tablo satırları, son başvuru tarihi ve kişisel uygunluk otomatik doğrulanmaz. OCR/metin çıkarımı eksik kalabilir."}


def markdown(result):
    q = result["query"]
    lines = ["# Resmî Gazete ilan raporu", "", f"**Soru:** {q['question']}", "",
             f"**Yayın tarihi aralığı:** {q['start']} – {q['end']} (iki uç dahil)",
             f"**Oluşturulma:** {result['created_at']}", "", result["answer"], "",
             f"**Kapsam:** {result['limitations']}", "", "## Eşleşmeler", ""]
    for h in result["hits"]:
        lines.extend([f"### {h['date']} · {h['title']}", "", f"{h['status']} · Sayfa {h['page']} · {h['method']}",
                      f"Belge/sayfa durumu: {h['document_status']}/{h['page_status']}", "",
                      "```text", h["snippet"].replace("```", "'''"), "```", "",
                      f"[Resmî ilan PDF/HTML]({h['source']})", ""])
    lines.extend(["## Gün gün tarama durumu", "", "| Tarih | Bölüm | Durum | Belge | Tam okunan | Son kontrol |", "|---|---|---|---:|---:|---|"])
    for c in result["coverage"]:
        lines.append(f"| {c['day']} | {SECTIONS[c['section']]} | {c['status']} | {c['found']} | {c['readable']} | {c['checked_at']} |")
    errors = [c for c in result["coverage"] if c["error"]]
    if errors:
        lines += ["", "### Eksikler", ""]
        lines += [f"- {c['day']} · {SECTIONS[c['section']]}: {c['error']}" for c in errors]
    lines += ["", "Durumlar: ok = bulunan belgeler okundu; partial = kısmen; error = erişim/işleme hatası; not_scanned = taranmadı.",
              "Bir PDF birden çok ilan içerebilir. Belge ve sayfa sayıları kadro sayısı değildir.", ""]
    return "\n".join(lines)


def save_report(store, result):
    directory = store.root / "reports"
    directory.mkdir(exist_ok=True)
    token = hashlib.sha256(json.dumps(result["query"], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:8]
    stem = f"rapor_{result['query']['start']}_{result['query']['end']}_{token}"
    for suffix, content in ((".md", markdown(result)), (".json", json.dumps(result, ensure_ascii=False, indent=2))):
        target = directory / (stem + suffix)
        temporary = target.with_suffix(suffix + ".tmp")
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(target)
    return directory / (stem + ".md")


@contextlib.contextmanager
def sync_lock(root):
    """Prevent two local processes from interleaving scan state."""
    import fcntl
    Path(root).mkdir(parents=True, exist_ok=True)
    with (Path(root) / "sync.lock").open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise SourceError("Başka bir tarama çalışıyor.") from e
        try:
            yield
        finally:
            fcntl.flock(file, fcntl.LOCK_UN)
