"""Export the public announcement index and standalone GitHub Pages app."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rgagent.core import Store, dates, now, today


def export(root, destination, anchor=None):
    end = anchor or today()
    start = end - timedelta(days=14)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    store = Store(root)
    try:
        coverage = []
        for day in dates(start, end):
            row = store.db.execute('SELECT status,checked_at FROM scans WHERE day=? AND section=?',
                                   (str(day), '4')).fetchone()
            coverage.append({'date': str(day), 'status': row['status'] if row else 'not_scanned',
                             'checked_at': row['checked_at'] if row else None})
        rows = store.db.execute('''SELECT d.url,d.title,d.day,d.status,p.number,p.text,p.status AS page_status
            FROM documents d JOIN pages p USING(url) WHERE d.active=1 AND d.section='4'
            AND d.day BETWEEN ? AND ? ORDER BY d.day DESC,d.url,p.number''', (str(start), str(end)))
        documents = []
        for r in rows:
            documents.append({'url':r['url'], 'title':r['title'], 'date':r['day'], 'page':r['number'],
                              'text':r['text'], 'status':r['status'], 'page_status':r['page_status']})
        # Bootstrap from one previously read official PDF; never mark its day complete.
        seed_path = ROOT/'scripts/seed.json'
        if not documents and seed_path.exists():
            seed = json.loads(seed_path.read_text())
            documents = [d for d in seed['documents'] if str(start) <= d['date'] <= str(end)]
        payload = {'generated_at':now(), 'start':str(start), 'end':str(end),
                   'coverage':coverage, 'documents':documents}
        (destination/'index.json').write_text(json.dumps(payload,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
        # Reuse the approved typography/layout; only change the transport to static JSON.
        template = (ROOT/'rgagent/index.html').read_text()
        template = template.split('<script>')[0] + '<script src="search.js"></script>\n</body>\n</html>\n'
        template = template.replace('İlan — Resmî Gazete Search','ilandisco · Resmî Gazete Search')
        template = template.replace('<h1>ilan<span>.</span></h1>', '<h1>ilandisco<span>.</span></h1>')
        template = template.replace('font-size:112px;line-height:.9;letter-spacing:-8px', 'font-size:clamp(60px,9vw,112px);line-height:.98;letter-spacing:-6px')
        template = template.replace('h1{font-size:84px;letter-spacing:-6px}', 'h1{font-size:56px;letter-spacing:-3px}.masthead{flex-wrap:wrap}')
        template = template.replace('<option value="1">Today</option>', '<option value="1" selected>Today</option>').replace('<option value="7" selected>', '<option value="7">')
        (destination/'index.html').write_text(template,encoding='utf-8')
        (destination/'search.js').write_text((ROOT/'scripts/pages_search.js').read_text(),encoding='utf-8')
        (destination/'.nojekyll').touch()
        print(f'{len(documents)} pages exported; {sum(c["status"]=="ok" for c in coverage)}/15 days complete.')
        return payload
    finally:
        store.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--data',type=Path,default=ROOT/'data')
    parser.add_argument('--out',type=Path,default=ROOT/'site')
    args=parser.parse_args()
    export(args.data,args.out)
