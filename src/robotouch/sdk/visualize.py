"""Standalone HTML inspection of a synthetic tactile stream."""

from __future__ import annotations

import base64
import json
from contextlib import closing
from pathlib import Path

import numpy as np

from robotouch import api
from robotouch.kernel.constants import SENSOR_SLOTS

from .demo import FPS, ContactSimulator, contact_assets
from .stream import TactileFault


def visualize(fault: str, output: Path) -> Path:
    """Write all synthetic ticks to a fresh offline HTML file and return its path."""
    output = Path(output)
    if output.suffix.lower() != ".html":
        raise ValueError("Choose an output file ending in .html")
    if output.exists():
        raise FileExistsError(output)

    rest, calibration = contact_assets()
    stream = TactileFault(fault, fps=FPS, rest=rest, spatial_calibration=calibration)
    images: dict[bytes, int] = {}

    def encode(rgb: np.ndarray | None) -> int | None:
        if rgb is None:
            return None
        return images.setdefault(rgb.tobytes(), len(images))

    frames = []
    with closing(ContactSimulator(rest)) as sim:
        sim.reset(api.PolicyEpisodeContext(
            "offline-preview", "demo_contact", 17, 17, "Hold the initial pose.", sim.action_spec
        ))
        signal = api.BackendSignal.RUNNING
        while True:
            sample = sim.observe()
            obs = sample.observation
            clean = np.stack([obs.sensor(s).payload for s in SENSOR_SLOTS])
            phases = [sample.provenance_for(s).phase.value for s in SENSOR_SLOTS]
            frame = stream(clean, phases=tuple(phases))
            frames.append({
                "index": frame.index,
                "time": obs.sensor("left").delivery_time_s,
                "phases": phases,
                "clean": [encode(rgb) for rgb in clean],
                "delivered": [encode(frame.left), encode(frame.right)],
                "sources": frame.sources,
                "indices": frame.source_indices,
            })
            if signal is not api.BackendSignal.RUNNING:
                break
            signal = sim.step(obs.proprio[:8])

    data = json.dumps({
        "fault": fault, "fps": FPS, "shape": clean.shape[1:],
        "frames": frames, "images": [base64.b64encode(b).decode("ascii") for b in images],
    }, separators=(",", ":")).replace("<", r"\u003c")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as handle:
        handle.write(_PAGE.replace("__DATA__", data))
    return output


_PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>RoboTouch · Synthetic preview</title>
<style>
*{box-sizing:border-box}
body{background:#101921;color:#ebf2f4;font:16px/1.45 system-ui;margin:3vh auto;padding:0 4%;max-width:960px}
h1{font-size:1.6rem;margin:0}p,figcaption{color:#b5c8d3;margin:.4rem 0}
section{display:grid;grid-template-columns:1fr 1fr;gap:1rem;margin:1rem 0}
figure{margin:0;min-width:0;padding:.7rem;background:#1b2a36;border-radius:.6rem}
canvas{display:block;width:min(100%,25vh);height:auto;image-rendering:pixelated;margin:auto}
figcaption{text-align:center;font-size:.88rem}strong,output{color:#81e8cf}
output{font-variant-numeric:tabular-nums}
input{width:100%;accent-color:#81e8cf;cursor:pointer}
button{background:#223847;color:inherit;border:1px solid #688797;border-radius:.4rem;
padding:.4rem .75rem;margin-right:.5rem;cursor:pointer}
</style>
<h1>RoboTouch · <span id="name"></span></h1>
<p id="intro"></p>
<output id="tick" for="slider"></output>
<input id="slider" type="range" min="0" step="1" aria-label="Delivery tick">
<button id="back">Previous</button><button id="next">Next</button>
<button id="change">Next difference</button>
<section id="panels"></section>
<p>Clean labels show contact phase. Delivered labels show physical source and source time.
A difference can be a pixel change, missing input or a change in source slot or tick.</p>
<script>
const {fault,fps,shape,frames,images}=__DATA__;
const get=id=>document.getElementById(id), slots=['left','right'];
const slider=get('slider'), [height,width]=shape;
get('name').textContent=fault;
get('intro').textContent='Synthetic contact · '+fps+' Hz · '+frames.length+' ticks · Fixed pose';
slider.max=frames.length-1;
const panels=['Clean','Delivered'].flatMap(kind=>slots.map(slot=>{
  const box=document.createElement('figure');
  const title=document.createElement('strong'), canvas=document.createElement('canvas');
  const label=document.createElement('figcaption');
  title.textContent=kind+' / '+slot;
  canvas.width=width; canvas.height=height;
  canvas.setAttribute('aria-label',title.textContent);
  box.append(title,canvas,label); get('panels').append(box);
  return (id,text)=>{
    label.textContent=id===null?'Absent':text;
    canvas.style.display=id===null?'none':'block';
    if(id===null) return;
    const rgb=atob(images[id]), ctx=canvas.getContext('2d');
    const pixels=ctx.createImageData(width,height);
    for(let i=0,j=0;i<rgb.length;i+=3,j+=4){
      pixels.data[j]=rgb.charCodeAt(i);
      pixels.data[j+1]=rgb.charCodeAt(i+1);
      pixels.data[j+2]=rgb.charCodeAt(i+2);
      pixels.data[j+3]=255;
    }
    ctx.putImageData(pixels,0,0);
  };
}));
const differs=f=>slots.some((slot,i)=>f.clean[i]!==f.delivered[i] ||
  f.sources[i]!==slot || f.indices[i]!==f.index);
const changes=frames.filter(differs).map(f=>f.index);
function show(index){
  slider.value=index;
  const f=frames[+slider.value];
  get('tick').textContent='Tick '+f.index+' / '+slider.max+' · '+f.time.toFixed(4)+' s · '+
    (differs(f)?'Different':'Same');
  get('back').disabled=f.index===0;
  get('next').disabled=f.index===frames.length-1;
  slots.forEach((slot,i)=>{
    panels[i](f.clean[i],f.phases[i]);
    const source=f.indices[i];
    const when=source===null?'unknown tick':'#'+source+' · '+frames[source].time.toFixed(4)+' s';
    panels[i+2](f.delivered[i],(f.sources[i]??'unknown source')+' · '+when);
  });
}
slider.oninput=()=>show(+slider.value);
get('back').onclick=()=>show(+slider.value-1);
get('next').onclick=()=>show(+slider.value+1);
get('change').disabled=!changes.length;
get('change').onclick=()=>show(changes.find(i=>i>+slider.value)??changes[0]);
show(changes[0]??0);
</script></html>
"""
