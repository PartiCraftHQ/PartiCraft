# -*- coding: utf-8 -*-
"""Trusted exporter, executed by the installed Abaqus Python (2.7 or 3.x).

ODB remains the authoritative output. Element-nodal stress is averaged explicitly
for this preview and labelled accordingly; native integration point values remain in ODB.
"""
from __future__ import print_function
import io
import json
import math
import os
import sys
from odbAccess import openOdb
from abaqusConstants import ELEMENT_NODAL

def save(filename, data):
    # Abaqus 2022 may execute this file with its Python 2-compatible runtime,
    # where json.dumps returns a byte string while io.open(text) expects
    # unicode.  Writing UTF-8 bytes works on both the legacy and modern
    # embedded runtimes and keeps the manifest deterministic.
    payload = json.dumps(data,ensure_ascii=True,allow_nan=False)
    if not isinstance(payload, bytes):
        payload = payload.encode('utf-8')
    with open(filename,'wb') as stream:
        stream.write(payload)

root=sys.argv[1]
preview=os.path.join(root,'preview')
if not os.path.isdir(preview): os.makedirs(preview)
with io.open(os.path.join(root,'prepared.json'),'r',encoding='utf-8') as stream: model=json.load(stream)
odb=openOdb(path=os.path.join(root,'model.odb'),readOnly=True)
try:
    frames=[]; fields=[]
    for step_name in odb.steps.keys():
        step=odb.steps[step_name]
        for source in step.frames:
            # The public v1 adapter accepts one part, one static step only.
            n=len(model['nodes']); displacement=[None]*n; stress=[[] for _ in range(n)]
            if 'U' in source.fieldOutputs:
                for value in source.fieldOutputs['U'].values:
                    displacement[value.nodeLabel-1]=math.sqrt(sum(float(x)**2 for x in value.data))
            if 'S' in source.fieldOutputs:
                for value in source.fieldOutputs['S'].getSubset(position=ELEMENT_NODAL).values:
                    stress[value.nodeLabel-1].append(float(value.mises))
            values={}
            if all(v is not None for v in displacement): values['displacement_magnitude']=displacement
            if all(stress): values['von_mises']=[sum(v)/len(v) for v in stress]
            ranges={key:[min(value),max(value)] for key,value in values.items()}
            index=len(frames); filename='frame-%d.json'%index
            save(os.path.join(preview,filename),dict(frame_index=index,time=float(source.frameValue),time_unit='step',points=[],
                geometry=model['geometry'],mesh_fields={k:dict(association='node',values=v) for k,v in values.items()},ranges=ranges,bounding_box=model['geometry']['bounding_box']))
            frames.append(dict(frame_id=filename,time=float(source.frameValue),time_unit='step',fields=list(values.keys())))
    if not frames: raise RuntimeError('ODB has no readable frames')
    common=set(frames[-1]['fields'])
    for key,label,unit in [('displacement_magnitude','位移','m'),('von_mises','等效应力（节点平均）','Pa')]:
        if key in common: fields.append(dict(key=key,label=label,unit=unit,association='node'))
    save(os.path.join(preview,'manifest.json'),dict(fields=fields,frames=frames,phases=['solid'],representation='finite_element_surface',
        notes=['应力为单元节点值的节点平均；原始积分点应力保留于 ODB。']))
finally: odb.close()
