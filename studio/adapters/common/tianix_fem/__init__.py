"""Validated, explicit finite-element inputs shared by native solver adapters.

This module creates input meshes; it does not implement a numerical solver.
Only SI linear-elastic static solid analysis is advertised in contract v1.
"""
import math

from .abaqus_deck import (AbaqusDeckError, AbaqusDocument, DeckMesh, deck_assets,
                          document_diff, document_summary, edit_document, keyword_summary, parse_document,
                          _include_closure, _safe_asset_name,
                          parse_mesh, render_deck, validate_user_subroutine)

HEX_FACES = ((0,3,2,1),(4,5,6,7),(0,1,5,4),(1,2,6,5),(2,3,7,6),(3,0,4,7))
TET_FACES = ((0,2,1),(0,1,3),(1,2,3),(2,0,3))
CAPABILITIES = dict(input_profiles=['fem-solid/v1'], analyses=['linear_static'],
    cell_types=['hex8','tet4'], materials=['isotropic_linear_elastic'], units='SI',
    fields=['displacement_magnitude','von_mises'], cancel=True,
    limits=dict(max_nodes=100000,max_elements=150000,max_box_divisions_per_axis=100),
    limitations=['仅支持小变形线弹性静力实体分析；不支持接触、塑性、动力学或用户子程序。',
                 '外力按所选节点等分，必须在参数表记录；不代表连续面压力。'])

def finite(value):
    value = float(value)
    if not math.isfinite(value): raise ValueError('参数必须为有限数值')
    return value

def vector(value, size=3):
    if not isinstance(value, list) or len(value) != size: raise ValueError('向量维数无效')
    return [finite(v) for v in value]

def surface(nodes, cells, cell_type):
    faces = {}
    owners={}
    for cell_index,cell in enumerate(cells):
        for local in HEX_FACES if cell_type == 'hex8' else TET_FACES:
            face = [cell[i] for i in local]; key = tuple(sorted(face))
            faces[key] = None if key in faces else face
            owners[key]=cell_index
    exposed = [face for face in faces.values() if face is not None]
    if len(exposed) > 300000: raise ValueError('表面规模超过本地预览资源限制')
    return dict(mesh_vertices=nodes, mesh_faces=exposed,mesh_face_cells=[owners[tuple(sorted(face))] for face in exposed],
                bounding_box=[[min(p[a] for p in nodes) for a in range(3)], [max(p[a] for p in nodes) for a in range(3)]], units='m')

def prepare_model(source):
    if set(source)-{'schema_version','analysis','units','mesh','material','constraints','loads','assumptions'}:
        raise ValueError('存在当前适配器未支持的输入项，不能静默忽略物理条件')
    if source.get('schema_version') != 'fem-solid/v1' or source.get('analysis') != 'linear_static' or source.get('units') != 'SI':
        raise ValueError('当前适配器支持 fem-solid/v1、SI 单位和 linear_static 分析')
    mesh = source['mesh']; kind = mesh.get('type')
    allowed={'type','size','origin','divisions'} if kind=='box' else {'type','nodes','elements','cell_type'}
    if set(mesh)-allowed or set(source['material'])-{'E','nu'}: raise ValueError('网格或材料包含未支持的属性')
    if kind == 'box':
        size = vector(mesh['size']); origin = vector(mesh.get('origin', [0,0,0])); div = mesh['divisions']
        if any(v <= 0 for v in size) or len(div) != 3 or any(type(n) is not int or not 1 <= n <= 100 for n in div):
            raise ValueError('尺寸须为正，每方向网格数须为1至100的整数')
        nx,ny,nz = div
        if (nx+1)*(ny+1)*(nz+1) > 100000: raise ValueError('节点数超过100000的本地资源限制')
        nodes = [[origin[a]+size[a]*p[a]/div[a] for a in range(3)] for k in range(nz+1) for j in range(ny+1) for i in range(nx+1) for p in [(i,j,k)]]
        idx = lambda i,j,k: (k*(ny+1)+j)*(nx+1)+i
        cells = [[idx(i,j,k),idx(i+1,j,k),idx(i+1,j+1,k),idx(i,j+1,k),idx(i,j,k+1),idx(i+1,j,k+1),idx(i+1,j+1,k+1),idx(i,j+1,k+1)] for k in range(nz) for j in range(ny) for i in range(nx)]
        cell_type = 'hex8'
    elif kind == 'explicit':
        if not 4 <= len(mesh['nodes']) <= 100000 or not 1 <= len(mesh['elements']) <= 150000: raise ValueError('网格规模无效')
        nodes = [vector(p) for p in mesh['nodes']]; cells = mesh['elements']; cell_type = mesh['cell_type']
    else: raise ValueError('网格须为 box 或 explicit；不能以包围盒替代导入几何')
    if cell_type not in ('hex8','tet4'): raise ValueError('当前仅支持 hex8 和 tet4 单元')
    count = 8 if cell_type == 'hex8' else 4
    for cell in cells:
        if len(cell) != count or len(set(cell)) != count or any(type(i) is not int or not 0 <= i < len(nodes) for i in cell):
            raise ValueError('单元节点索引无效（索引从0开始）')
        # Reject inverted/degenerate tetrahedra and the corner Jacobian of hexes.
        p=[nodes[i] for i in cell]; a=[p[1][i]-p[0][i] for i in range(3)]
        b=[p[3 if cell_type=='hex8' else 2][i]-p[0][i] for i in range(3)]
        c=[p[4 if cell_type=='hex8' else 3][i]-p[0][i] for i in range(3)]
        det=a[0]*(b[1]*c[2]-b[2]*c[1])-a[1]*(b[0]*c[2]-b[2]*c[0])+a[2]*(b[0]*c[1]-b[1]*c[0])
        if det<=0: raise ValueError('网格包含反向或零体积单元')
    E = finite(source['material']['E']); nu = finite(source['material']['nu'])
    if E <= 0 or not -1 < nu < .5: raise ValueError('弹性模量或泊松比无效')
    def select(item):
        if 'nodes' in item:
            selected = sorted(set(item['nodes']))
            if any(type(i) is not int or not 0 <= i < len(nodes) for i in selected): raise ValueError('选区节点索引无效')
        else:
            axis = item['axis']; value = finite(item['value'])
            if type(axis) is not int or axis not in (0,1,2): raise ValueError('选区坐标轴无效')
            tolerance = max(1e-10, max(abs(p[axis]) for p in nodes)*1e-9)
            selected = [i for i,p in enumerate(nodes) if abs(p[axis]-value) <= tolerance]
        if not selected: raise ValueError('约束或载荷没有选中节点')
        return selected
    constraints=[]; loads=[]
    for item in source['constraints']:
        if set(item)-{'nodes','axis','value','components'}: raise ValueError('存在未支持的约束参数')
        components=item['components']
        if not components or any(type(c) is not int or c not in (0,1,2) for c in components): raise ValueError('约束方向须为0/1/2')
        constraints.append(dict(nodes=select(item), components=sorted(set(components))))
    for item in source['loads']:
        if set(item)-{'nodes','axis','value','force'}: raise ValueError('存在未支持的载荷参数')
        loads.append(dict(nodes=select(item), force=vector(item['force'])))
    if not constraints or not loads: raise ValueError('必须明确给出约束和载荷')
    return dict(nodes=nodes, elements=cells, cell_type=cell_type, E=E, nu=nu, constraints=constraints, loads=loads,
                geometry=surface(nodes,cells,cell_type), parameters=source)

def abaqus_input(model):
    lines=['*Heading','PartiCraft current model','*Node']
    lines += [f'{i+1},'+','.join(format(v,'.16g') for v in p) for i,p in enumerate(model['nodes'])]
    lines += ['*Element, type='+('C3D8' if model['cell_type']=='hex8' else 'C3D4')+', elset=BODY']
    lines += [f'{i+1},'+','.join(str(n+1) for n in cell) for i,cell in enumerate(model['elements'])]
    lines += ['*Material, name=MAT','*Elastic',f"{model['E']:.16g}, {model['nu']:.16g}",'*Solid Section, elset=BODY, material=MAT',',','*Boundary']
    lines += [f'{n+1}, {c+1}, {c+1}, 0' for bc in model['constraints'] for n in bc['nodes'] for c in bc['components']]
    lines += ['*Step, name=Load, nlgeom=NO','*Static','1., 1.','*Cload']
    # Aggregate overlapping selections rather than accidentally replacing a load.
    forces={}
    for load in model['loads']:
        for n in load['nodes']:
            for axis,value in enumerate(load['force']): forces[n,axis]=forces.get((n,axis),0)+value/len(load['nodes'])
    lines += [f'{n+1}, {axis+1}, {value:.16g}' for (n,axis),value in forces.items() if value]
    lines += ['*Output, field','*Node Output','U, RF','*Element Output, directions=YES','S','*End Step']
    return '\n'.join(lines)+'\n'

def mapdl_input(model):
    lines=['/BATCH','/PREP7','ET,1,'+('185' if model['cell_type']=='hex8' else '285'),f"MP,EX,1,{model['E']:.16g}",f"MP,PRXY,1,{model['nu']:.16g}"]
    lines += [f'N,{i+1},'+','.join(format(v,'.16g') for v in p) for i,p in enumerate(model['nodes'])]
    lines += ['E,'+','.join(str(n+1) for n in cell) for cell in model['elements']]
    lines += [f'D,{n+1},'+['UX','UY','UZ'][c]+',0' for bc in model['constraints'] for n in bc['nodes'] for c in bc['components']]
    forces={}
    for load in model['loads']:
        for n in load['nodes']:
            for a,v in enumerate(load['force']): forces[n,a]=forces.get((n,a),0)+v/len(load['nodes'])
    lines += [f'F,{n+1},'+['FX','FY','FZ'][a]+f',{v:.16g}' for (n,a),v in forces.items() if v]
    lines += ['FINISH','/SOLU','ANTYPE,STATIC','OUTRES,ALL,ALL','SOLVE','FINISH','/POST1','SET,LAST',
        '*CFOPEN,tianix-fields,csv','*DO,TI,1,'+str(len(model['nodes'])),
        '*GET,TX,NODE,TI,U,X','*GET,TY,NODE,TI,U,Y','*GET,TZ,NODE,TI,U,Z','*GET,TS,NODE,TI,S,EQV',
        '*VWRITE,TI,TX,TY,TZ,TS','(F12.0,4(",",E24.16))','*ENDDO','*CFCLOS','FINISH','/EXIT,NOSAVE']
    return '\n'.join(lines)+'\n'


def prepare_abaqus_deck(source):
    """Prepare an open Abaqus keyword document for validation and preview.

    The original deck remains authoritative.  A preview mesh is extracted only
    when it is a simple C3D8/C3D4 solid mesh; unsupported element types are not
    replaced with a box or silently discarded from the generated input file.
    """
    if source.get('schema_version') != 'abaqus-deck/v1':
        raise AbaqusDeckError('当前输入不是 abaqus-deck/v1')
    text = render_deck(source)
    assets = deck_assets(source)
    external_assets = []
    for item in source.get('_asset_files') or []:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise AbaqusDeckError('Abaqus 外部资产记录无效')
        relative, path = item
        if not isinstance(relative, str):
            raise AbaqusDeckError('Abaqus 外部资产路径无效')
        normalized = _safe_asset_name(relative, 'Abaqus 外部资产')
        try:
            content = path.read_bytes()
        except (AttributeError, OSError) as exc:
            raise AbaqusDeckError(f'Abaqus 外部资产无法读取：{relative}') from exc
        external_assets.append((normalized, content))
    external_paths = {_safe_asset_name(item[0], 'Abaqus 外部资产') for item in source.get('_asset_files') or []
                      if isinstance(item, (list, tuple)) and item}
    validate_user_subroutine(source, assets, external_paths)
    combined_assets = dict(assets)
    for relative, content in external_assets:
        if relative in combined_assets:
            raise AbaqusDeckError(f'Abaqus asset 重复：{relative}')
        combined_assets[relative] = content
    include_dependencies = _include_closure(text, combined_assets)
    asset_names = list(combined_assets)
    summary = keyword_summary(text)
    # Mesh extraction is only for the local preview.  A valid Abaqus deck may
    # contain element types, continuation lines, user elements, or include
    # files that this lightweight preview parser does not understand.  Such a
    # deck must still pass through unchanged; Abaqus remains authoritative.
    try:
        mesh = parse_mesh(text)
        preview_warning = None
    except AbaqusDeckError as exc:
        mesh = DeckMesh([], [], None, (), 0)
        preview_warning = str(exc)
    geometry = dict(mesh_vertices=[], mesh_faces=[], mesh_face_cells=[], bounding_box=[[0., 0., 0.], [0., 0., 0.]], units='m')
    if mesh.elements and mesh.preview_cell_type:
        geometry = surface(mesh.nodes, mesh.elements, mesh.preview_cell_type)
    elif mesh.preview_faces or mesh.preview_edges:
        if mesh.nodes:
            bounding_box = [[min(point[axis] for point in mesh.nodes) for axis in range(3)],
                            [max(point[axis] for point in mesh.nodes) for axis in range(3)]]
        else:
            bounding_box = [[0., 0., 0.], [0., 0., 0.]]
        geometry = dict(mesh_vertices=mesh.nodes, mesh_faces=mesh.preview_faces,
                        mesh_face_cells=mesh.preview_face_cells, mesh_edges=mesh.preview_edges,
                        bounding_box=bounding_box, units='m')
    summary.update({
        'node_count': len(mesh.nodes),
        'element_count': mesh.element_count,
        'preview_element_count': len(mesh.elements),
        'element_types': list(mesh.element_types),
        'preview_face_count': len(geometry.get('mesh_faces', [])),
        'preview_edge_count': len(geometry.get('mesh_edges', [])),
        'preview_supported': bool((mesh.elements and mesh.preview_cell_type) or mesh.preview_faces or mesh.preview_edges),
        'asset_count': len(asset_names),
        'assets': asset_names,
        'include_dependencies': include_dependencies,
    })
    if preview_warning:
        summary['preview_warning'] = preview_warning
    return dict(
        profile='abaqus-deck/v1',
        deck_text=text,
        deck_summary=summary,
        nodes=mesh.nodes,
        elements=mesh.elements,
        cell_type=mesh.preview_cell_type,
        geometry=geometry,
        parameters=source,
        assets=assets,
    )
