import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from rgagent.core import (BASE, Fetcher, Page, Store, canonical, decode, document_links,
                          extract_pdf, keyword_query, main_url, markdown, parse_question, save_report,
                          search, section_links, sync, sync_lock)

DAY = date(2026, 12, 13)
INDEX = BASE + '/ilanlar/eskiilanlar/2026/12/20261213-4.htm'
URL = INDEX.replace('.htm', '-1.pdf')
# Small synthetic fixtures, preserving observed Word-generated HTML link structure.
MAIN = f'''<html><body><p>13 Aralık 2026 Tarihli Resmî Gazete</p>
<a href="/main.aspx?home=http://www.resmigazete.gov.tr/x&main={INDEX.replace('https:', 'http:')}">Çeşitli</a></body></html>'''.encode()
LIST = '''<html><body>13 Aralık 2026 PAZAR Sayı: 33459
<a href="20261213-4-1.pdf"><span>Örnek Üniversitesi Rektörlüğünden:</span></a></body></html>'''.encode()
HIRING_TEXT = 'Örnek Üniversitesi Rektörlüğünden: Öğretim elemanı alınacaktır. Mimarlık Bölümü Araştırma Görevlisi. Başvuru koşulları ve belgeler aşağıda açıklanmıştır.'
LEGAL_TEXT = 'Yapı Denetim kuruluşu ortağı Mimar hakkında tesis edilmiş idari işlemin yürütmesi durdurulmuştur. İlgililere duyurulur.'


class FixtureFetcher:
    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        value = self.mapping[url]
        if isinstance(value, Exception):
            raise value
        return value


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def insert(self, text=HIRING_TEXT, url=URL, day=DAY, status='ok'):
        pages = [{'text':text,'method':'pdf-text','status':status}]
        with patch('rgagent.core.extract_pdf', return_value=pages):
            self.store.save_doc(url, day, '4', 'Örnek Üniversitesi', b'%PDF-test')

    def test_turkish_inclusive_ten_days(self):
        q = parse_question('Son 10 günde MİMARLIK kadrosu var mı?', DAY)
        self.assertEqual(q['start'], '2026-12-04')
        self.assertEqual(q['end'], '2026-12-13')
        self.assertEqual(q['topic'], 'mimarlık')
        self.assertTrue(q['job'])

    def test_month_boundary_and_yesterday(self):
        self.assertEqual(parse_question('son 10 gün mimarlık', date(2027,1,3))['start'],'2026-12-25')
        self.assertEqual(parse_question('dün ilanlar', DAY)['start'],'2026-12-12')

    def test_explicit_range(self):
        q=parse_question('2026-12-04 2026-12-13 mimarlık kadrosu', DAY)
        self.assertEqual(q['start'],'2026-12-04')

    def test_invalid_dates_and_unknown_temporal_expressions(self):
        for q in ['son 0 gün mimarlık', 'son 999 gün mimarlık','2026-12-15 ilanlar', '2026-12-13 2026-12-01 ilanlar','geçen hafta mimarlık','son on gün mimarlık']:
            with self.subTest(q=q), self.assertRaises(ValueError):
                parse_question(q, DAY)

    def test_inner_architecture_and_quotes(self):
        q=parse_question('son 30 günde iç mimarlık kadrosu "Ankara"', DAY)
        self.assertEqual(q['topic'],'iç mimarlık')
        self.assertEqual(q['terms'],['Ankara'])

    def test_unknown_question_explains_supported_syntax(self):
        with self.assertRaises(ValueError):
            parse_question('bana uygun bir şey bul', DAY)

    def test_windows_encoding(self):
        source='<meta charset="Windows-1254"><body>ÇEŞİTLİ İLÂNLAR</body>'
        self.assertIn('ÇEŞİTLİ',decode(source.encode('cp1254')))

    def test_nested_link_and_wrapper(self):
        self.assertEqual(section_links(Page(MAIN.decode()),DAY),{'4':INDEX})
        self.assertEqual(list(document_links(Page(LIST.decode()),INDEX,DAY,'4')), [URL])

    def test_offsite_and_recursive_wrapper_rejected(self):
        for url in ['https://evil.example/x.pdf','file:///tmp/x.pdf',BASE+':8443/x',BASE+'/main.aspx?main=https://evil.example/x', BASE+'/main.aspx?main='+BASE+'/main.aspx']:
            with self.subTest(url=url), self.assertRaises(ValueError): canonical(url)

    def test_administrative_architect_not_hiring(self):
        self.insert(LEGAL_TEXT)
        result=search(self.store,parse_question('bugün mimarlık kadrosu',DAY))
        self.assertFalse(result['hits'])
        self.assertIn("'ilan yok' denemez",result['answer'])

    def test_hiring_evidence_and_page_link(self):
        self.insert()
        result=search(self.store,parse_question('bugün mimarlık kadrosu',DAY))
        self.assertEqual(len(result['hits']),1)
        self.assertEqual(result['hits'][0]['source'],URL+'#page=1')
        self.assertIn('aday',result['answer'])

    def test_quoted_filter(self):
        self.insert()
        result=search(self.store,parse_question('bugün mimarlık kadrosu "Ankara"',DAY))
        self.assertFalse(result['hits'])

    def test_keyword_search_keeps_non_hiring_results(self):
        self.insert(LEGAL_TEXT)
        result=search(self.store,keyword_query('MİMAR',1,DAY))
        self.assertEqual(len(result['hits']),1)

    def test_keyword_terms_are_combined(self):
        self.insert(LEGAL_TEXT)
        self.assertEqual(len(search(self.store,keyword_query('mimar denetim',3,DAY))['hits']),1)
        self.assertFalse(search(self.store,keyword_query('mimar ankara',3,DAY))['hits'])

    def test_no_cross_page_join(self):
        with patch('rgagent.core.extract_pdf',return_value=[{'text':'Mimarlık Bölümü hakkında bilgilendirme','method':'pdf-text','status':'ok'}, {'text':'Tıp Fakültesi araştırma görevlisi alınacaktır','method':'pdf-text','status':'ok'}]):
            self.store.save_doc(URL,DAY,'4','Örnek Üniversitesi',b'%PDF-test')
        self.assertFalse(search(self.store,parse_question('bugün mimarlık kadrosu',DAY))['hits'])

    def test_sync_and_dedup_cache(self):
        fetcher=FixtureFetcher({main_url(DAY):MAIN,INDEX:LIST,URL:b'%PDF-test'})
        with patch('rgagent.core.extract_pdf',return_value=[{'text':HIRING_TEXT,'method':'pdf-text','status':'ok'}]):
            self.assertEqual(sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None),0)
            self.assertEqual(sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None),0)
        self.assertEqual(fetcher.calls.count(URL),1)
        self.assertEqual(self.store.db.execute('select count(*) from documents').fetchone()[0],1)
        self.assertEqual(search(self.store,parse_question('bugün mimarlık kadrosu',DAY))['incomplete'],0)

    def test_complete_past_day_not_refetched(self):
        fetcher=FixtureFetcher({main_url(DAY):MAIN,INDEX:LIST,URL:b'%PDF-test'})
        with patch('rgagent.core.extract_pdf',return_value=[{'text':HIRING_TEXT,'method':'pdf-text','status':'ok'}]), \
             patch('rgagent.core.today',return_value=date(2026,12,14)):
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
        self.assertEqual(fetcher.calls.count(main_url(DAY)),1)

    def test_today_is_rechecked_but_documents_reused(self):
        fetcher=FixtureFetcher({main_url(DAY):MAIN,INDEX:LIST,URL:b'%PDF-test'})
        with patch('rgagent.core.extract_pdf',return_value=[{'text':HIRING_TEXT,'method':'pdf-text','status':'ok'}]), \
             patch('rgagent.core.today',return_value=DAY):
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
        self.assertEqual(fetcher.calls.count(main_url(DAY)),2)
        self.assertEqual(fetcher.calls.count(URL),1)

    def test_partial_pdf_not_redownloaded_without_ocr(self):
        fetcher=FixtureFetcher({main_url(DAY):MAIN,INDEX:LIST,URL:b'%PDF-test'})
        weak=[{'text':HIRING_TEXT,'method':'pdf-text','status':'ok'},{'text':'','method':'pdf-text','status':'needs_ocr'}]
        with patch('rgagent.core.extract_pdf',return_value=weak), patch('rgagent.core.today',return_value=DAY):
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
        self.assertEqual(fetcher.calls.count(URL),1)
        with patch('rgagent.core.today',return_value=date(2026,12,14)):
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
        self.assertEqual(fetcher.calls.count(main_url(DAY)),2)

    def test_failed_download_is_retried_next_run(self):
        fetcher=FixtureFetcher({main_url(DAY):MAIN,INDEX:LIST,URL:OSError('timeout')})
        with patch('rgagent.core.today',return_value=date(2026,12,14)):
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
            sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None)
        self.assertEqual(fetcher.calls.count(URL),2)

    def test_prune_drops_old_days(self):
        self.insert()
        self.insert(url=URL.replace('20261213','20261201'),day=date(2026,12,1))
        self.assertEqual(self.store.prune(date(2026,12,9)),1)
        days=[r[0] for r in self.store.db.execute('select day from documents')]
        self.assertEqual(days,['2026-12-13'])
        self.assertEqual(self.store.db.execute('select count(*) from pages').fetchone()[0],1)

    def test_network_failure_not_absence(self):
        fetcher=FixtureFetcher({main_url(DAY):OSError('DNS unavailable')})
        self.assertEqual(sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None),1)
        result=search(self.store,parse_question('bugün mimarlık kadrosu',DAY))
        self.assertEqual(result['coverage'][0]['status'],'error')
        self.assertIn('DNS',result['coverage'][0]['error'])

    def test_wrong_date_blocked(self):
        fetcher=FixtureFetcher({main_url(DAY):MAIN.replace(b'13 ',b'12 ')})
        self.assertEqual(sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None),1)

    def test_empty_index_is_uncertain(self):
        fetcher=FixtureFetcher({main_url(DAY):MAIN,INDEX:'13 Aralık 2026 boş'.encode()})
        self.assertEqual(sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None),1)

    def test_html_instead_of_pdf(self):
        with self.assertRaises(RuntimeError):
            self.store.save_doc(URL,DAY,'4','title',b'<html>Access denied</html>')

    def test_ocr_missing_keeps_incomplete(self):
        fetcher=FixtureFetcher({main_url(DAY):MAIN,INDEX:LIST,URL:b'%PDF-test'})
        with patch('rgagent.core.extract_pdf',return_value=[{'text':'','method':'ocr-unavailable','status':'needs_ocr'}]):
            self.assertEqual(sync(self.store,DAY,DAY,fetcher=fetcher,progress=lambda _:None),1)
        self.assertEqual(self.store.db.execute('select status from scans').fetchone()[0],'partial')

    def test_stale_document_flagged(self):
        self.insert()
        self.store.doc_error(URL,DAY,'4','Örnek','download failed')
        h=search(self.store,parse_question('bugün mimarlık kadrosu',DAY))['hits'][0]
        self.assertEqual(h['document_status'],'error')

    def test_report_files(self):
        self.insert()
        result=search(self.store,parse_question('bugün mimarlık kadrosu',DAY))
        report=save_report(self.store,result)
        self.assertIn(URL,report.read_text())
        self.assertEqual(json.loads(report.with_suffix('.json').read_text())['query']['end'],str(DAY))

    def test_scan_lock(self):
        with sync_lock(self.tmp.name):
            with self.assertRaises(RuntimeError), sync_lock(self.tmp.name): pass

    def test_actual_official_pdf(self):
        path=Path(__file__).resolve().parents[1]/'examples'/'20261213-4-1.pdf'
        if not path.exists(): self.skipTest('Gerçek PDF örneği bulunamadı')
        pages=extract_pdf(path)
        self.assertEqual(len(pages),2)
        self.assertTrue(all(p['status']=='ok' for p in pages))
        self.assertIn('Mimar','\n'.join(p['text'] for p in pages))
        self.store.save_doc(URL,DAY,'4','Yapı İşleri Genel Müdürlüğü',path.read_bytes())
        self.assertFalse(search(self.store,parse_question('bugün mimarlık kadrosu',DAY))['hits'])


if __name__=='__main__': unittest.main()
