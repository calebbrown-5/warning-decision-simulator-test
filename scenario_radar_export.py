"""Private, temporary native Level II ZIP exports. No S3 writes or case mutation."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, build_opener, HTTPRedirectHandler
import re, shutil, subprocess, zipfile
import scenario_s3 as raw

HOST = 'unidata-nexrad-level2.s3.amazonaws.com'
LEGACY_TOLERANCE = 10  # seconds: never choose between ambiguous archive matches

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def stamp(value):
    t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if t.utcoffset() != timedelta(0):
        raise ValueError('Original radar timestamps must be UTC')
    return t


def file_time(name, source):
    if not isinstance(name, str) or not raw.SCAN.fullmatch(name) or not name.startswith(source):
        raise ValueError('Invalid original Level II filename')
    return datetime.strptime(name[4:19], '%Y%m%d_%H%M%S').replace(tzinfo=timezone.utc)


def case_details(metadata):
    source = metadata.get('source_radar') or metadata.get('provenance', {}).get('source_radar') or metadata.get('radar')
    if not isinstance(source, str) or not re.fullmatch(r'K[A-Z]{3}', source):
        raise ValueError('Original source radar is missing')
    times = [stamp(v['volume_start_utc']) for v in metadata['volumes']]
    if not 1 <= len(times) <= raw.MAX_FILES or times != sorted(set(times)) or times[-1]-times[0] > timedelta(hours=6):
        raise ValueError('Invalid original radar volume timeline')
    exact = metadata.get('source_level2_files')
    if exact is not None:
        if not isinstance(exact, list) or len(exact) != len(times):
            raise ValueError('Original scan inventory is incomplete')
        names = set()
        for rec in exact:
            name = rec['file']; file_time(name, source)
            if name in names or type(rec['bytes']) is not int or not 0 < rec['bytes'] <= raw.MAX_VOLUME:
                raise ValueError('Invalid original scan inventory')
            names.add(name)
        if sum(r['bytes'] for r in exact) > raw.MAX_TOTAL:
            raise ValueError('Original scan inventory exceeds size limit')
    return source, times, exact


def select_records(records, source, times, exact):
    """Require exact names/sizes for new cases; unique time match for legacy cases."""
    by_name = {}
    for rec in records:
        name = rec['file']; file_time(name, source)
        if name in by_name or type(rec['bytes']) is not int or not 0 < rec['bytes'] <= raw.MAX_VOLUME:
            raise ValueError('Duplicate or invalid Level II record')
        by_name[name] = rec
    if exact is not None:
        chosen = []
        for r in exact:
            candidate = by_name.get(r['file'])
            if candidate is None or candidate['bytes'] != r['bytes']:
                raise ValueError('Original Level II filename or size not available')
            chosen.append(candidate)
    else:
        chosen = []
        for t in times:
            matches = [r for name,r in by_name.items() if abs((file_time(name,source)-t).total_seconds()) <= LEGACY_TOLERANCE]
            if len(matches) != 1:
                raise ValueError('Legacy source scan match missing or ambiguous; use manual archive discovery')
            chosen.append(matches[0])
    if len({r['file'] for r in chosen}) != len(times) or sum(r['bytes'] for r in chosen) > raw.MAX_TOTAL:
        raise ValueError('Original scan selection is duplicate or exceeds size limit')
    return chosen


def public_records(source,times,exact,list_archive):
    stamps = [file_time(r['file'],source) for r in exact] if exact is not None else times
    spec = {'source':source,'start':min(stamps)-timedelta(seconds=LEGACY_TOLERANCE),
            'end':max(stamps)+timedelta(seconds=LEGACY_TOLERANCE)}
    rows = list_archive(spec)
    records=[]
    for row in rows:
        name = row['key'].rsplit('/',1)[-1]
        ts = file_time(name,source)
        if row['key'] != f'{ts:%Y/%m/%d}/{source}/{name}':
            raise ValueError('Unexpected public archive key')
        records.append({'file':name,'bytes':row['bytes'],'key':row['key']})
    return select_records(records,source,times,exact)


def fetch_public(record, output):
    opener=build_opener(NoRedirect())
    request=Request('https://'+HOST+'/'+quote(record['key'],safe='/'),headers={'User-Agent':'WDS-Training-Level-II-Export/3.35.3'})
    count=0
    with opener.open(request,timeout=120) as src, output.open('xb') as dst:
        for chunk in iter(lambda:src.read(1024*1024),b''):
            count+=len(chunk)
            if count>record['bytes']:raise ValueError('Public archive file exceeds announced size')
            dst.write(chunk)
    if count!=record['bytes']:raise ValueError('Public archive file size mismatch')


def build_zip(metadata,cache_dir,work,list_archive,progress=lambda d,t,m:None):
    """Return only native scans; temporary directory is owned by the caller."""
    source,times,exact=case_details(metadata)
    raw_id=metadata['raw_scenario_id']
    if not raw.RAW_ID.fullmatch(raw_id):raise ValueError('Invalid source raw ID')
    work=Path(work); cache_dir=Path(cache_dir)
    base=raw._local_cache(cache_dir,raw_id)
    mode='local cache'
    if base.exists():
        if (base/'raw').is_symlink():raise ValueError('Raw cache directory cannot be a symlink')
        base,manifest,files=raw._validated_local(cache_dir,raw_id)
        if manifest['spec']['source']!=source:raise ValueError('Cached source radar mismatch')
        rows=[{'file':r['name'],'bytes':r['bytes'],'sha256':r['sha256']} for r in files]
        selected=select_records(rows,source,times,exact)
    else:
        # If the optional private archive is unavailable, the approved public
        # archive is still usable. A known backup that fails verification does
        # not silently fall back to another data source.
        progress(0,len(times),'Checking optional private raw archive')
        try:
            bucket=raw.configuration(); exists=raw._remote_exists(bucket,raw_id)
        except (ValueError,OSError,subprocess.TimeoutExpired):
            exists=False
        if exists:
            mode='private S3'; restore_root=work/'raw_restore'
            raw.restore(restore_root,raw_id,lambda d,t,m:progress(d,t,m))
            base,manifest,files=raw._validated_local(restore_root,raw_id)
            if manifest['spec']['source']!=source:raise ValueError('Restored source radar mismatch')
            selected=select_records([{'file':r['name'],'bytes':r['bytes'],'sha256':r['sha256']} for r in files],source,times,exact)
        else:
            mode='public archive'; progress(0,len(times),'Finding original Level II scans in public archive')
            selected=public_records(source,times,exact,list_archive)
            base=None
    total=sum(r['bytes'] for r in selected)
    if shutil.disk_usage(work).free < total + max(r['bytes'] for r in selected) + 32*1024**2:
        raise ValueError('Insufficient temporary disk space for Level II export')
    archive=work/'level2.zip'
    progress(0,len(selected),f'Packaging {len(selected)} scans ({total/1024**2:.1f} MiB) from {mode}')
    with zipfile.ZipFile(archive,'x',compression=zipfile.ZIP_STORED,allowZip64=True) as z:
        for i,r in enumerate(selected,1):
            if base is None:
                path=work/r['file']; fetch_public(r,path)
            else:
                path=base/'raw'/r['file']
            if path.is_symlink() or path.stat().st_size!=r['bytes']:
                raise ValueError('Raw scan changed during export')
            z.write(path,arcname=r['file'])
            if base is None:path.unlink()
            progress(i,len(selected),f'Packed {i}/{len(selected)} native scans from {mode}')
    # Validate the actual ZIP and confirm local/S3 content matches its digest.
    import hashlib
    with zipfile.ZipFile(archive) as z:
        for rec in selected:
            h=hashlib.sha256()
            with z.open(rec['file']) as f:
                for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
            if rec.get('sha256') and h.hexdigest()!=rec['sha256']:
                raise ValueError('Exported scan checksum changed')
    return {'source':source,'count':len(selected),'bytes':total,'mode':mode,
            'legacy':exact is None,'filename':f'WDS_{source}_{times[0]:%Y%m%d_%H%M}_LevelII.zip'}
