const BASE='https://cdn.jsdelivr.net/pyodide/v314.0.8/full/';
const progress=text=>self.postMessage({kind:'progress',text});
async function getLocal(path){const res=await fetch(new URL(path,import.meta.url),{cache:'no-store'});if(!res.ok)throw Error(path+' HTTP '+res.status);return new Uint8Array(await res.arrayBuffer());}
self.onmessage=async({data})=>{try{
 const t=performance.now();progress('Loading pinned Python runtime…');
 const {loadPyodide}=await import(BASE+'pyodide.mjs');const py=await loadPyodide({indexURL:BASE});await py.loadPackage('numpy');
 progress('Python and NumPy ready: '+((performance.now()-t)/1000).toFixed(3)+' s');
 const decoder=await getLocal('./wds_radar_decoder/nexrad_level2.py');
 const script=await getLocal('./wds_browser_adapter_probe.py');
 const adapter=await getLocal('./wds_uniform_adapter.py');
 py.FS.writeFile('/wds_uniform_adapter.py',adapter);
 await py.runPythonAsync("import sys; sys.path.insert(0, '/')");
 py.FS.writeFile('/nexrad_level2.py',decoder);py.FS.writeFile('/baseline_radar',new Uint8Array(data));
 progress('Comparing uniform-grid adapter with native full-reader baseline…');
 const output=await py.runPythonAsync(new TextDecoder().decode(script));const r=JSON.parse(output);self.postMessage({kind:'result',ok:r.match,text:JSON.stringify(r,null,2)});
 }catch(e){self.postMessage({kind:'error',text:String(e.stack||e)});}};
