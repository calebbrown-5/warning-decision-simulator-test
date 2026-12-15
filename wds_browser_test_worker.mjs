// WDS research only. No external data, credentials, storage writes or telemetry.
const BASE = 'https://cdn.jsdelivr.net/pyodide/v314.0.8/full/';
let py;
const send = (type, payload = {}) => self.postMessage({type, ...payload});
const checks = [
  ['wasm', async () => {
    const bytes = Uint8Array.of(0,97,115,109,1,0,0,0);
    await WebAssembly.instantiate(bytes); return 'Minimal WebAssembly module executed in worker.';
  }],
  ['runtime', async () => {
    const {loadPyodide} = await import(BASE + 'pyodide.mjs');
    py = await loadPyodide({indexURL: BASE});
    return py.runPython('import sys; sys.version.split()[0]');
  }],
  ['python', async () => run(`import bz2, gzip, struct, hashlib, json
payload = struct.pack('>4096H', *range(4096))
assert bz2.decompress(bz2.compress(payload)) == payload
assert gzip.decompress(gzip.compress(payload)) == payload
assert struct.unpack('>H', payload[-2:])[0] == 4095
json.dumps({'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()})`)],
  ['numpy', async () => {await py.loadPackage('numpy'); return run(`import numpy as np, json
arr = np.arange(720 * 1832, dtype=np.float32).reshape(720, 1832)
assert arr.shape == (720, 1832)
assert float(arr[0, 5]) == 5
json.dumps({'version': np.__version__, 'gates': arr.size, 'array_MiB': round(arr.nbytes/1048576, 2)})`);}],
  ['scipy', async () => {await py.loadPackage('scipy'); return run(`import scipy, numpy as np, json
from scipy.ndimage import gaussian_filter
from scipy.interpolate import interp1d
x = np.zeros((128, 128), dtype=np.float32); x[64,64] = 1
z = gaussian_filter(x, 2)
assert abs(float(z.sum())-1) < 1e-5
assert abs(float(interp1d([0, 2], [0, 4])(1))-2) < 1e-8
json.dumps({'version': scipy.__version__, 'filter_sum': float(z.sum())})`);}],
  ['shapely', async () => {await py.loadPackage('shapely'); return run(`import shapely, json
from shapely.geometry import Point, Polygon
from shapely.affinity import translate
p = Polygon([(0,0),(2,0),(2,2),(0,2)])
q = translate(p, xoff=10, yoff=5)
assert q.contains(Point(11,6)) and q.area == p.area == 4
json.dumps({'version': shapely.__version__, 'translated_area': q.area})`);}],
  ['netcdf', async () => {await py.loadPackage('netcdf4'); return run(`import netCDF4, numpy as np, json, os
path = '/tmp/wds_synthetic_test.nc'
try:
    with netCDF4.Dataset(path, 'w', format='NETCDF4') as ds:
        ds.createDimension('gate', 4)
        ds.createVariable('reflectivity', 'f4', ('gate',))[:] = [0, 10, 20, 30]
    with netCDF4.Dataset(path) as ds:
        assert np.array_equal(ds.variables['reflectivity'][:], [0,10,20,30])
finally:
    if os.path.exists(path): os.remove(path)
json.dumps({'version': netCDF4.__version__, 'roundtrip': '4 synthetic gates'})`);}],
  ['geography', async () => {await py.loadPackage('pyproj'); return run(`import pyproj, numpy as np, json
from pyproj import Geod
g = Geod(ellps='WGS84')
# Synthetic radar sites; preserve surface range and bearing, not beam geometry.
az = np.repeat(np.arange(720, dtype=np.float64)*0.5, 1832)
r = np.tile(np.arange(1,1833,dtype=np.float64)*100,720)
lon, lat, _ = g.fwd(np.full_like(az,-100),np.full_like(az,40),az,r)
bearing, _, distance = g.inv(np.full_like(lon,-100),np.full_like(lat,40),lon,lat)
new_lon,new_lat,_ = g.fwd(np.full_like(az,-102),np.full_like(az,42),bearing,distance)
b2,_,d2 = g.inv(np.full_like(az,-102),np.full_like(az,42),new_lon,new_lat)
err = float(np.max(np.abs(d2-r)))
angle_err = float(np.max(np.abs((b2-az+180)%360-180)))
assert np.isfinite(new_lon).all() and np.isfinite(new_lat).all()
assert err < 0.01 and angle_err < 0.00001
json.dumps({'version': pyproj.__version__, 'gates': int(r.size), 'max_range_error_m': err, 'max_bearing_error_deg': angle_err, 'retained_arrays_MiB': round(sum(a.nbytes for a in (az,r,lon,lat,bearing,distance,new_lon,new_lat,b2,d2))/1048576,2)})`);}],
  ['pyart', async () => {
    await py.loadPackage('micropip');
    return run(`import micropip, json, sys
from importlib.metadata import version
await micropip.install('arm-pyart==2.3.0', deps=False)
json.dumps({'version': version('arm-pyart'), 'stage': 'Compatible wheel loaded; dependency resolution, import and radar decoding not tested', 'platform': sys.platform})`);
  }]
];
async function run(code) { return String(await py.runPythonAsync(code)); }
self.onmessage = async ({data}) => {
  if (data !== 'run') return;
  for (const [id, fn] of checks) {
    if (!py && !['wasm','runtime'].includes(id)) {send('result',{id,status:'SKIP',detail:'Python runtime unavailable',ms:0}); continue;}
    send('start',{id}); const t = performance.now();
    try {const detail=await fn(); send('result',{id,status:'PASS',detail:String(detail),ms:Math.round(performance.now()-t)});}
    catch(e){send('result',{id,status:'FAIL',detail:String(e?.message || e).slice(0,1800),ms:Math.round(performance.now()-t)});}
  }
  send('done');
};
