#!/usr/bin/env python3
"""Private, explicit S3 backup/restore for PUBLIC raw Level II radar caches only.

No API accepts bucket names, S3 keys, file paths, or AWS credentials from clients.
All AWS CLI calls explicitly use the dedicated wds-s3 profile. No deletion.
Only a verified, complete backup manifest makes a remote case discoverable.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

RAW_ID = re.compile(r'^[0-9a-f]{16}$')
SCAN = re.compile(r'^K[A-Z]{3}\d{8}_\d{6}(?:_V\d\d)?(?:\.gz)?$')
BUCKET = re.compile(r'^(?=.{3,63}$)[a-z0-9][a-z0-9.-]*[a-z0-9]$')
MAX_VOLUME = 300 * 1024**2
MAX_TOTAL = 3 * 1024**3
MAX_FILES = 220
PROFILE = 'wds-s3'
REGION = 'us-east-2'


def configuration():
    bucket = os.environ.get('WDS_S3_BUCKET', '').strip()
    if not BUCKET.fullmatch(bucket) or '..' in bucket or '.-' in bucket or '-.' in bucket:
        raise ValueError('WDS_S3_BUCKET is not configured with a valid S3 bucket name')
    return bucket


def aws(*args, timeout=120):
    """No shells, no implicit default profile and no credential diagnostics."""
    exe = shutil.which('aws') or str(Path.home() / '.local' / 'bin' / 'aws')
    result = subprocess.run([exe, '--profile', PROFILE, '--region', REGION,
                             '--no-cli-pager', *map(str, args)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, check=False)
    if result.returncode:
        # AWS CLI errors may contain identifiers; never echo raw stderr to the UI.
        raise ValueError(f'AWS storage request failed (exit {result.returncode}). '
                         'Check the private terminal, wds-s3 profile, and AWS login session.')
    return result.stdout


def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def _local_cache(cache_dir, case_id):
    if not isinstance(case_id,str) or not RAW_ID.fullmatch(case_id):
        raise ValueError('Invalid raw radar ID')
    if cache_dir.is_symlink():
        raise ValueError('Radar cache cannot be a symbolic link')
    root=cache_dir.resolve()
    p=root / case_id
    if p.is_symlink():
        raise ValueError('Raw radar cache cannot be a symbolic link')
    return p


def _validated_local(cache_dir, case_id):
    base=_local_cache(cache_dir,case_id)
    manifest_path=base/'raw_manifest.json'
    if manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size>256*1024:
        raise ValueError('Complete local raw manifest not found')
    manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
    vols=manifest.get('volumes',[])
    if manifest.get('scenarioId')!=case_id or manifest.get('status')!='RAW_DOWNLOADED_NOT_PLAYABLE' or not isinstance(vols,list) or not (1<=len(vols)<=MAX_FILES):
        raise ValueError('Local raw manifest identity, status, or scan list is invalid')
    if not isinstance(manifest.get('spec'),dict):raise ValueError('Local selection metadata missing')
    source=manifest['spec'].get('source')
    if not isinstance(source,str) or not re.fullmatch(r'K[A-Z]{3}',source):
        raise ValueError('Source radar missing')
    files=[];used=set();total=0
    for v in vols:
        if not isinstance(v,dict):raise ValueError('Invalid volume record')
        name=v.get('file');size=v.get('bytes')
        if not isinstance(name,str) or not SCAN.fullmatch(name) or not name.startswith(source):
            raise ValueError('Invalid raw scan name')
        if name in used or type(size) is not int or not (0<size<=MAX_VOLUME):
            raise ValueError('Duplicate or invalid raw scan size')
        used.add(name);total+=size
        path=base/'raw'/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size!=size:
            raise ValueError('Local raw scan missing, altered, or symbolic link: '+name)
        files.append({'name':name,'bytes':size,'sha256':sha256(path)})
    if total>MAX_TOTAL:raise ValueError('Raw cache exceeds 3 GB limit')
    return base,manifest,files


def _key(case_id,name):
    return f'raw/{case_id}/{name}'


def _put(bucket,key,path):
    aws('s3','cp',str(path),f's3://{bucket}/{key}', '--only-show-errors','--no-progress',timeout=900)


def _get(bucket,key,path):
    aws('s3','cp',f's3://{bucket}/{key}',str(path), '--only-show-errors','--no-progress',timeout=900)


def _read_remote_manifest(bucket,case_id):
    with tempfile.TemporaryDirectory(prefix='wds-cloud-meta-') as d:
        p=Path(d)/'manifest.json'
        _get(bucket,_key(case_id,'backup_manifest.json'),p)
        if p.stat().st_size>256*1024:raise ValueError('Cloud metadata is unexpectedly large')
        return json.loads(p.read_text(encoding='utf-8'))


def _check_backup(data,case_id):
    if not isinstance(data,dict) or data.get('schema')!='wds-public-raw-backup-v1' or data.get('rawId')!=case_id:
        raise ValueError('Cloud backup manifest identity is invalid')
    files=data.get('scans',[])
    if not isinstance(files,list) or not 1<=len(files)<=MAX_FILES or not isinstance(data.get('rawManifestSha256'),str):
        raise ValueError('Cloud backup file inventory invalid')
    if not re.fullmatch(r'[a-f0-9]{64}',data['rawManifestSha256']):raise ValueError('Invalid backup digest')
    total=0;names=set()
    for f in files:
        if not isinstance(f,dict):raise ValueError('Invalid cloud file entry')
        name=f.get('name');length=f.get('bytes');digest=f.get('sha256')
        if not isinstance(name,str) or not SCAN.fullmatch(name) or name in names:
            raise ValueError('Invalid or duplicate cloud file name')
        if type(length) is not int or not 0<length<=MAX_VOLUME or not isinstance(digest,str) or not re.fullmatch(r'[a-f0-9]{64}',digest):
            raise ValueError('Cloud length or checksum invalid')
        total+=length;names.add(name)
    if total>MAX_TOTAL:raise ValueError('Cloud radar archive exceeds 3 GB limit')
    return files


def _remote_exists(bucket,case_id):
    key=_key(case_id,'backup_manifest.json')
    result=json.loads(aws('s3api','list-objects-v2','--bucket',bucket,
                          '--prefix',key,'--max-keys','1','--output','json',timeout=60))
    return any(o.get('Key')==key for o in result.get('Contents',[]))


def backup(cache_dir,case_id,progress=lambda done,total,msg:None):
    """Write complete manifest LAST. Uploads never delete or replace local files."""
    bucket=configuration()
    base,raw_meta,files=_validated_local(cache_dir,case_id)
    # A completed backup should be immutable: never overwrite and create
    # unnecessary S3 versions. If the remote manifest exists, fail safely.
    existing = _read_remote_manifest(bucket,case_id) if _remote_exists(bucket,case_id) else None
    if existing is not None:
        _check_backup(existing,case_id)
        if existing['rawManifestSha256']==sha256(base/'raw_manifest.json') and existing['scans']==files:
            return {'rawId':case_id,'state':'already-backed-up','count':len(files)}
        raise ValueError('This raw ID already has a different complete S3 backup; refusing overwrite')
    for i,record in enumerate(files,1):
        path=base/'raw'/record['name']
        # Check for modifications since digest calculation.
        if path.stat().st_size!=record['bytes'] or sha256(path)!=record['sha256']:
            raise ValueError('Raw scan changed during upload')
        _put(bucket,_key(case_id,'scans/'+record['name']),path)
        progress(i,len(files)+2,f'Uploaded {i}/{len(files)} public radar scans')
    _put(bucket,_key(case_id,'raw_manifest.json'),base/'raw_manifest.json')
    progress(len(files)+1,len(files)+2,'Uploaded raw selection manifest')
    record={'schema':'wds-public-raw-backup-v1','rawId':case_id,
            'source':raw_meta['spec']['source'],
            'start':str(raw_meta['spec'].get('start',''))[:32],
            'end':str(raw_meta['spec'].get('end',''))[:32],
            'scanCount':len(files),'rawManifestSha256':sha256(base/'raw_manifest.json'),
            'scans':files}
    with tempfile.TemporaryDirectory(prefix='wds-cloud-upload-') as d:
        p=Path(d)/'backup_manifest.json'
        p.write_text(json.dumps(record,separators=(',',':')),encoding='utf-8')
        _put(bucket,_key(case_id,'backup_manifest.json'),p)
    progress(len(files)+2,len(files)+2,'Backup committed in private S3 bucket')
    return {'rawId':case_id,'state':'backed-up','count':len(files)}


def restore(cache_dir,case_id,progress=lambda done,total,msg:None):
    """Complete checksum verification before atomic rename; no overwrites."""
    bucket=configuration()
    dest=_local_cache(cache_dir,case_id)
    if dest.exists():raise ValueError('Local cache already exists. Restore will never overwrite it.')
    cache_dir.mkdir(parents=True,exist_ok=True)
    data=_read_remote_manifest(bucket,case_id)
    files=_check_backup(data,case_id)
    stage=Path(tempfile.mkdtemp(prefix='.wds-s3-restore-',dir=cache_dir))
    try:
        raw=stage/'raw';raw.mkdir()
        _get(bucket,_key(case_id,'raw_manifest.json'),stage/'raw_manifest.json')
        if (stage/'raw_manifest.json').stat().st_size>256*1024 or sha256(stage/'raw_manifest.json')!=data['rawManifestSha256']:
            raise ValueError('Raw manifest checksum mismatch')
        parsed=json.loads((stage/'raw_manifest.json').read_text(encoding='utf-8'))
        if parsed.get('scenarioId')!=case_id or parsed.get('status')!='RAW_DOWNLOADED_NOT_PLAYABLE' or not isinstance(parsed.get('volumes'),list):
            raise ValueError('Restored raw manifest identity invalid')
        if len(parsed['volumes'])!=len(files):raise ValueError('Restored scan count mismatch')
        expected={f['name']:f['bytes'] for f in files}
        manifest_files={v['file']:v['bytes'] for v in parsed['volumes'] if isinstance(v,dict) and isinstance(v.get('file'),str)}
        if manifest_files!=expected:raise ValueError('Restored raw inventory and cloud manifest disagree')
        for i,f in enumerate(files,1):
            out=raw/f['name']
            _get(bucket,_key(case_id,'scans/'+f['name']),out)
            if out.stat().st_size!=f['bytes'] or sha256(out)!=f['sha256']:
                raise ValueError('Cloud radar scan failed SHA-256 validation: '+f['name'])
            progress(i,len(files)+1,f'Verified {i}/{len(files)} radar scans')
        if dest.exists():raise ValueError('Local cache appeared during restore; refusing overwrite')
        stage.rename(dest)
        progress(len(files)+1,len(files)+1,'Restored radar cache is ready to prepare')
        return {'rawId':case_id,'state':'restored','count':len(files)}
    finally:
        if stage.exists():shutil.rmtree(stage,ignore_errors=True)


def local_cases(cache_dir):
    result=[]
    if cache_dir.exists():
        for child in cache_dir.iterdir():
            if not child.is_dir() or not RAW_ID.fullmatch(child.name):continue
            mf=child/'raw_manifest.json'
            if not mf.is_file() or mf.is_symlink():continue
            try:
                data=json.loads(mf.read_text(encoding='utf-8'))
                if data.get('scenarioId')!=child.name or data.get('status')!='RAW_DOWNLOADED_NOT_PLAYABLE':continue
                spec=data.get('spec',{})
                result.append({'id':child.name,'source':str(spec.get('source','')),
                               'start':str(spec.get('start','')),'scans':len(data.get('volumes',[]))})
            except (OSError,TypeError,ValueError):pass
    return sorted(result,key=lambda r:r['start'],reverse=True)[:40]


def remote_cases():
    bucket=configuration()
    try:
        body=json.loads(aws('s3api','list-objects-v2','--bucket',bucket,
                            '--prefix','raw/','--output','json',timeout=60))
    except (json.JSONDecodeError,UnicodeDecodeError):raise ValueError('Could not interpret cloud archive listing')
    result=[]
    for o in body.get('Contents',[]):
        key=str(o.get('Key',''))
        match=re.fullmatch(r'raw/([0-9a-f]{16})/backup_manifest\.json',key)
        if match:result.append({'id':match[1],'bytes':int(o.get('Size',0))})
    return sorted(result,key=lambda r:r['id'])[:100]
