from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .core import Store, canonical, dates, main_url, markdown, now, parse_question, save_report, search, sync, sync_lock, today

DEFAULT_DATA = Path.home() / "Library" / "Application Support" / "ResmiGazeteAgent"


def daily(root, days=10, scope="various", ocr=False, progress=print):
    store = Store(root)
    try:
        end = today()
        start = end - timedelta(days=days - 1)
        with sync_lock(root):
            failures = sync(store, start, end, scope, ocr=ocr, progress=progress)
        # A dated report per day, plus one rolling-window architecture report.
        for day in dates(start, end):
            q = parse_question(f"{day} ilan raporu", anchor=end)
            save_report(store, search(store, q, scope))
        query = parse_question(f"son {days} günde mimarlık kadrosu var mı", anchor=end)
        report = save_report(store, search(store, query, scope))
        progress(f"Rapor hazır: {report}")
        return failures
    finally:
        store.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Resmî Gazete: tarihli ilan arşivi, kaynaklı arama ve günlük rapor.")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="Yerel arşiv klasörü")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("sync", help="Tarih aralığını tara")
    p.add_argument("--start", type=date.fromisoformat)
    p.add_argument("--end", type=date.fromisoformat, default=today())
    p.add_argument("--days", type=int, default=10)
    p.add_argument("--scope", choices=["various", "all"], default="various")
    p.add_argument("--ocr", action="store_true")
    p.add_argument("--force-ocr", action="store_true")
    p.add_argument("--refresh", action="store_true", help="Önbellekteki belgeleri de yeniden indir")
    p = sub.add_parser("ask", help="Türkçe soru sor; varsayılan olarak sadece yerel arşivde ara")
    p.add_argument("question")
    p.add_argument("--refresh", action="store_true", help="Yanıtlamadan önce ilgili günleri tara")
    p.add_argument("--scope", choices=["various", "all"], default="various")
    p.add_argument("--json", action="store_true")
    p.add_argument("--ocr", action="store_true")
    p = sub.add_parser("daily", help="Son günleri güncelle, gün gün rapor ve mimarlık raporu yaz")
    p.add_argument("--days", type=int, default=10)
    p.add_argument("--scope", choices=["various", "all"], default="various")
    p.add_argument("--ocr", action="store_true")
    p = sub.add_parser("watch", help="Açık kaldığı sürece her gün İstanbul saatinde rapor oluştur")
    p.add_argument("--at", default="09:00")
    p.add_argument("--days", type=int, default=10)
    p.add_argument("--scope", choices=["various", "all"], default="various")
    p.add_argument("--ocr", action="store_true")
    p = sub.add_parser("serve", help="Mac'te yerel ekranı başlat")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--open", action="store_true")
    p = sub.add_parser("import-pdf", help="Elle indirilmiş resmî PDF'yi kaynak adresiyle arşive al")
    p.add_argument("file", type=Path)
    p.add_argument("--url", required=True)
    p.add_argument("--date", required=True, type=date.fromisoformat)
    p.add_argument("--title", required=True)
    p.add_argument("--section", choices=["2", "3", "4"], default="4")
    p.add_argument("--ocr", action="store_true")
    p = sub.add_parser("prune", help="Son N günden eski kayıtları ve dosyaları sil")
    p.add_argument("--keep-days", type=int, default=7)
    sub.add_parser("doctor", help="Python, PDF ve OCR araçlarını kontrol et")
    args = parser.parse_args(argv)
    args.data = args.data.expanduser().resolve()
    try:
        if args.command == "doctor":
            import importlib.util
            print(json.dumps({"python": sys.version.split()[0], "pdftotext": shutil.which("pdftotext"),
                              "pypdf": bool(importlib.util.find_spec("pypdf")), "tesseract": shutil.which("tesseract"),
                              "pdftoppm": shutil.which("pdftoppm"), "data": str(args.data)}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "serve":
            from .web import serve
            serve(args.data, args.port, args.open)
            return 0
        if args.command in ("daily", "watch"):
            if not 1 <= args.days <= 366:
                raise ValueError("Gün sayısı 1–366 arasında olmalı.")
            if args.command == "daily":
                return 2 if daily(args.data, args.days, args.scope, args.ocr) else 0
            hour, minute = map(int, args.at.split(":"))
            if not 0 <= hour <= 23 or not 0 <= minute <= 59:
                raise ValueError("Saat SS:DD biçiminde olmalı.")
            args.data.mkdir(parents=True, exist_ok=True)
            stamp = args.data / "watch-last-success.txt"
            last_attempt = float('-inf')
            print(f"Günlük rapor {args.at} Europe/Istanbul. Bu süreç ve Mac açık olmalı. Ctrl+C ile durdur.", flush=True)
            while True:
                current = datetime.now(ZoneInfo("Europe/Istanbul"))
                done = stamp.read_text().strip() if stamp.exists() else ""
                if (current.hour, current.minute) >= (hour, minute) and done != str(current.date()) and time.monotonic() - last_attempt > 3600:
                    last_attempt = time.monotonic()
                    try:
                        if daily(args.data, args.days, args.scope, args.ocr) == 0:
                            stamp.write_text(str(current.date()))
                    except Exception as e:
                        print(f"{now()} günlük rapor hatası: {e}", file=sys.stderr, flush=True)
                time.sleep(30)
        store = Store(args.data)
        try:
            if args.command == "sync":
                if not 1 <= args.days <= 366:
                    raise ValueError("Gün sayısı 1–366 arasında olmalı.")
                start = args.start or args.end - timedelta(days=args.days - 1)
                if args.end > today():
                    raise ValueError("Gelecek tarih taranamaz.")
                with sync_lock(args.data):
                    failures = sync(store, start, args.end, args.scope, ocr=args.ocr, force_ocr=args.force_ocr, refresh=args.refresh)
                return 2 if failures else 0
            if args.command == "prune":
                if args.keep_days < 1:
                    raise ValueError("--keep-days en az 1 olmalı.")
                with sync_lock(args.data):
                    removed = store.prune(today() - timedelta(days=args.keep_days - 1))
                print(f"{removed} eski belge silindi.")
                return 0
            if args.command == "ask":
                q = parse_question(args.question)
                if args.refresh:
                    with sync_lock(args.data):
                        sync(store, date.fromisoformat(q["start"]), date.fromisoformat(q["end"]), args.scope,
                             ocr=args.ocr, progress=lambda s: print(s, file=sys.stderr, flush=True))
                result = search(store, q, args.scope)
                path = save_report(store, result)
                print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else markdown(result))
                print(f"Rapor: {path}", file=sys.stderr)
                return 0
            if args.command == "import-pdf":
                import re
                url = canonical(args.url)
                if not re.search(rf"/{args.date:%Y%m%d}-{args.section}-\d+\.pdf$", url):
                    raise ValueError("PDF URL'si belirtilen tarih ve bölümle eşleşmiyor.")
                with sync_lock(args.data):
                    status = store.save_doc(url, args.date, args.section, args.title, args.file.read_bytes(), ocr=args.ocr)
                print(f"İçe aktarıldı: {status}. Günün tamamı taranmış sayılmadı.")
        finally:
            store.close()
        return 0
    except KeyboardInterrupt:
        print("\nDurduruldu.")
        return 130
    except Exception as e:
        print(f"Hata: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
