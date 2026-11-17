#!/usr/bin/env python3
"""Offline v3.35.2 prepared case storage tests: AWS CLI calls are mocked."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import scenario_prepared_s3 as prep
import scenario_s3 as raw
import scenario_backend as backend

class FakeS3:
    def __init__(self,cloud):
        self.cloud=cloud;self.fail=None
    def call(self,*args,timeout=120):
        if args[:2]==('s3','cp'):
            def location(uri):
                if str(uri).startswith('s3://'):
                    bucket,_,key=str(uri)[5:].partition('/')
                    if bucket!='wds-test-bucket':raise AssertionError('Unexpected bucket')
                    return self.cloud/key
                return Path(uri)
            a,b=location(args[2]),location(args[3])
            if self.fail and self.fail in str(b):raise ValueError('Mocked AWS upload failure')
            b.parent.mkdir(parents=True,exist_ok=True)
            b.write_bytes(a.read_bytes())
            return b''
        if args[:2]==('s3api','put-object'):
            bucket=args[args.index('--bucket')+1]
            key=args[args.index('--key')+1]
            body=args[args.index('--body')+1]
            assert bucket=='wds-test-bucket' and args[args.index('--if-none-match')+1]=='*'
            dest=self.cloud/key
            if dest.exists():raise ValueError('Precondition failed: completed backup already exists')
            if self.fail and self.fail in str(dest):raise ValueError('Mocked AWS upload failure')
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(Path(body).read_bytes())
            return b'{}'
        if args[:2]==('s3api','list-objects-v2'):
            prefix=args[args.index('--prefix')+1]
            entries=[]
            for p in self.cloud.rglob('*'):
                if p.is_file():
                    key=p.relative_to(self.cloud).as_posix()
                    if key.startswith(prefix):entries.append({'Key':key,'Size':p.stat().st_size})
            return json.dumps({'Contents':entries}).encode()
        raise AssertionError('Unexpected AWS CLI call '+str(args))

class PreparedStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.folder=Path(self.tmp.name)
        self.root=self.folder/'web_data'/'scenarios';self.root.mkdir(parents=True)
        self.cloud=self.folder/'cloud';self.cloud.mkdir()
        self.id='a1b2c3d4e5f6a7b8';self.rawid='1234567890abcdef'
        self.case=self.root/self.id;(self.case/'moments').mkdir(parents=True)
        self.manifest={'schema':'wds-prepared-case','scenario_id':self.id,
                       'raw_scenario_id':self.rawid,'geography':{'wfo':'LBF'},'volumes':[{'id':0}]}
        (self.case/'manifest.json').write_text(json.dumps(self.manifest))
        for name in prep.REQUIRED-{'manifest.json'}:
            (self.case/name).write_text(json.dumps({'mock':name}))
        for i in range(8):
            (self.case/'moments'/f'v{i:04d}_s00_REF.f32.gz').write_bytes(b'mock gzip bytes'*(i+1))
        self.fake=FakeS3(self.cloud)
        self.p1=patch.object(prep,'aws',side_effect=self.fake.call);self.p1.start();self.addCleanup(self.p1.stop)
        self.p2=patch.object(raw,'aws',side_effect=self.fake.call);self.p2.start();self.addCleanup(self.p2.stop)
        self.p3=patch.dict(os.environ,{'WDS_S3_BUCKET':'wds-test-bucket',
                                       'WDS_S3_PREPARED_UPLOAD_IDS':self.id});self.p3.start();self.addCleanup(self.p3.stop)

    def test_backup_restore_identical_files_and_commit_last(self):
        originals={p.relative_to(self.case).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in self.case.rglob('*') if p.is_file()}
        self.assertEqual(prep.backup(self.root,self.id)['state'],'backed-up')
        self.assertEqual(prep.remote_cases(),[{'id':self.id}])
        self.assertEqual(prep.backup(self.root,self.id)['state'],'already-backed-up')
        self.assertEqual(len(list(self.cloud.rglob('*backup_manifest.json'))),1)
        self.assertEqual(len([p for p in self.cloud.rglob('*') if p.is_file()]),2)
        shutil.rmtree(self.case)
        self.assertEqual(prep.restore(self.root,self.id)['state'],'restored')
        self.assertEqual({p.relative_to(self.case).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in self.case.rglob('*') if p.is_file()},originals)
        self.assertEqual(len(prep.local_cases(self.root)),1)
        with self.assertRaisesRegex(ValueError,'already exists'):
            prep.restore(self.root,self.id)

    def test_upload_requires_explicit_case_allowlist(self):
        with patch.dict(os.environ,{'WDS_S3_PREPARED_UPLOAD_IDS':''}):
            self.assertFalse(prep.upload_allowed(self.id))
            with self.assertRaisesRegex(ValueError,'not approved'):
                prep.backup(self.root,self.id)
        self.assertEqual(prep.remote_cases(),[])

    def test_extra_files_and_symlink_block_upload(self):
        note=self.case/'office_private_notes.txt';note.write_text('not for S3')
        with self.assertRaisesRegex(ValueError,'Unexpected prepared artifact'):
            prep.backup(self.root,self.id)
        note.unlink()
        secret=self.folder/'secret';secret.write_text('not for S3')
        (self.case/'moments'/'v0012_SECRET.gz').symlink_to(secret)
        with self.assertRaisesRegex(ValueError,'symlink'):
            prep.backup(self.root,self.id)
        self.assertEqual(prep.remote_cases(),[])

    def test_failed_upload_does_not_publish_completion_marker(self):
        self.fake.fail='backup_manifest.json'
        with self.assertRaisesRegex(ValueError,'Mocked AWS'):
            prep.backup(self.root,self.id)
        self.assertEqual(prep.remote_cases(),[])
        self.assertTrue((self.cloud/f'prepared/{self.id}/scenario.zip').is_file())
        self.fake.fail=None
        self.assertEqual(prep.backup(self.root,self.id)['state'],'backed-up')
        self.assertEqual(len(prep.remote_cases()),1)

    def test_corrupt_zip_prevents_restore_and_cleans_stage(self):
        prep.backup(self.root,self.id)
        file=self.cloud/f'prepared/{self.id}/scenario.zip'
        file.write_bytes(file.read_bytes()+b'corrupt')
        shutil.rmtree(self.case)
        with self.assertRaisesRegex(ValueError,'SHA-256'):
            prep.restore(self.root,self.id)
        self.assertFalse(self.case.exists())
        self.assertEqual(list(self.root.glob('.wds-prepared-restore-*')),[])

    def test_existing_different_backup_never_overwritten(self):
        prep.backup(self.root,self.id)
        marker=self.cloud/f'prepared/{self.id}/backup_manifest.json'
        original=marker.read_bytes()
        (self.case/'storm_reports.json').write_text('{"edited":"yes"}')
        with self.assertRaisesRegex(ValueError,'differs'):
            prep.backup(self.root,self.id)
        self.assertEqual(marker.read_bytes(),original)

    def test_invalid_remote_manifest_and_no_overwrite(self):
        prep.backup(self.root,self.id)
        with self.assertRaisesRegex(ValueError,'already exists'):
            prep.restore(self.root,self.id)
        shutil.rmtree(self.case)
        marker=self.cloud/f'prepared/{self.id}/backup_manifest.json'
        obj=json.loads(marker.read_text())
        obj['files'][0]['name']='../../outside'
        marker.write_text(json.dumps(obj))
        with self.assertRaisesRegex(ValueError,'invalid file record'):
            prep.restore(self.root,self.id)
        self.assertFalse(self.case.exists())
        with self.assertRaisesRegex(ValueError,'Invalid prepared scenario ID'):
            prep.restore(self.root,'../../secrets')

    def test_zip_file_name_inventory_and_symlinks_validated(self):
        prep.backup(self.root,self.id)
        archive=self.cloud/f'prepared/{self.id}/scenario.zip'
        marker=self.cloud/f'prepared/{self.id}/backup_manifest.json'
        # A validly hashed but malicious archive with an extra file must fail.
        import zipfile
        with zipfile.ZipFile(archive,'a') as z:
            z.writestr('../intruder.txt','BAD')
        obj=json.loads(marker.read_text());obj['archiveSha256']=prep.sha256(archive);obj['archiveBytes']=archive.stat().st_size
        marker.write_text(json.dumps(obj))
        shutil.rmtree(self.case)
        with self.assertRaisesRegex(ValueError,'do not match'):
            prep.restore(self.root,self.id)
        self.assertFalse(self.case.exists())

    def test_backend_only_intended_storage_routes(self):
        import inspect
        text=inspect.getsource(backend.ScenarioHandler.do_POST)
        self.assertIn("'/api/scenario/storage/prepared/backup'",text)
        self.assertIn("'/api/scenario/storage/prepared/restore'",text)
        self.assertNotIn("'/api/scenario/storage/prepared/delete'",text)
        self.assertIn('WDS_S3_PREPARED_UPLOAD_IDS',inspect.getsource(prep.upload_allowed))

if __name__=='__main__':unittest.main(verbosity=2)
