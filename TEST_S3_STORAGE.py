#!/usr/bin/env python3
"""Offline WDS S3 backup/restore tests. No network or AWS calls."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import scenario_s3 as s3
import scenario_backend as backend


class FakeS3:
    def __init__(self,folder):
        self.root=folder
        self.fail_key=None
    def call(self,*args,timeout=120):
        args=list(args)
        if args[:2]==['s3','cp']:
            a,b=args[2:4]
            def loc(path):
                if path.startswith('s3://'):
                    bucket,_,key=path[5:].partition('/')
                    if bucket!='wds-test-bucket':raise AssertionError('unexpected bucket')
                    return self.root/key
                return Path(path)
            src,dst=loc(a),loc(b)
            if self.fail_key and self.fail_key in str(src):
                dst.parent.mkdir(parents=True,exist_ok=True)
                dst.write_bytes(b'broken bytes')
                return b''
            dst.parent.mkdir(parents=True,exist_ok=True)
            dst.write_bytes(src.read_bytes())
            return b''
        if args[:2]==['s3api','list-objects-v2']:
            prefix=args[args.index('--prefix')+1]
            objects=[]
            for p in self.root.rglob('*'):
                if p.is_file():
                    key=str(p.relative_to(self.root))
                    if key.startswith(prefix):objects.append({'Key':key,'Size':p.stat().st_size})
            return json.dumps({'Contents':objects}).encode()
        raise AssertionError('unrecognized AWS command: '+repr(args))

class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.cloud=self.root/'aws';self.cloud.mkdir()
        self.cache=self.root/'scenario_cache';self.cache.mkdir()
        self.rawid='aabbccddeeff0011'
        self.fake=FakeS3(self.cloud)
        self.mock=patch.object(s3,'aws',side_effect=self.fake.call);self.mock.start();self.addCleanup(self.mock.stop)
        self.env=patch.dict(os.environ,{'WDS_S3_BUCKET':'wds-test-bucket'});self.env.start();self.addCleanup(self.env.stop)
        self.base=self.cache/self.rawid
        (self.base/'raw').mkdir(parents=True)
        self.name='KLNX20260414_000206_V06'
        (self.base/'raw'/self.name).write_bytes(b'NOAA Level 2 public mock data' * 1024)
        self.manifest={'schema':'warning-simulator-raw-archive-v1',
                       'status':'RAW_DOWNLOADED_NOT_PLAYABLE','scenarioId':self.rawid,
                       'spec':{'source':'KLNX','destination':'KLNX','wfo':'LBF',
                               'start':'2026-04-14T00:00:00+00:00','end':'2026-04-14T00:10:00+00:00'},
                       'volumes':[{'file':self.name,'bytes':(self.base/'raw'/self.name).stat().st_size}]}
        (self.base/'raw_manifest.json').write_text(json.dumps(self.manifest))

    def test_upload_restore_integrity_and_manifest_last(self):
        self.assertEqual(s3.backup(self.cache,self.rawid)['state'],'backed-up')
        cloudfiles=sorted(str(p.relative_to(self.cloud)) for p in self.cloud.rglob('*') if p.is_file())
        self.assertIn(f'raw/{self.rawid}/backup_manifest.json',cloudfiles)
        self.assertIn(f'raw/{self.rawid}/scans/{self.name}',cloudfiles)
        self.assertEqual(len(s3.remote_cases()),1)
        self.assertEqual(s3.backup(self.cache,self.rawid)['state'],'already-backed-up')
        self.assertEqual(len(cloudfiles),len([p for p in self.cloud.rglob('*') if p.is_file()]))
        old=self.base/'raw'/self.name
        before=hashlib.sha256(old.read_bytes()).hexdigest()
        import shutil
        shutil.rmtree(self.base)
        self.assertEqual(s3.restore(self.cache,self.rawid)['state'],'restored')
        self.assertEqual(hashlib.sha256((self.base/'raw'/self.name).read_bytes()).hexdigest(),before)
        self.assertEqual(len(s3.local_cases(self.cache)),1)
        with self.assertRaisesRegex(ValueError,'already exists'):
            s3.restore(self.cache,self.rawid)

    def test_corrupt_remote_checksum_does_not_publish(self):
        s3.backup(self.cache,self.rawid)
        import shutil
        shutil.rmtree(self.base)
        self.fake.fail_key='scans/'+self.name
        with self.assertRaisesRegex(ValueError,'SHA-256'):
            s3.restore(self.cache,self.rawid)
        self.assertFalse(self.base.exists())
        self.assertEqual(len(list(self.cache.glob('.wds-s3-restore-*'))),0)

    def test_duplicate_and_traversal_bad_scans_block_upload(self):
        self.manifest['volumes'][0]['file']='../secrets'
        (self.base/'raw_manifest.json').write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(ValueError,'name'):
            s3.backup(self.cache,self.rawid)
        self.assertFalse(list(self.cloud.rglob('*backup_manifest.json')))

    def test_existing_backup_mismatch_never_overwritten(self):
        s3.backup(self.cache,self.rawid)
        final=self.cloud/f'raw/{self.rawid}/backup_manifest.json'
        original=final.read_bytes()
        # Untrusted local manifest changes without changing case ID.
        self.manifest['spec']['wfo']='OAX'
        (self.base/'raw_manifest.json').write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(ValueError,'different complete S3 backup'):
            s3.backup(self.cache,self.rawid)
        self.assertEqual(final.read_bytes(),original)

    def test_unconfigured_and_bad_id(self):
        with patch.dict(os.environ,{'WDS_S3_BUCKET':''}):
            with self.assertRaisesRegex(ValueError,'not configured'):s3.backup(self.cache,self.rawid)
        with self.assertRaisesRegex(ValueError,'Invalid raw radar ID'):
            s3.restore(self.cache,'../../etc/passwd')

    def test_symlink_and_failed_upload_manifest_not_committed(self):
        self.fake.fail_key='raw_manifest.json'  # Corrupt files not upload error, so fake raises for this test
        old=self.fake.call
        def broken(*args,**kw):
            if args[:2]==('s3','cp') and 'raw_manifest.json' in str(args[3]):
                raise ValueError('Simulated upload failure')
            return old(*args,**kw)
        with patch.object(s3,'aws',side_effect=broken):
            with self.assertRaisesRegex(ValueError,'Simulated'):s3.backup(self.cache,self.rawid)
        self.assertEqual(s3.remote_cases(),[])
        self.assertFalse((self.cloud/f'raw/{self.rawid}/backup_manifest.json').exists())
        # Symlink local raw scan is never uploaded
        with tempfile.TemporaryDirectory() as x:
            outside=Path(x)/'outside';outside.write_bytes(b'bad')
            (self.base/'raw'/self.name).unlink()
            (self.base/'raw'/self.name).symlink_to(outside)
            with self.assertRaisesRegex(ValueError,'missing, altered, or symbolic link'):
                s3.backup(self.cache,self.rawid)

    def test_api_surface_only_expected_paths(self):
        import inspect
        source=inspect.getsource(backend.ScenarioHandler.do_POST)
        self.assertIn("'/api/scenario/storage/backup'",source)
        self.assertIn("'/api/scenario/storage/restore'",source)
        self.assertNotIn("'/api/scenario/storage/delete'",source)

if __name__=='__main__':unittest.main(verbosity=2)
