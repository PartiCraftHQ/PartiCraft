"""Small scientific expression language. No Python exec, imports, shell, or ambient file access."""
from __future__ import annotations
import ast
from pathlib import Path
if __name__ == '__main__':
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from tianix_solver_mcp.script_limits import install_limits
    except ImportError:
        from script_limits import install_limits
    install_limits()
import numpy as np
import pyvista as pv

ARRAY_FUNCTIONS = {name: getattr(np, name) for name in (
    'array', 'asarray', 'linspace', 'arange', 'meshgrid', 'sin', 'cos', 'exp', 'sqrt', 'abs',
    'minimum', 'maximum', 'clip', 'where', 'stack', 'column_stack', 'concatenate', 'zeros', 'ones',
    'full', 'mean', 'min', 'max', 'sum', 'reshape', 'ravel', 'round', 'floor', 'ceil', 'roll')}
MESH_FUNCTIONS = {name: getattr(pv, name) for name in ('Box', 'Cube', 'Sphere', 'Cylinder', 'Cone', 'Plane', 'PolyData', 'StructuredGrid')}
MAX_ARRAY_ITEMS = 100_000_000
MAX_READ_BYTES = 512 * 1024 * 1024
RESULT_ARRAY_SUFFIXES = {'.npy', '.npz', '.csv', '.txt', '.dat'}
RESULT_MESH_SUFFIXES = {'.obj', '.stl', '.ply', '.vtk', '.vtu', '.vtp', '.pvtu', '.pvd'}


class ScientificScript:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.env = {'np': 'numpy', 'pv': 'pyvista', 'pi': np.pi}
        self.assets = []
        self.steps = 0

    def file(self, name, allowed):
        target = (self.root / str(name)).resolve()
        if not target.is_relative_to(self.root) or target.relative_to(self.root).parts[0] not in allowed:
            raise ValueError('脚本文件只能位于当前对话的指定资产目录')
        return target

    def output(self, name, allowed):
        target = self.file(name, allowed)
        if target.name.startswith(('file-', 'geometry-', 'particles-')):
            raise ValueError('服务登记的输入快照为只读，请保存为新的项目几何或数值文件')
        return target

    def readable(self, name, allowed):
        """Resolve a read-only workspace asset and apply a bounded file-size check."""
        path = self.file(name, allowed)
        if not path.is_file():
            raise ValueError('结果文件不存在，请先下载到当前对话的 results 目录')
        if path.stat().st_size > MAX_READ_BYTES:
            raise ValueError('结果文件超过受控脚本可读取的 512 MB 上限')
        return path

    @staticmethod
    def check_array(value):
        if isinstance(value, np.ndarray) and (value.size > MAX_ARRAY_ITEMS or value.dtype.hasobject):
            raise ValueError('只允许有限规模的数值数组（最多一亿项）')
        return value

    def run(self, source):
        if len(source) > 64000: raise ValueError('脚本超过长度限制')
        for statement in ast.parse(source).body:
            if isinstance(statement, ast.Import):
                for alias in statement.names:
                    if alias.name not in ('numpy', 'pyvista'): raise ValueError('仅允许 numpy 和 pyvista 科学几何接口')
                    self.env[alias.asname or alias.name] = alias.name
            elif isinstance(statement, ast.Assign) and all(isinstance(t, (ast.Name, ast.Tuple)) for t in statement.targets):
                value = self.evaluate(statement.value)
                for target in statement.targets: self.assign(target, value)
            elif isinstance(statement, ast.Expr): self.evaluate(statement.value)
            else: raise ValueError('脚本仅支持赋值、数组表达式和公开几何调用；请使用向量化计算')
        return self.assets

    def assign(self, target, value):
        if isinstance(target, ast.Tuple):
            if len(target.elts) != len(value): raise ValueError('解包数量不匹配')
            for child, item in zip(target.elts, value): self.assign(child, item)
        elif isinstance(target, ast.Name) and not target.id.startswith('_'):
            self.env[target.id] = value
        else: raise ValueError('不支持该赋值目标')

    def evaluate(self, node):
        self.steps += 1
        if self.steps > 20000: raise ValueError('脚本超过表达式复杂度限制')
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str, bool, type(None))): return node.value
        if isinstance(node, ast.Name):
            if node.id not in self.env: raise ValueError(f'未定义的科学变量：{node.id}')
            return self.env[node.id]
        if isinstance(node, ast.List): return [self.evaluate(item) for item in node.elts]
        if isinstance(node, ast.Tuple): return tuple(self.evaluate(item) for item in node.elts)
        if isinstance(node, ast.UnaryOp):
            value = self.evaluate(node.operand)
            if isinstance(node.op, ast.USub): return -value
            if isinstance(node.op, ast.UAdd): return value
            if isinstance(node.op, ast.Invert): return ~value
        if isinstance(node, ast.BinOp):
            a, b = self.evaluate(node.left), self.evaluate(node.right)
            import operator
            operations = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
                          ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
                          ast.BitAnd: operator.and_, ast.BitOr: operator.or_}
            if type(node.op) in operations:
                if isinstance(node.op, ast.Pow) and np.asarray(b).size == 1 and abs(float(b)) > 100: raise ValueError('指数超过限制')
                return operations[type(node.op)](a, b)
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            import operator
            ops = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}
            return ops[type(node.ops[0])](self.evaluate(node.left), self.evaluate(node.comparators[0]))
        if isinstance(node, ast.Subscript):
            target = self.evaluate(node.value)
            index = self.evaluate(node.slice)
            if isinstance(target, np.lib.npyio.NpzFile):
                if not isinstance(index, str) or index not in target.files:
                    raise ValueError('结果 NPZ 中没有该字段')
            return self.check_array(target[index])
        if isinstance(node, ast.Slice): return slice(*(self.evaluate(item) if item else None for item in (node.lower, node.upper, node.step)))
        if isinstance(node, ast.Attribute):
            value = self.evaluate(node.value)
            if isinstance(value, str) and value == 'numpy' and node.attr == 'pi': return np.pi
            if isinstance(value, str) and value == 'numpy' and node.attr == 'random': return 'random'
            if isinstance(value, np.ndarray) and node.attr in ('T', 'shape', 'size'): return getattr(value, node.attr)
            if isinstance(value, np.lib.npyio.NpzFile) and node.attr == 'files': return list(value.files)
            if isinstance(value, pv.DataSet) and node.attr in ('points', 'faces', 'point_data', 'cell_data', 'field_data', 'array_names', 'n_points', 'n_cells'):
                return getattr(value, node.attr)
            raise ValueError('不允许访问此属性')
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            target = self.evaluate(node.func.value); name = node.func.attr
            args = [self.evaluate(item) for item in node.args]
            if any(item.arg is None for item in node.keywords): raise ValueError('不支持动态关键字')
            kwargs = {item.arg: self.evaluate(item.value) for item in node.keywords}
            if isinstance(target, str) and target == 'numpy':
                if name in ARRAY_FUNCTIONS:
                    if name in ('zeros', 'ones', 'full') and np.prod(np.asarray(args[0])) > MAX_ARRAY_ITEMS:
                        raise ValueError('数组规模超过限制')
                    if name == 'meshgrid' and np.prod([np.asarray(v).size for v in args]) > MAX_ARRAY_ITEMS:
                        raise ValueError('网格规模超过限制')
                    if 'dtype' in kwargs and kwargs['dtype'] not in ('float32','float64','int32','int64','bool'):
                        raise ValueError('仅允许普通数值类型')
                    if name in ('linspace', 'arange', 'zeros', 'ones', 'full'):
                        # A separate worker also imposes time and memory limits.
                        numeric = [v for v in args if isinstance(v, (int, float))]
                        if any(abs(v) > MAX_ARRAY_ITEMS for v in numeric): raise ValueError('数组规模超过限制')
                    result = ARRAY_FUNCTIONS[name](*args, **kwargs)
                    self.check_array(result)
                    return result
                if name in ('load', 'loadtxt', 'genfromtxt'):
                    if not args or not isinstance(args[0], str): raise ValueError('结果读取需要一个工作区内的文件名')
                    suffix = Path(args[0]).suffix.lower()
                    allowed_suffixes = RESULT_ARRAY_SUFFIXES if name != 'load' else {'.npy', '.npz'}
                    if suffix not in allowed_suffixes: raise ValueError('只允许读取当前对话 results 中的数值结果文件')
                    path = self.readable(args[0], {'results', 'inputs', 'models'})
                    if name == 'load':
                        if kwargs.get('allow_pickle', False): raise ValueError('结果读取禁止启用 pickle')
                        kwargs['allow_pickle'] = False
                    result = getattr(np, name)(path, *args[1:], **kwargs)
                    return self.check_array(result)
                if name in ('savez', 'savetxt'):
                    path = self.output(args[0], {'inputs', 'models', 'reports'})
                    if name == 'savetxt':
                        if path.suffix.lower() not in ('.csv', '.txt', '.dat'): raise ValueError('文本结果须保存为 CSV、TXT 或 DAT')
                        if len(args) < 2: raise ValueError('savetxt 需要要保存的数组')
                        self.check_array(np.asarray(args[1]))
                        path.parent.mkdir(parents=True, exist_ok=True); np.savetxt(path, args[1], **kwargs)
                        self.assets.append(str(path)); return None
                    if path.suffix != '.npz': raise ValueError('数值文件须为 NPZ')
                    if any(np.asarray(v).dtype.hasobject or np.asarray(v).size > MAX_ARRAY_ITEMS for v in kwargs.values()): raise ValueError('仅允许有限规模数值数组')
                    path.parent.mkdir(parents=True, exist_ok=True); np.savez(path, **kwargs)
                    self.assets.append(str(path)); return None
            if isinstance(target, str) and target == 'random' and name == 'default_rng': return np.random.default_rng(*args, **kwargs)
            if isinstance(target, np.random.Generator) and name in ('random', 'uniform', 'normal'):
                size = kwargs.get('size', args[2] if len(args) > 2 else (args[0] if name == 'random' and args else 1))
                if np.prod(np.asarray(size)) > MAX_ARRAY_ITEMS: raise ValueError('随机数组超过限制')
                return getattr(target, name)(*args, **kwargs)
            if isinstance(target, str) and target == 'pyvista':
                if name in MESH_FUNCTIONS: return MESH_FUNCTIONS[name](*args, **kwargs)
                if name == 'read':
                    source = self.readable(args[0], {'models', 'inputs', 'results'})
                    if source.suffix.lower() not in RESULT_MESH_SUFFIXES: raise ValueError('仅允许读取当前对话的几何结果文件')
                    return pv.read(source)
            if isinstance(target, np.ndarray) and name in ('min', 'max', 'mean', 'sum', 'reshape', 'ravel', 'flatten', 'copy', 'clip'):
                return getattr(target, name)(*args, **kwargs)
            if isinstance(target, pv.DataSet):
                if name in ('triangulate', 'clean', 'extract_surface', 'translate', 'scale', 'rotate_x', 'rotate_y', 'rotate_z', 'clip', 'clip_closed_surface', 'extrude', 'boolean_union', 'boolean_difference', 'boolean_intersection'):
                    return getattr(target, name)(*args, **kwargs)
                if name == 'save':
                    path = self.output(args[0], {'models'})
                    if path.suffix not in ('.obj', '.stl', '.ply'): raise ValueError('几何输出须为 OBJ/STL/PLY')
                    path.parent.mkdir(parents=True, exist_ok=True)
                    staging = self.root / 'scripts' / '.staging'; staging.mkdir(parents=True, exist_ok=True)
                    temporary = staging / path.name
                    target.save(temporary, binary=False) if path.suffix != '.obj' else target.save(temporary)
                    temporary.replace(path)
                    self.assets.append(str(path)); return None
        raise ValueError('不支持的表达式；请使用公开的数组与几何操作')


if __name__ == '__main__':
    import json, sys
    request = json.loads(sys.stdin.read())
    try: print(json.dumps({'assets': ScientificScript(Path(request['root'])).run(request['source'])}, ensure_ascii=False))
    except Exception as exc: print(json.dumps({'error': str(exc)}, ensure_ascii=False)); sys.exit(1)
