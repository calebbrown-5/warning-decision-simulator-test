"""Experiment 05: production converter parity, one known uniform-grid volume.
Native mode uses full Py-ART. Browser mode uses a narrow experimental shim.
No scenario publication, AWS access, or reference geography generation.
"""
import argparse, bz2, gzip, hashlib, importlib.util, json, shutil, sys, tempfile, time, types, zipfile
from pathlib import Path

RAW_NAME='KLNX20260414_000206_V06'
RAW_SHA='c0ccaa6673172b4a4424bb673128c52b44e7f6966253471504ef623b3bb82153'
DECODER_SHA='59a81f8c26f04016123dca4a3757135e60781a28db2ba2c318e0f08dc228fc98'
ADAPTER_SHA='44aca7e264f1e2a2d7904cef8c5a37ab92f7d718709a5decf2682b405c277717'
CASE_SPEC={'source':'KLNX','destination':'KOAX','wfo':'OAX'}
SCHEMA='wds-converter-parity-probe-v1'

def sha(b): return hashlib.sha256(b).hexdigest()
def file_sha(p): return sha(Path(p).read_bytes())
def canon(x): return json.dumps(x, sort_keys=True, separators=(',',':'), ensure_ascii=True, allow_nan=False).encode()

def check_raw(p):
    if p.stat().st_size!=5077363 or file_sha(p)!=RAW_SHA: raise ValueError('Wrong reference radar file')

def setup_raw(raw, work):
    cache=work/'cache'; (cache/'raw').mkdir(parents=True)
    shutil.copyfile(raw,cache/'raw'/RAW_NAME)
    return {'_base':str(cache),'spec':dict(CASE_SPEC),'volumes':[{'file':RAW_NAME,'bytes':raw.stat().st_size}]}

def digest_gzip(path):
    h=hashlib.sha256(); size=0
    with gzip.open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):
            size+=len(chunk); h.update(chunk)
    return {'bytes':size,'sha256':h.hexdigest()}

def describe(manifest, stage):
    files={p.relative_to(stage).as_posix():digest_gzip(p) for p in sorted((stage/'moments').glob('*.gz'))}
    expected=set(); counts={}
    for v in manifest['volumes']:
        for s in v['sweeps']:
            for name,m in s['moments'].items():
                expected.update((m['path'],m['quality_path'])); counts[name]=counts.get(name,0)+1
                cells=m['shape'][0]*m['shape'][1]
                if files[m['path']]['bytes']!=4*cells or files[m['quality_path']]['bytes']!=cells:
                    raise ValueError('Unexpected decompressed file size')
    if set(files)!=expected or not files: raise ValueError('Manifest and output inventory differ')
    return {'manifest_sha256':sha(canon(manifest)),'files':files,'sweeps':sum(len(v['sweeps']) for v in manifest['volumes']), 'moments':counts}

def native(raw, output):
    from importlib.metadata import version
    if version('arm-pyart')!='2.3.0': raise ValueError('Expected Py-ART 2.3.0')
    import scenario_backend, scenario_converter
    check_raw(raw)
    site=next(s for s in scenario_backend.catalog()['radars'] if s['id']==CASE_SPEC['destination'])
    with tempfile.TemporaryDirectory(prefix='wds-converter-native-') as td:
        work=Path(td); stage=work/'out'; data=setup_raw(raw,work)
        t=time.perf_counter(); manifest=scenario_converter.convert_cached(data,stage,lambda *a: print(*a))
        elapsed=round(time.perf_counter()-t,3)
        result={'schema':SCHEMA,'raw_sha256':RAW_SHA,'converter_sha256':file_sha(scenario_converter.__file__), 'spec':CASE_SPEC,'site':{k:site[k] for k in ('id','lat','lon')},'native_seconds':elapsed,'reference':describe(manifest,stage)}
    with output.open('x',encoding='utf-8') as f: json.dump(result,f,indent=2)
    print('Native baseline:',output,'| seconds:',elapsed,'| files:',len(result['reference']['files']),'| moment sweeps:',result['reference']['moments'])

class SweepField:
    """Only the exact sweep slicing interface used by scenario_converter."""
    def __init__(self,nfile,moment,ranges,bounds,available):
        self.nfile=nfile; self.moment=moment; self.ranges=ranges; self.bounds=bounds; self.available=available
    def __getitem__(self,key):
        import numpy as np
        if not isinstance(key,tuple) or len(key)!=2 or not isinstance(key[0],slice) or key[0].step is not None or key[1]!=slice(None):
            raise ValueError('Unsupported field access')
        start,end=key[0].start,key[0].stop
        si=self.bounds.get((start,end))
        if si is None: raise ValueError('Requested slice is not an entire sweep')
        if si not in self.available: return np.ma.masked_all((end-start,self.ranges),dtype='float32')
        a=self.nfile.get_data(self.moment,self.ranges,scans=[si])
        if a.shape!=(end-start,self.ranges): raise ValueError('Unexpected sweep shape')
        return a

def make_radar(nfile):
    import numpy as np
    from wds_uniform_adapter import inspect_grid,FIELDS
    info,geometry=inspect_grid(nfile)
    groups={(g['first_m'],g['spacing_m']) for g in geometry}
    if len(groups)!=1: raise ValueError('Mixed geometry unsupported in experiment 05')
    start,step=next(iter(groups))
    end=max(start+step*(int(s['ngates'][0])-.5) for s in info)
    ranges=np.arange(start,end,step,dtype='float32')
    if not 2<=len(ranges)<=7000 or any(g['gates']>len(ranges) for g in geometry): raise ValueError('Invalid common range grid')
    counts=[int(s['nrays']) for s in info]
    if any(n<=0 or n*len(ranges)>12_000_000 for n in counts): raise ValueError('Unsafe sweep size')
    ends=np.cumsum(counts,dtype='int32'); starts=np.cumsum([0]+counts[:-1],dtype='int32')
    bounds={(int(a),int(b)):i for i,(a,b) in enumerate(zip(starts,ends))}
    t0,times=nfile.get_times(); units='seconds since '+t0.strftime('%Y-%m-%dT%H:%M:%SZ')
    fixed=np.array([x-360.0 if x>180 else x for x in nfile.get_target_angles()],dtype='float32')
    az=nfile.get_azimuth_angles(); el=nfile.get_elevation_angles().astype('float32')
    if len(fixed)!=len(counts) or any(len(a)!=sum(counts) for a in (times,az,el)): raise ValueError('Metadata length mismatch')
    r=types.SimpleNamespace(nsweeps=len(counts),fields={})
    for key,a in [('time',times),('azimuth',az),('elevation',el),('fixed_angle',fixed),('sweep_start_ray_index',starts),('sweep_end_ray_index',ends-1),('range',ranges),('altitude',np.asarray([nfile.location()[2]]))]: setattr(r,key,{'data':a})
    r.time['units']=units
    for m in sorted({g['moment'] for g in geometry}):
        r.fields[FIELDS[m]]={'data':SweepField(nfile,m,len(ranges),bounds,{g['scan'] for g in geometry if g['moment']==m})}
    return r

def browser(raw, baseline_path, converter_path, decoder_path, adapter_path, zip_path):
    raw,baseline_path,converter_path,decoder_path,adapter_path,zip_path=map(Path,(raw,baseline_path,converter_path,decoder_path,adapter_path,zip_path))
    check_raw(raw); b=json.loads(baseline_path.read_text())
    if b['schema']!=SCHEMA or b['raw_sha256']!=RAW_SHA or b['spec']!=CASE_SPEC: raise ValueError('Wrong native baseline')
    if file_sha(converter_path)!=b['converter_sha256'] or file_sha(decoder_path)!=DECODER_SHA or file_sha(adapter_path)!=ADAPTER_SHA: raise ValueError('Source hash mismatch')
    site=b['site'];
    if site['id']!=CASE_SPEC['destination'] or not (24<=float(site['lat'])<=51 and -126<=float(site['lon'])<=-66): raise ValueError('Invalid destination site')
    if any(k in sys.modules for k in ('pyart','scenario_backend','scenario_converter')): raise ValueError('Fresh worker required')
    def load(name,path):
        spec=importlib.util.spec_from_file_location(name,path); mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod
    decoder=load('standalone_nexrad',decoder_path)
    converter=load('wds_experiment_converter',converter_path)
    # Inject only the two interfaces used by the unchanged production converter.
    fake=types.ModuleType('pyart'); backend=types.ModuleType('scenario_backend')
    backend.catalog=lambda:{'radars':[site]}
    def read(path):
        with open(path,'rb') as h: magic=h.read(3)
        opener=gzip.open if magic.startswith(b'\x1f\x8b') else bz2.open if magic==b'BZh' else open
        with opener(path,'rb') as h: return make_radar(decoder.NEXRADLevel2File(h))
    fake.io=types.SimpleNamespace(read_nexrad_archive=read)
    sys.modules['pyart']=fake; sys.modules['scenario_backend']=backend
    try:
        with tempfile.TemporaryDirectory(prefix='wds-converter-browser-') as td:
            work=Path(td); stage=work/'out'; data=setup_raw(raw,work)
            t=time.perf_counter(); manifest=converter.convert_cached(data,stage,lambda *a:None); elapsed=round(time.perf_counter()-t,3)
            actual=describe(manifest,stage); ref=b['reference']; match=actual==ref
            mismatch=sorted(k for k in set(actual['files'])|set(ref['files']) if actual['files'].get(k)!=ref['files'].get(k))
            if match:
                with zipfile.ZipFile(zip_path,'w',compression=zipfile.ZIP_STORED) as z:
                    z.writestr('manifest.json',canon(manifest))
                    for name in sorted(actual['files']): z.write(stage/name,name)
            return {'match':match,'manifest_match':actual['manifest_sha256']==ref['manifest_sha256'],'file_count':len(actual['files']),'reference_file_count':len(ref['files']),'file_matches':len(set(actual['files'])&set(ref['files']))-sum(k in actual['files'] and k in ref['files'] for k in mismatch),'mismatches':mismatch,'sweeps':actual['sweeps'],'moments':actual['moments'],'native_converter_seconds':b['native_seconds'],'browser_converter_seconds':elapsed,'source':CASE_SPEC['source'],'destination':CASE_SPEC['destination'],'full_pyart_loaded':False,'shim_used':True,'zip_bytes':zip_path.stat().st_size if match else 0}
    finally:
        del sys.modules['pyart']; del sys.modules['scenario_backend']

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('raw',type=Path); p.add_argument('output',type=Path); a=p.parse_args(); native(a.raw,a.output)
