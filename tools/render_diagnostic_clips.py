"""Render saved diagnostic RAW pairs and detector labels after a stopped job."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from beanoflight.source import _raw_single_green_plane


def render(directory, white_point=128):
    directory=Path(directory)
    manifest=json.loads((directory/'manifest.json').read_text())
    output=directory/'review';output.mkdir(exist_ok=True)
    with np.load(directory/'context.npz',allow_pickle=False) as context:
        right_lut=context['camr_stored_lut'].copy()
    rendered={}
    for frame in manifest['frames']:
        with np.load(directory/frame['path'],allow_pickle=False) as arrays:
            left=arrays['caml_green']
            right=_raw_single_green_plane(arrays['camr_raw'],right_lut)
            labels=arrays['caml_labels']
            views=[cv2.cvtColor(cv2.convertScaleAbs(x,alpha=255/white_point),cv2.COLOR_GRAY2BGR)
                   for x in (left,right,left)]
            mask=labels>0
            views[2][mask]=(.35*views[2][mask]+.65*np.array([30,30,255])).astype(np.uint8)
            sy,sx=left.shape[0]/arrays['caml_raw'].shape[0],left.shape[1]/arrays['caml_raw'].shape[1]
            for detection in frame['detections']:
                x,y,w,h=detection['bbox_px']
                cv2.rectangle(views[0],(round(x*sx),round(y*sy)),(round((x+w)*sx),round((y+h)*sy)),(30,230,30),1)
            for track in frame['tracks']:
                if not track['observed_on_this_frame']:continue
                x,y=track['centroid_px'];point=(round(x*sx),round(y*sy))
                cv2.putText(views[0],str(track['bean_sequence']),(point[0]+5,point[1]-5),
                            cv2.FONT_HERSHEY_SIMPLEX,.48,(255,255,0),1,cv2.LINE_AA)
            strip=np.concatenate(views,axis=1)
            header=np.zeros((48,strip.shape[1],3),np.uint8)
            for text,x in [('CamL: accepted detections and observed track IDs',8),
                           ('CamR: green-plane RAW view',left.shape[1]+8),
                           ('CamL: all segmented foreground, before size filtering',2*left.shape[1]+8)]:
                cv2.putText(header,text,(x,18),cv2.FONT_HERSHEY_SIMPLEX,.42,(235,235,235),1,cv2.LINE_AA)
            cv2.putText(header,f"Reader frame {frame['frame_index']} | CamR sequence {frame['right_frame_sequence']} | display range 0-{white_point}",
                        (8,40),cv2.FONT_HERSHEY_SIMPLEX,.45,(235,235,235),1,cv2.LINE_AA)
            combined=np.concatenate((header,strip),axis=0)
            filename=f"frame-{frame['frame_index']:08d}.png"
            assert cv2.imwrite(str(output/filename),combined,[cv2.IMWRITE_PNG_COMPRESSION,1])
            rendered[frame['frame_index']]=filename
    clips=[]
    for clip in manifest['clips']:
        indices=clip['saved_frame_indices']
        if not indices:continue
        selection=np.linspace(0,len(indices)-1,min(6,len(indices)),dtype=int)
        sheets=[]
        for index in selection:
            image=cv2.imread(str(output/rendered[indices[index]]))
            sheets.append(cv2.resize(image,(1092,round(image.shape[0]/2)),interpolation=cv2.INTER_AREA))
        overview=f"clip-{clip['id']:02d}.png"
        assert cv2.imwrite(str(output/overview),np.concatenate(sheets,axis=0))
        clips.append(dict(clip,images=[rendered[i] for i in indices],overview=overview))
    data=json.dumps(clips).replace('<','\\u003c')
    document='''<!doctype html><meta charset="utf-8"><title>Beano diagnostic clips</title>
<style>body{font:16px system-ui;background:#152029;color:#eee;margin:20px}button,select,input{font:inherit;margin:8px}img{max-width:100%;height:auto}pre{white-space:pre-wrap}a{color:#8ce}</style>
<h1>Beano diagnostic clips</h1><p>Green boxes: accepted CamL detections. Cyan numbers: observed track IDs. Red mask: segmented foreground before size filtering. Display brightness is stretched for inspection; use numerical data for colour.</p>
<select id="clip"></select><button id="previous">Previous frame</button><button id="next">Next frame</button><button id="play">Play slowly</button><input id="frame" type="range" min="0"><span id="label"></span><p id="detail"></p><img id="image"><pre id="meta"></pre>
<script>const clips=CLIPS;const pick=document.getElementById('clip'),slider=document.getElementById('frame');let timer=null;
clips.forEach((c,i)=>{let o=document.createElement('option');o.value=i;o.textContent=`Clip ${c.id}: ${c.kind}, bean ${c.bean_sequence??'reference'}`;pick.append(o)});
function show(){let c=clips[+pick.value];if(!c)return;let f=+slider.value;document.getElementById('image').src=c.images[f];document.getElementById('label').textContent=`${f+1}/${c.images.length}`;document.getElementById('detail').textContent=`Target: ${c.bean_sequence??'reference passage'} — ${JSON.stringify(c.details)} — ${c.complete?'complete requested window':'partial window'}`;document.getElementById('meta').textContent=JSON.stringify(c,null,2)}
function choose(){slider.max=clips[+pick.value].images.length-1;slider.value=0;show()}function step(delta){slider.value=(+slider.value+delta+(+slider.max+1))%(+slider.max+1);show()}
pick.onchange=choose;slider.oninput=show;document.getElementById('previous').onclick=()=>step(-1);document.getElementById('next').onclick=()=>step(1);document.getElementById('play').onclick=()=>{if(timer){clearInterval(timer);timer=null}else timer=setInterval(()=>step(1),350)};document.onkeydown=e=>{if(e.key==='ArrowRight')step(1);if(e.key==='ArrowLeft')step(-1)};if(clips.length)choose();</script>'''
    (output/'index.html').write_text(document.replace('CLIPS',data))
    print(json.dumps({'review':str(output/'index.html'),'frame_pairs':len(rendered),
                      'clips':[{'id':c['id'],'kind':c['kind'],'bean_sequence':c['bean_sequence'],
                                'overview':str(output/c['overview'])} for c in clips]},indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--white-point',type=int,default=128)
    args=parser.parse_args()
    if not 1<=args.white_point<=255:parser.error('white point must be 1–255')
    render(args.directory,args.white_point)
