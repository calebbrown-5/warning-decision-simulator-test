"""Browser vs native Level II checksum experiment; no network or uploads."""
import bz2
import gzip
import hashlib
import importlib.util
import json
import pathlib
import sys
import time
import numpy as np

EXPECTED_DECODER = '59a81f8c26f04016123dca4a3757135e60781a28db2ba2c318e0f08dc228fc98'
EXPECTED_RAW = 'c0ccaa6673172b4a4424bb673128c52b44e7f6966253471504ef623b3bb82153'
BASELINE = {
    'REF': (14,10919520,1203682,'bd59c7915932c2bc5da039721f3f980d13de7c0f11397410fd9716f5604bd3fe','3ba27822ba9b9b7b90fd9bbc6318e17960dd79bf532c7a8075c3415c7ea72276'),
    'ZDR': (10,5574240,696146,'2000b0c97383502a85ab85f39f977b87525f0e583aeb114203c0b39718dfd491','cec1575ed6bc1b6fcfc6a915eb945c83261c29b16e94b938d5029fc1b7d84118'),
    'PHI': (10,5574240,696146,'2bd8c518de52b990bc4e3869c18933b5586d46dd01a268fd153522b536f0a615','cec1575ed6bc1b6fcfc6a915eb945c83261c29b16e94b938d5029fc1b7d84118'),
    'RHO': (10,5574240,696146,'f1a1d5196702c8c508bc354842a59b8201f3b7bbcccb049863e2360b955bc956','cec1575ed6bc1b6fcfc6a915eb945c83261c29b16e94b938d5029fc1b7d84118'),
    'CFP': (10,7486560,399912,'517a1388905b428b46345193951fa5d42efc7fd1719c04695df7bc967cc5c70b','7505a51b9e1050205f8abd928e857397223be5d3e480128f21fd1f550c2cd3b7'),
    'VEL': (10,5574240,582120,'7913d976aad4e8fd79e5c6c763f6186e38e880736add6b53e76fdc9830792e97','8357049ed1ad7b2244406ee3d05ecf075d91349c5e4a35fa9f88597937ba9441'),
    'SW': (10,5574240,580341,'cee1e181852d8bcc8e847d76e6c8c61843693c2c386c919ecb9e6e56a63a9bae','19b4d45a452ab5efe6f149024529ac93dcaeaddbd6ec8748b0e55fe22f9931a2'),
}
KEYS = ('scans','gates','valid','values_hash','mask_hash')

def probe(decoder_path, raw):
    decoder_path, raw = pathlib.Path(decoder_path), pathlib.Path(raw)
    dh = hashlib.sha256(decoder_path.read_bytes()).hexdigest()
    rh = hashlib.sha256(raw.read_bytes()).hexdigest()
    if dh != EXPECTED_DECODER or rh != EXPECTED_RAW:
        raise ValueError(f'Baseline input mismatch: decoder={dh}, radar={rh}')
    spec = importlib.util.spec_from_file_location('standalone_nexrad', decoder_path)
    decoder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(decoder)
    start = time.perf_counter()
    with raw.open('rb') as f:
        magic = f.read(3)
    opener = gzip.open if magic.startswith(b'\x1f\x8b') else bz2.open if magic == b'BZh' else open
    results = {}
    with opener(raw, 'rb') as handle:
        radar = decoder.NEXRADLevel2File(handle)
        location = list(radar.location())
        nscans = int(radar.nscans)
        vcp = int(radar.get_vcp_pattern())
        for scan in range(len(radar.scan_msgs)):
            if len(radar.scan_msgs[scan]) < 2:
                continue
            info = radar.scan_info([scan])[0]
            for moment, ngates in zip(info['moments'], info['ngates']):
                data = radar.get_data(moment, int(ngates), scans=[scan])
                values = np.asarray(np.ma.filled(data, 0), dtype='<f4')
                mask = np.ma.getmaskarray(data).astype('uint8')
                r = results.setdefault(moment, {'scans':0,'gates':0,'valid':0,'values_hash':hashlib.sha256(),'mask_hash':hashlib.sha256()})
                r['scans'] += 1
                r['gates'] += int(values.size)
                r['valid'] += int(data.count())
                r['values_hash'].update(values.tobytes())
                r['mask_hash'].update(mask.tobytes())
    for r in results.values():
        r['values_hash'] = r['values_hash'].hexdigest()
        r['mask_hash'] = r['mask_hash'].hexdigest()
    expected = {m:dict(zip(KEYS,v)) for m,v in BASELINE.items()}
    comparisons = {m: {k:results.get(m,{}).get(k)==v for k,v in fields.items()} for m,fields in expected.items()}
    metadata_match = location == [41.957942962646484,-100.57622528076172,948] and nscans==14 and vcp==212
    full_pyart = 'pyart' in sys.modules
    return {'match': bool(results==expected and metadata_match and not full_pyart), 'decoder_sha256':dh,'raw_sha256':rh,'python':sys.version.split()[0], 'numpy':np.__version__, 'decode_seconds':round(time.perf_counter()-start,3),'location':location,'scans':nscans,'vcp':vcp,'metadata_match':metadata_match,'full_pyart_imported':full_pyart,'moment_gate_values':sum(r['gates'] for r in results.values()),'checks':comparisons,'moments':results}

json.dumps(probe('/nexrad_level2.py','/baseline_radar'), indent=2)
