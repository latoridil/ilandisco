from __future__ import annotations

import json
import secrets
import threading
import urllib.parse
import webbrowser
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .core import Store, keyword_query, now, parse_question, save_report, search, sync, sync_lock

HTML = Path(__file__).with_name("index.html").read_text(encoding="utf-8")


def serve(root, port=8765, open_browser=False):
    root = Path(root).resolve()
    token = secrets.token_urlsafe(32)
    job = {"running": False, "lines": [], "result": None, "error": ""}
    mutex = threading.Lock()

    def query_result(question, scope, query=None):
        store = Store(root)
        try:
            result = search(store, query or parse_question(question), scope)
            if not query or not query.get("keyword"):
                result["report"] = save_report(store, result).name
            return result
        finally:
            store.close()

    def worker(mode, body):
        def progress(line):
            with mutex:
                job["lines"] = (job["lines"] + [line])[-100:]
        try:
            if mode == "keyword":
                store = Store(root)
                try:
                    with sync_lock(root):
                        for day_string in body["refresh_days"]:
                            day = date.fromisoformat(day_string)
                            sync(store, day, day, "various", ocr=True, progress=progress)
                finally:
                    store.close()
            elif mode == "daily":
                from .__main__ import daily
                q = parse_question(body["question"])
                # Daily button creates reports for precisely the interpreted date range.
                store = Store(root)
                try:
                    with sync_lock(root):
                        sync(store, date.fromisoformat(q["start"]), date.fromisoformat(q["end"]),
                             body["scope"], ocr=body["ocr"], progress=progress)
                    from .core import dates
                    for day in dates(date.fromisoformat(q["start"]), date.fromisoformat(q["end"])):
                        daily_q = parse_question(f"{day} ilan raporu")
                        save_report(store, search(store, daily_q, body["scope"]))
                    progress("Gün gün Markdown ve JSON raporları kaydedildi.")
                finally:
                    store.close()
            else:
                q = parse_question(body["question"])
                store = Store(root)
                try:
                    with sync_lock(root):
                        sync(store, date.fromisoformat(q["start"]), date.fromisoformat(q["end"]),
                             body["scope"], ocr=body["ocr"], progress=progress)
                finally:
                    store.close()
            result = query_result(body["question"], body["scope"], body.get("query"))
            with mutex:
                job["result"] = result
        except Exception as e:
            with mutex:
                job["error"] = str(e)
        finally:
            with mutex:
                job["running"] = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, content, kind="application/json; charset=utf-8", filename=None):
            if not isinstance(content, bytes):
                content = (json.dumps(content, ensure_ascii=False) if not isinstance(content, str) else content).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(content)

        def local_host(self):
            return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def authenticated(self):
            return self.local_host() and secrets.compare_digest(self.headers.get("X-Agent-Token", ""), token)

        def do_GET(self):
            if not self.local_host():
                self.respond(403, {"error": "Yerel erişim gerekli"})
                return
            path = urllib.parse.urlsplit(self.path)
            if path.path == "/":
                self.respond(200, HTML.replace("__TOKEN__", token), "text/html; charset=utf-8")
            elif path.path == "/job" and self.authenticated():
                with mutex:
                    snapshot = dict(job)
                self.respond(200, snapshot)
            elif path.path == "/report":
                name = urllib.parse.parse_qs(path.query).get("name", [""])[0]
                if Path(name).name != name or not name.startswith("rapor_") or Path(name).suffix not in (".md", ".json"):
                    self.respond(400, {"error": "Geçersiz rapor adı"})
                    return
                target = root / "reports" / name
                if not target.is_file():
                    self.respond(404, {"error": "Rapor bulunamadı"})
                    return
                self.respond(200, target.read_bytes(), "application/octet-stream", name)
            else:
                self.respond(404, {"error": "Bulunamadı"})

        def do_POST(self):
            if not self.authenticated():
                self.respond(403, {"error": "Yerel oturum doğrulanamadı; sayfayı yenile."})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise ValueError("İstek boyutu geçersiz.")
                body = json.loads(self.rfile.read(size))
                if self.path == "/search":
                    if not isinstance(body, dict):
                        raise ValueError("Geçersiz arama.")
                    query = keyword_query(body.get("keyword"), body.get("days", 7))
                    result = query_result(query["question"], "various", query)
                    current = datetime.fromisoformat(now())
                    refresh_days = []
                    for row in result["coverage"]:
                        # Fast subsequent searches reuse the archive. Failed scans also back off.
                        ttl = 600 if row["status"] != "ok" else (1800 if row["day"] == query["end"] else 86400)
                        if not row["checked_at"] or (current - datetime.fromisoformat(row["checked_at"])).total_seconds() > ttl:
                            refresh_days.append(row["day"])
                    refreshing = False
                    if refresh_days:
                        with mutex:
                            if not job["running"]:
                                job.update(running=True, lines=[], result=None, error="")
                                refreshing = True
                        if refreshing:
                            task = {"question": query["question"], "query": query, "scope": "various",
                                    "refresh_days": refresh_days}
                            threading.Thread(target=worker, args=("keyword", task), daemon=True).start()
                    self.respond(200, {"result": result, "refreshing": refreshing})
                    return
                if not isinstance(body, dict) or not isinstance(body.get("question"), str) or len(body["question"]) > 1000:
                    raise ValueError("Soru 1–1000 karakter olmalı.")
                if body.get("scope") not in ("various", "all"):
                    raise ValueError("Geçersiz kapsam.")
                body["ocr"] = body.get("ocr") is True
                parse_question(body["question"])
                if self.path == "/ask":
                    self.respond(200, query_result(body["question"], body["scope"]))
                elif self.path in ("/refresh", "/daily"):
                    with mutex:
                        if job["running"]:
                            self.respond(409, {"error": "Bir tarama zaten çalışıyor."})
                            return
                        job.update(running=True, lines=[], result=None, error="")
                    threading.Thread(target=worker, args=(self.path[1:], body), daemon=True).start()
                    self.respond(202, {"started": True})
                else:
                    self.respond(404, {"error": "Bulunamadı"})
            except (ValueError, TypeError, KeyError) as e:
                self.respond(400, {"error": str(e)})
            except Exception as e:
                self.respond(500, {"error": str(e)})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"İlan Atlası: http://127.0.0.1:{port}\nArşiv: {root}\nKapatmak için Ctrl+C", flush=True)
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    finally:
        server.server_close()
