import csv
import json
import math
from tianix_fem import CAPABILITIES, mapdl_input, prepare_model
from tianix_fem.discovery import discover

class MapdlAdapter:
    id='mapdl'
    label='Ansys Mechanical APDL'
    capabilities={**CAPABILITIES, 'modules':['Mechanical APDL'], 'result_reader':'trusted APDL nodal export'}
    def discover(self, paths): return discover(self.id, paths)
    def prepare(self, source, directory):
        model=prepare_model(source)
        (directory/'model.dat').write_text(mapdl_input(model),encoding='ascii')
        (directory/'prepared.json').write_text(json.dumps(model),encoding='utf8')
        return model
    def execute(self, installation, directory, run, progress):
        progress('正在检查输入与求解许可')
        run([installation.executable,'-b','-np','1','-j','model','-i','model.dat','-o','model.out'],directory,'solver.log',180)
        progress('正在读取位移和应力结果')
        model=json.loads((directory/'prepared.json').read_text(encoding='utf8'))
        rows=list(csv.reader((directory/'tianix-fields.csv').read_text().splitlines()))
        if len(rows)!=len(model['nodes']): raise ValueError('MAPDL 结果节点数量不匹配')
        u=[]; s=[]
        for i,row in enumerate(rows):
            if int(float(row[0])) != i+1: raise ValueError('MAPDL 结果节点顺序无效')
            values=[float(v.replace('D','E')) for v in row[1:]]
            if not all(math.isfinite(v) for v in values): raise ValueError('结果包含无效数值')
            u.append(math.sqrt(sum(v*v for v in values[:3]))); s.append(values[3])
        fields={'displacement_magnitude':u,'von_mises':s}
        preview=directory/'preview'; preview.mkdir(exist_ok=True)
        frame=dict(frame_index=0,time=1,time_unit='step',points=[],geometry=model['geometry'],mesh_fields={key:dict(association='node',values=v) for key,v in fields.items()},
                   ranges={key:[min(v),max(v)] for key,v in fields.items()},bounding_box=model['geometry']['bounding_box'])
        (preview/'frame-0.json').write_text(json.dumps(frame,allow_nan=False),encoding='utf8')
        manifest=dict(fields=[dict(key='displacement_magnitude',label='位移',unit='m',association='node'),dict(key='von_mises',label='等效应力（节点平均）',unit='Pa',association='node')],
                      frames=[dict(frame_id='frame-0.json',time=1,time_unit='step')],phases=['solid'],representation='finite_element_surface')
        (preview/'manifest.json').write_text(json.dumps(manifest),encoding='utf8')
        return manifest

