const BASE='https://cdn.jsdelivr.net/pyodide/v314.0.8/full/';
const progress=text=>self.postMessage({kind:'progress',text});
async function getLocal(path){const res=await fetch(new URL(path,import.meta.url),{cache:'no-store'});if(!res.ok)throw Error(path+' HTTP '+res.status);return new Uint8Array(await res.arrayBuffer());}
self.onmessage=async({data})=>{try{
 const t=performance.now();progress('Loading pinned Python, NumPy and NetCDF4…');
 const {loadPyodide}=await import(BASE+'pyodide.mjs');const py=await loadPyodide({indexURL:BASE});await py.loadPackage(['numpy','netcdf4']);
 progress('Python ready: '+((performance.now()-t)/1000).toFixed(3)+' s');
 for(const [url,dest] of [['./wds_radar_decoder/nexrad_level2.py','/nexrad_level2.py'],['./wds_uniform_adapter.py','/wds_uniform_adapter.py'],['./scenario_converter.py','/scenario_converter.py'],['./wds_converter_probe.py','/wds_converter_probe.py']])py.FS.writeFile(dest,await getLocal(url));
 py.FS.writeFile('/baseline_radar',new Uint8Array(data.raw));py.FS.writeFile('/baseline.json',new Uint8Array(data.baseline));
 progress('Running unchanged WDS converter with standalone decoder…');
 const result=JSON.parse(await py.runPythonAsync("import sys, json; sys.path.insert(0, '/'); import wds_converter_probe as probe; json.dumps(probe.browser('/baseline_radar','/baseline.json','/scenario_converter.py','/nexrad_level2.py','/wds_uniform_adapter.py','/wds_experiment05.zip'),indent=2)"));
 let zip=null;if(result.match){zip=py.FS.readFile('/wds_experiment05.zip').slice().buffer;}
 self.postMessage({kind:'result',ok:result.match,text:JSON.stringify(result,null,2),zip},zip?[zip]:[]);
 }catch(e){self.postMessage({kind:'error',text:String(e.stack||e)});}};
