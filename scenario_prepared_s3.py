#!/usr/bin/env python3
"""Opt-in, private S3 archive for WDS *prepared* scenarios (not trainee results).

Prepared cases can contain non-public office information. Upload requires an
explicit server-side allowlist; restoring an existing approved archive does not.
One ZIP_STORED per case (moments are already .gz) plus a manifest committed last.
The existing scenario directory is never overwritten, deleted, or changed.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import zipfile

from scenario_s3 import RAW_ID, aws, configuration, sha256, _put, _get

MAX_FILES = 12000
MAX_BYTES = 12 * 1024**3
MAX_ONE_FILE = 1024**3
MAX_MANIFEST = 3 * 1024**2
REQUIRED = frozenset(('manifest.json', 'basemap_static.json', 'storm_reports.json', 'warning_geography.json'))
# Only known WDS prepared artifacts can be uploaded, never arbitrary files.
MOMENT_NAME = re.compile(r'^moments/[A-Za-z0-9_\-.]+\.gz$')
HEX = re.compile(r'^[0-9a-f]{64}$')
SCHEMA = 'wds-prepared-scenario-backup-v1'


def upload_allowed(case_id):
    """Only operator-reviewed case IDs, provided at backend startup, may upload."""
    entries = os.environ.get('WDS_S3_PREPARED_UPLOAD_IDS', '').split(',')
    return bool(isinstance(case_id,str) and RAW_ID.fullmatch(case_id)
                and case_id in {v.strip() for v in entries if RAW_ID.fullmatch(v.strip())})


def _root(root):
    root = Path(root)
    if root.is_symlink():
        raise ValueError('Prepared scenario root cannot be a symlink')
    return root


def _case(root, case_id):
    if not isinstance(case_id,str) or not RAW_ID.fullmatch(case_id):
        raise ValueError('Invalid prepared scenario ID')
    path = _root(root) / case_id
    if path.is_symlink():
        raise ValueError('Prepared scenario cannot be a symlink')
    return path


def _valid_name(name):
    return name in REQUIRED or bool(MOMENT_NAME.fullmatch(name))


def _metadata(case, case_id):
    file = case / 'manifest.json'
    if file.is_symlink() or not file.is_file() or file.stat().st_size > 16 * 1024**2:
        raise ValueError('Prepared manifest missing or exceeds size limit')
    obj = json.loads(file.read_text(encoding='utf-8'))
    if (not isinstance(obj,dict) or obj.get('scenario_id') != case_id
            or not isinstance(obj.get('volumes'),list) or not obj['volumes']
            or not isinstance(obj.get('geography'),dict)
            or not isinstance(obj.get('raw_scenario_id'),str)
            or not RAW_ID.fullmatch(obj['raw_scenario_id'])):
        raise ValueError('Prepared manifest identity or required metadata is invalid')
    return obj


def _inventory(root, case_id):
    case = _case(root, case_id)
    if not case.is_dir():
        raise ValueError('Prepared scenario directory does not exist')
    metadata = _metadata(case, case_id)
    result=[]; total=0; names=set()
    # rglob is not allowed to follow directory symlinks; explicitly reject
    # *all* unknown entries, including unrecognized local training notes.
    for file in sorted(case.rglob('*')):
        if file.is_symlink():
            raise ValueError('Prepared scenario contains a symlink; upload denied')
        relative = file.relative_to(case).as_posix()
        if file.is_dir():
            if relative != 'moments':
                raise ValueError('Unknown prepared directory; upload denied')
            continue
        if not file.is_file() or not _valid_name(relative) or relative in names:
            raise ValueError('Unexpected prepared artifact; upload denied: '+relative[:120])
        size=file.stat().st_size
        if not (0 < size <= MAX_ONE_FILE):
            raise ValueError('Prepared artifact size outside configured limits')
        total += size
        if total > MAX_BYTES or len(result) >= MAX_FILES:
            raise ValueError('Prepared scenario exceeds file count or size limit')
        names.add(relative)
        result.append({'name':relative,'bytes':size,'sha256':sha256(file)})
    if not REQUIRED.issubset(names) or not any(n.startswith('moments/') for n in names):
        raise ValueError('Prepared scenario is missing required artifacts or radar moments')
    return case, metadata, result, total


def _key(case_id,name):
    return f'prepared/{case_id}/{name}'


def _exists(bucket,case_id):
    key = _key(case_id,'backup_manifest.json')
    data = json.loads(aws('s3api','list-objects-v2','--bucket',bucket,
                          '--prefix',key,'--max-keys','1','--output','json',timeout=60))
    return any(x.get('Key')==key for x in data.get('Contents',[]))


def _manifest(bucket,case_id):
    with tempfile.TemporaryDirectory(prefix='wds-prepared-meta-') as temp:
        file=Path(temp)/'meta.json'
        _get(bucket,_key(case_id,'backup_manifest.json'),file)
        if file.stat().st_size > MAX_MANIFEST:
            raise ValueError('Remote prepared metadata exceeds safety limit')
        return json.loads(file.read_text(encoding='utf-8'))


def _check(data,case_id):
    if not isinstance(data,dict) or data.get('schema')!=SCHEMA or data.get('scenarioId')!=case_id:
        raise ValueError('Prepared backup manifest identity is invalid')
    files=data.get('files'); digest=data.get('archiveSha256'); size=data.get('archiveBytes')
    if (not isinstance(files,list) or not (5<=len(files)<=MAX_FILES)
            or not isinstance(digest,str) or not HEX.fullmatch(digest)
            or type(size) is not int or not (0 < size <= MAX_BYTES + 10 * 1024**2)):
        raise ValueError('Prepared backup manifest shape invalid')
    seen=set();total=0
    for record in files:
        if not isinstance(record,dict):
            raise ValueError('Invalid prepared backup file record')
        name=record.get('name');num=record.get('bytes');digest=record.get('sha256')
        if (not isinstance(name,str) or not _valid_name(name) or name in seen
                or type(num) is not int or not (0<num<=MAX_ONE_FILE)
                or not isinstance(digest,str) or not HEX.fullmatch(digest)):
            raise ValueError('Prepared backup has unsafe, duplicate or invalid file record')
        seen.add(name);total+=num
    if not REQUIRED.issubset(seen) or not any(n.startswith('moments/') for n in seen) or total>MAX_BYTES:
        raise ValueError('Prepared backup inventory is incomplete or too large')
    if data.get('totalBytes')!=total or data.get('fileCount')!=len(files):
        raise ValueError('Prepared backup totals disagree')
    return files


def backup(root,case_id,progress=lambda done,total,message:None):
    bucket=configuration()
    if not upload_allowed(case_id):
        raise ValueError('Prepared upload not approved: add this case ID to WDS_S3_PREPARED_UPLOAD_IDS after content review')
    case,metadata,files,total=_inventory(root,case_id)
    if _exists(bucket,case_id):
        existing=_manifest(bucket,case_id)
        _check(existing,case_id)
        if existing['files']==files:
            return {'scenarioId':case_id,'state':'already-backed-up','count':len(files)}
        raise ValueError('Existing prepared S3 backup differs; refusing to overwrite it')
    # Write a ZIP without recompressing .gz moment files. Keep all archive
    # entries relative to the case directory; never include the library plan.
    with tempfile.TemporaryDirectory(prefix='wds-prepared-upload-') as tmp:
        archive=Path(tmp)/'scenario.zip'
        with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as z:
            for i,record in enumerate(files,1):
                file=case/record['name']
                if file.is_symlink() or file.stat().st_size!=record['bytes']:
                    raise ValueError('Prepared file changed while building ZIP')
                z.write(file,arcname=record['name'],compress_type=zipfile.ZIP_STORED)
                if i==len(files) or i%100==0:
                    progress(i,len(files)+2,f'Packed {i}/{len(files)} prepared artifacts')
        if archive.stat().st_size>MAX_BYTES+10*1024**2:
            raise ValueError('Prepared ZIP exceeds size limit')
        # Check each staged ZIP entry against the original pre-archive SHA256.
        with zipfile.ZipFile(archive,'r') as z:
            for record in files:
                h=hashlib.sha256()
                with z.open(record['name']) as stream:
                    for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
                if h.hexdigest()!=record['sha256']:
                    raise ValueError('Prepared file changed while packaging ZIP')
        digest=sha256(archive)
        _put(bucket,_key(case_id,'scenario.zip'),archive)
        progress(len(files)+1,len(files)+2,'Uploaded prepared scenario ZIP')
        manifest={'schema':SCHEMA,'scenarioId':case_id,'rawScenarioId':metadata['raw_scenario_id'],
                  'archiveBytes':archive.stat().st_size,'archiveSha256':digest,
                  'totalBytes':total,'fileCount':len(files),'files':files}
        output=Path(tmp)/'backup_manifest.json'
        output.write_text(json.dumps(manifest,separators=(',',':')),encoding='utf-8')
        if output.stat().st_size>MAX_MANIFEST:
            raise ValueError('Prepared backup metadata exceeds safety limit')
        # Conditional commit: two facilitators cannot replace one another's
        # completed manifests even if they race after the initial check.
        aws('s3api','put-object','--bucket',bucket,
            '--key',_key(case_id,'backup_manifest.json'),
            '--body',str(output),'--if-none-match','*',timeout=120)
        progress(len(files)+2,len(files)+2,'Prepared backup committed in private S3')
    return {'scenarioId':case_id,'state':'backed-up','count':len(files)}


def restore(root,case_id,progress=lambda done,total,message:None):
    bucket=configuration()
    dest=_case(root,case_id)
    if dest.exists():
        raise ValueError('Prepared scenario already exists locally; restore will not overwrite it')
    root=_root(root)
    root.mkdir(parents=True,exist_ok=True)
    data=_manifest(bucket,case_id)
    files=_check(data,case_id)
    expected={x['name']:x for x in files}
    with tempfile.TemporaryDirectory(prefix='wds-prepared-download-') as tmp:
        archive=Path(tmp)/'scenario.zip'
        _get(bucket,_key(case_id,'scenario.zip'),archive)
        if archive.stat().st_size!=data['archiveBytes'] or sha256(archive)!=data['archiveSha256']:
            raise ValueError('Prepared ZIP failed SHA-256 integrity check')
        stage=Path(tempfile.mkdtemp(prefix='.wds-prepared-restore-',dir=root))
        try:
            with zipfile.ZipFile(archive,'r') as z:
                info=z.infolist()
                if len(info)!=len(files) or {x.filename for x in info}!=set(expected):
                    raise ValueError('Prepared ZIP entries do not match approved manifest inventory')
                for i,entry in enumerate(info,1):
                    rec=expected[entry.filename]
                    mode=(entry.external_attr>>16)
                    if (entry.is_dir() or entry.compress_type!=zipfile.ZIP_STORED
                            or (mode and stat.S_IFMT(mode) not in (0,stat.S_IFREG))
                            or entry.file_size!=rec['bytes']):
                        raise ValueError('Prepared ZIP contains an unsupported or unsafe entry')
                    outfile=stage/entry.filename
                    outfile.parent.mkdir(parents=True,exist_ok=True)
                    h=hashlib.sha256();count=0
                    with z.open(entry) as src, outfile.open('xb') as dst:
                        for chunk in iter(lambda:src.read(1024*1024),b''):
                            count+=len(chunk)
                            if count>rec['bytes']:
                                raise ValueError('Prepared ZIP entry exceeds declared length')
                            dst.write(chunk);h.update(chunk)
                    if count!=rec['bytes'] or h.hexdigest()!=rec['sha256']:
                        raise ValueError('Prepared ZIP entry failed SHA-256 check')
                    if i==len(info) or i%100==0:
                        progress(i,len(files)+1,f'Verified {i}/{len(files)} prepared artifacts')
            _metadata(stage,case_id)
            if dest.exists():
                raise ValueError('Local prepared scenario appeared during restore; refusing overwrite')
            # Linux Codespaces: renameat2 with RENAME_NOREPLACE is an atomic,
            # no-clobber directory move, including concurrent empty directories.
            _rename_no_replace(stage,dest)
            progress(len(files)+1,len(files)+1,'Prepared scenario restored and ready to open')
            return {'scenarioId':case_id,'state':'restored','count':len(files)}
        finally:
            if stage.exists():shutil.rmtree(stage,ignore_errors=True)


def _rename_no_replace(source,dest):
    """Never replace even an empty destination dir; require Linux renameat2."""
    import ctypes
    import errno
    libc=ctypes.CDLL(None,use_errno=True)
    renameat2=getattr(libc,'renameat2',None)
    if renameat2 is None:
        raise RuntimeError('No-overwrite directory rename not supported on this host')
    a=ctypes.c_char_p(os.fsencode(source));b=ctypes.c_char_p(os.fsencode(dest))
    rc=renameat2(ctypes.c_int(-100),a,ctypes.c_int(-100),b,ctypes.c_uint(1))
    if rc:
        err=ctypes.get_errno()
        if err==errno.EEXIST:raise ValueError('Prepared scenario already exists; refusing overwrite')
        raise OSError(err,os.strerror(err))


def local_cases(root):
    result=[]
    if not _root(root).is_dir():return result
    for case in sorted(Path(root).iterdir()):
        if case.is_symlink() or not case.is_dir() or not RAW_ID.fullmatch(case.name):continue
        try:
            metadata=_metadata(case,case.name)
            if all((case/n).is_file() and not (case/n).is_symlink() for n in REQUIRED):
                result.append({'id':case.name,'rawId':metadata['raw_scenario_id'],
                               'uploadAllowed':upload_allowed(case.name)})
        except (ValueError,OSError,KeyError,TypeError,json.JSONDecodeError):pass
    return result[:100]


def remote_cases():
    bucket=configuration();results=[];token=None
    while True:
        args=['s3api','list-objects-v2','--bucket',bucket,'--prefix','prepared/','--output','json']
        if token:args+=['--continuation-token',token]
        data=json.loads(aws(*args,timeout=60))
        for entry in data.get('Contents',[]):
            match=re.fullmatch(r'prepared/([0-9a-f]{16})/backup_manifest\.json',str(entry.get('Key','')))
            if match:results.append({'id':match[1]})
        token=data.get('NextContinuationToken')
        if not token or len(results)>1000:break
    return sorted(results,key=lambda r:r['id'])[:1000]
