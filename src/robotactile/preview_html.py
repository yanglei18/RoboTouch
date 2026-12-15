"""Self-contained, offline viewer for fixed-index observation evidence."""

import json
from collections.abc import Mapping
from typing import Any


def render_preview(document: Mapping[str, Any]) -> str:
    # Script data are not executable source; escape HTML delimiters even when a
    # task/condition name comes from an untrusted artifact.
    payload = json.dumps(document, ensure_ascii=True).replace("<", "\\u003c")
    return (
        r"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Tactile input replay</title><style>
body{font:15px system-ui;margin:24px;background:#101923;color:#e4edf5}
section{display:flex;flex-wrap:wrap;gap:16px}figure{margin:12px 0;width:240px}
img{width:230px;image-rendering:pixelated;background:#243445}pre{white-space:pre-wrap;
overflow-wrap:anywhere;background:#192735;padding:16px;border-radius:8px}
input{width:min(800px,85vw)}small{color:#afc1d3}button{margin-right:8px}
</style><h1>Tactile input evidence replay</h1>
<p id="title"></p><p><small>Frames are sampled at fixed indices. Delivery records, offline reconstructions, and measured model tensors
provide distinct evidence. These samples cannot establish task success or physical realism and do not form a complete video.</small></p>
<button id="previous">Previous frame</button><button id="next">Next frame</button>
<input id="frame" type="range" min="0" value="0"><h2 id="label"></h2>
<section id="images"></section><pre id="state"></pre>
<script id="evidence" type="application/json">"""
        + payload
        + r"""</script>
<script>
'use strict';
const data=JSON.parse(document.getElementById('evidence').textContent);
const slider=document.getElementById('frame'),frames=data.frames;
slider.max=String(Math.max(0,frames.length-1));
document.getElementById('title').textContent=String(data.condition||'Unnamed condition');
function draw(){
 const f=frames[Number(slider.value)]; if(!f)return;
 document.getElementById('label').textContent='delivery index '+f.index+' · '+f.usage;
 const panel=document.getElementById('images'); panel.replaceChildren();
 for(const side of ['clean','delivered','difference','model_input']){
  const sensors=f[side]?.sensors||{};
  for(const slot of ['left','right']){
   const s=sensors[slot]; if(!s)continue;
   const figure=document.createElement('figure'),caption=document.createElement('figcaption');
   caption.textContent=side+' / '+slot+' · '+(s.status||f[side].status||'captured delivery');
   figure.append(caption);
   if(s.image && /^images\/[0-9]+-(clean|delivered|difference|model_input)-(left|right)\.png$/.test(s.image)){
    const img=document.createElement('img');img.src=s.image;img.alt=side+' '+slot;figure.append(img);
   } else {const p=document.createElement('p');p.textContent='No payload or image evidence';figure.append(p);}
   panel.append(figure);
  }
 }
 document.getElementById('state').textContent=JSON.stringify({
  query_indices:f.query_indices, model_input_status:f.model_input?.status,
  dynamics:f.dynamics||{status:'unavailable'},
  delivered_provenance:Object.fromEntries(Object.entries(f.delivered.sensors)
   .map(([k,v])=>[k,v.source_metadata]))},null,2);
}
slider.addEventListener('input',draw);
for(const [id,step] of [['previous',-1],['next',1]])document.getElementById(id)
 .addEventListener('click',()=>{slider.value=String(Math.max(0,Math.min(frames.length-1,
 Number(slider.value)+step)));draw();});
draw();</script></html>"""
    )
