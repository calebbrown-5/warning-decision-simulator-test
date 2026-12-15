#!/usr/bin/env python3
"""Offline tests for temporary native Level II exports; no real S3/archive calls."""
import json, os, tempfile, unittest, zipfile, threading, http.client
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
import scenario_radar_export as e
import scenario_backend as b

RAW='f63e7b105caccb54'; CASE='1fdcdaeeeca6f7d3'; NAME='KTWX20260414_000413_V06'; BODY=b'AR2V0006 native level II bytes'

def metadata(exact=True):
    d={'scenario_id':CASE,'raw_scenario_id':RAW,'radar':'KLNX','source_radar':'KTWX','geography':{},'volumes':[{'volume_start_utc':'2026-04-14T00:04:13.686Z'}]}
    if exact:d['source_level2_files']=[{'file':NAME,'bytes':len(BODY)}]
    return d

def cache_at(root):
    case=root/RAW; (case/'raw').mkdir(parents=True);(case/'raw'/NAME).write_bytes(BODY)
    (case/'raw_manifest.json').write_text(json.dumps({'scenarioId':RAW,'status':'RAW_DOWNLOADED_NOT_PLAYABLE','spec':{'source':'KTWX'},'volumes':[{'file':NAME,'bytes':len(BODY)}]}))
    return case

class Tests(unittest.TestCase):
    def check_zip(self,work):
        with zipfile.ZipFile(work/'level2.zip') as z:
            self.assertEqual(z.namelist(),[NAME]);self.assertEqual(z.read(NAME),BODY)

    def test_local_legacy_transposed(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);cache=root/'cache';case=cache_at(cache);work=root/'work';work.mkdir()
            with patch.object(e.raw,'configuration',side_effect=AssertionError('no AWS')):
                r=e.build_zip(metadata(False),cache,work,lambda s: self.fail('no public archive'))
            self.assertEqual(r['source'],'KTWX');self.assertTrue(r['legacy']);self.check_zip(work)
            self.assertEqual((case/'raw'/NAME).read_bytes(),BODY)

    def test_public_exact_and_legacy(self):
        for exact in [True,False]:
            with self.subTest(exact=exact),tempfile.TemporaryDirectory() as t:
                work=Path(t); cache=work/'absent'
                def listing(spec):
                    self.assertEqual(spec['source'],'KTWX');return [{'key':'2026/04/14/KTWX/'+NAME,'bytes':len(BODY)}]
                with patch.object(e.raw,'configuration',side_effect=ValueError('unset')),patch.object(e,'fetch_public',side_effect=lambda r,p:p.write_bytes(BODY)):
                    r=e.build_zip(metadata(exact),cache,work,listing)
                self.assertEqual(r['mode'],'public archive');self.check_zip(work);self.assertFalse(cache.exists());self.assertFalse((work/NAME).exists())

    def test_s3_restore_isolated(self):
        with tempfile.TemporaryDirectory() as t:
            work=Path(t);cache=work/'absent'
            with patch.object(e.raw,'configuration',return_value='test'),patch.object(e.raw,'_remote_exists',return_value=True),patch.object(e.raw,'restore',side_effect=lambda root,id,progress:cache_at(root)):
                r=e.build_zip(metadata(),cache,work,lambda s:self.fail('no public'))
            self.assertEqual(r['mode'],'private S3');self.check_zip(work);self.assertFalse(cache.exists())

    def test_ambiguous_and_missing_fail_closed(self):
        source,times,exact=e.case_details(metadata(False));r={'file':NAME,'bytes':len(BODY)}
        for rows in ([],[r,dict(r,file='KTWX20260414_000414_V06')],[r,r]):
            with self.assertRaises(ValueError):e.select_records(rows,source,times,exact)
        with self.assertRaises(ValueError):e.select_records([dict(r,bytes=1)],source,times,metadata()['source_level2_files'])

    def test_unsafe_names_keys_and_symlink(self):
        source,times,exact=e.case_details(metadata())
        for name in ('../'+NAME,NAME.replace('KTWX','KLNX')):
            with self.assertRaises(ValueError):e.select_records([{'file':name,'bytes':len(BODY)}],source,times,exact)
        with self.assertRaises(ValueError):e.public_records(source,times,exact,lambda s:[{'key':'2026/04/14/KTWX/../'+NAME,'bytes':len(BODY)}])
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);cache=root/'cache';case=cache_at(cache);(case/'raw').rename(case/'elsewhere');(case/'raw').symlink_to(case/'elsewhere',target_is_directory=True)
            with self.assertRaises(ValueError):e.build_zip(metadata(),cache,root,lambda s:[])

    def test_http_guards_and_download(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);case=root/'web_data/scenarios'/CASE;case.mkdir(parents=True);(case/'manifest.json').write_text(json.dumps(metadata()))
            server=ThreadingHTTPServer(('127.0.0.1',0),b.ScenarioHandler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            port=server.server_port;origin=f'http://127.0.0.1:{port}'
            def req(method,path,body=None,headers=None):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                c.request(method,path,body=json.dumps(body) if body is not None else None,headers=headers or {});r=c.getresponse();out=(r.status,r.read(),dict(r.getheaders()));c.close();return out
            good={'Origin':origin,'Sec-Fetch-Site':'same-origin','Content-Type':'application/json','X-Training-Request':'scenario-builder-v1'}
            try:
                with patch.object(b,'ROOT',root),patch.object(b,'EXPORT_JOB',{'state':'idle'}),patch.object(b,'EXPORT_DIR',None),patch.object(e,'build_zip',side_effect=lambda m,c,w,l,p: ((w/'level2.zip').write_bytes(b'zip bytes') and {'filename':'WDS_KTWX_LevelII.zip'})):
                    self.assertEqual(req('POST','/api/scenario/export/start',{'scenarioId':CASE},dict(good,Origin='https://evil.test'))[0],403)
                    self.assertEqual(req('POST','/api/scenario/export/start',{'scenarioId':CASE,'path':'/etc/passwd'},good)[0],400)
                    self.assertEqual(req('POST','/api/scenario/export/start',{'scenarioId':CASE},good)[0],202)
                    import time
                    for _ in range(100):
                        status=json.loads(req('GET','/api/scenario/export/status')[1]);
                        if status['state']=='ready':break
                        time.sleep(.01)
                    self.assertEqual(status['state'],'ready');token=status['token'];path='/api/scenario/export/download?token='+token
                    self.assertEqual(req('GET',path,headers={'Sec-Fetch-Site':'cross-site'})[0],403)
                    self.assertEqual(req('GET','/api/scenario/export/download?token='+'a'*32)[0],404)
                    code,data,h=req('GET',path);self.assertEqual(code,200);self.assertEqual(data,b'zip bytes');self.assertIn('attachment',h['Content-Disposition'])
                    self.assertEqual(req('GET',path)[0],404);self.assertEqual(b.EXPORT_JOB['state'],'complete')
            finally:server.shutdown();server.server_close();thread.join()

if __name__=='__main__':unittest.main(verbosity=2)
