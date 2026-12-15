"""Uniform-grid browser adapter comparison against native Py-ART 2.3.0."""
import hashlib, importlib.util, pathlib, json, time, sys, gzip, bz2
import numpy as np
from wds_uniform_adapter import inspect_grid, adapter_summary

EXPECTED_DECODER = '59a81f8c26f04016123dca4a3757135e60781a28db2ba2c318e0f08dc228fc98'
EXPECTED_RAW = 'c0ccaa6673172b4a4424bb673128c52b44e7f6966253471504ef623b3bb82153'
REFERENCE = {
    'shape': {'rays':7920,'gates':1832,'sweeps':14},
    'range': {'first_m':2125.0,'last_m':459875.0,'spacing_m':[250.0], 'sha256':'7b642d254e40033202563470d5aec83cada3cdc54b5ea8e06074792b33f8c441'},
    'time_units': 'seconds since 2026-04-14T00:02:06Z',
    'altitude_m':948.0,
    'metadata_hashes': {
        'time':'01b22e9091eaa8d533b81572723a325615d3a7b2915514de4013c82c7e3b961d',
        'azimuth':'01e94ecc4df1515a7c94cad486ead7ca2964f3a564feae9b4c2773fe4bdd8d6e',
        'elevation':'8e1cbbeed3897e8b93eceb08282ae422be058aeca4cbd9a41476981fc36e2f34',
        'fixed_angle':'afe0f3d19f4c08e81c22cb30ec7a89497df71ca8ee19f8a3f2e1a66edf2a5168',
        'sweep_start_ray_index':'894c73e82bc298300f45d93d6638b7b2ca0f2d730c96c7ce1c89ba748a79f2b5',
        'sweep_end_ray_index':'9646ad5296f44b452a08f9ac74ad09ab8287a87b2bc7e6dee3d3d9730bf9defb'
    },
    'fields': {}
}
for name,valid,vh,mh in [
    ('clutter_filter_power_removed',399912,'69ac9e032ed337ba5cd2b52e6495bc8892fc0d2b21aa3bb4efafc17d5fb244af','0f9c39bc5a0e7e2a536ddcb8ce1e82144ece3fe37d12087a21416c1c258d0295'),
    ('reflectivity',1203682,'4918e156570c3b9530b1c9852167849a6603d4a5f47c9921e384b5ed2330a9db','9a2d633d9e347415946ecd49447abdc0aa1e6e4e943dab507a0cba7c8fec4f0c'),
    ('cross_correlation_ratio',696146,'f71b483c1f3aa84ad25791237498e0de7737fcbe6cdb2932291bfc82d2f3ab95','985f222144841c1403d5cbf1f8c919695a5fa898f15b05b6da498c995b98e4f1'),
    ('spectrum_width',580341,'cbacd67a07d91320a2ea0665e939f34524cca12603ede2ec0133e6696648f0bb','3526d7fe0df9cbdddf680db9e986f0ea6e257035c25dc23213f46d8bdc92e49f'),
    ('velocity',582120,'5885dcfb9e29aff81692cba2f38bd591399f1d6cb0884948595c4f8e581a3acb','3653f5fa258b9c7d515be816452af5da4c282306257f3111f5de4177546068f8'),
    ('differential_reflectivity',696146,'0d5531935f08f2a5073f52a80ea3fe8ae82be45e741b2085946f6b6ae8990859','985f222144841c1403d5cbf1f8c919695a5fa898f15b05b6da498c995b98e4f1'),
    ('differential_phase',696146,'f32c174415167bf4b9a75d8c9aa07861884b3b46bc20d061d435f8ea7be6dd1a','985f222144841c1403d5cbf1f8c919695a5fa898f15b05b6da498c995b98e4f1'),
]:
    REFERENCE['fields'][name]={'shape':[7920,1832],'valid':valid,'values_hash':vh,'mask_hash':mh}

def compare(actual):
    checks={k:actual.get(k)==REFERENCE[k] for k in ('shape','range','time_units','altitude_m')}
    checks['metadata_hashes']={k:actual.get('metadata_hashes',{}).get(k)==v for k,v in REFERENCE['metadata_hashes'].items()}
    checks['field_names']=set(actual.get('fields',{}))==set(REFERENCE['fields'])
    checks['fields']={name:{k:actual.get('fields',{}).get(name,{}).get(k)==v for k,v in expected.items()} for name,expected in REFERENCE['fields'].items()}
    return checks

def probe(decoder_path, raw):
    decoder_path,raw=pathlib.Path(decoder_path),pathlib.Path(raw)
    dh=hashlib.sha256(decoder_path.read_bytes()).hexdigest()
    rh=hashlib.sha256(raw.read_bytes()).hexdigest()
    if dh!=EXPECTED_DECODER or rh!=EXPECTED_RAW:
        raise ValueError('Baseline input or decoder hash mismatch')
    spec=importlib.util.spec_from_file_location('standalone_nexrad',decoder_path)
    decoder=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(decoder)
    start=time.perf_counter()
    with raw.open('rb') as h: magic=h.read(3)
    opener=gzip.open if magic.startswith(b'\x1f\x8b') else bz2.open if magic==b'BZh' else open
    with opener(raw,'rb') as h:
        nfile=decoder.NEXRADLevel2File(h)
        info,geometry=inspect_grid(nfile)
        groups=sorted({(g['first_m'],g['spacing_m']) for g in geometry})
        actual=adapter_summary(nfile,info,geometry)
    full='pyart' in sys.modules
    return {'match':actual==REFERENCE and not full,'adapter_seconds':round(time.perf_counter()-start,3),'python':sys.version.split()[0],'numpy':np.__version__,'raw_sha256':rh,'decoder_sha256':dh,'adapter_sha256':hashlib.sha256(pathlib.Path('/wds_uniform_adapter.py').read_bytes()).hexdigest(),'full_pyart_imported':full,'native_geometry_groups_m':groups,'common_grid_moment_cells':sum(v['shape'][0]*v['shape'][1] for v in actual['fields'].values()),'checks':compare(actual),'actual':actual}

if __name__ == '__main__':
    pass
# The worker evaluates the final expression separately from definitions.

json.dumps(probe("/nexrad_level2.py", "/baseline_radar"), indent=2)
