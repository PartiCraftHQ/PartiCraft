"""Lock the complete public Studio MCP inventory through its real stdio entry."""
import json
from pathlib import Path
import subprocess
import sys


SNAPSHOT = Path(__file__).with_name('fixtures') / 'studio_tool_inventory.json'


def studio_tool_inventory():
    root = Path(__file__).resolve().parents[3]
    bundled_py = root / '.local/runtime/python/python.exe'
    interpreter = str(bundled_py) if bundled_py.is_file() else sys.executable
    command = ('import sys; sys.path[:0] = sys.argv[1:]; '
               'from tianix_solver_mcp.studio_mcp import main; main()')
    request = dict(jsonrpc='2.0', id=1, method='tools/list')
    process = subprocess.run(
        [interpreter, '-I', '-B', '-X', 'utf8', '-c', command,
         str(root / 'packages/solver-mcp/src'), str(root / 'packages/solver-sdk/src'),
         str(root / 'packages/solver-adapter-sdk/src'), str(root / 'packages/preprocessing/src'),
         str(root / 'packages/cad-runtime/src')],
        input=json.dumps(request) + '\n', capture_output=True,
        text=True, encoding='utf-8', timeout=15,
    )
    assert process.returncode == 0, process.stderr
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    assert len(replies) == 1 and replies[0]['id'] == 1
    return replies[0]['result']['tools']


def canonical_inventory(tools):
    return (json.dumps(tools, ensure_ascii=False, sort_keys=True,
                       separators=(',', ':')) + '\n').encode('utf-8')


def test_public_studio_tool_inventory_matches_pre_split_snapshot():
    # Compare bytes so names, descriptions, schemas, order and duplicate tools
    # cannot silently change during a refactor. When OCP/precision_cad is installed,
    # the exact 17 precision_cad tools are appended on top of the 68 base tools.
    from tianix_solver_mcp import precision_cad

    actual = studio_tool_inventory()
    if precision_cad.available():
        precision_names = set(precision_cad.NAMES)
        base_tools = [t for t in actual if t['name'] not in precision_names]
        extra_names = {t['name'] for t in actual if t['name'] in precision_names}
        assert extra_names == precision_names
        assert len(actual) == 68 + len(precision_names)
        assert canonical_inventory(base_tools) == SNAPSHOT.read_bytes()
    else:
        assert canonical_inventory(actual) == SNAPSHOT.read_bytes()


def test_cartesian_bounds_discovery_has_fixed_xyz_corners_and_explicit_unit_convention():
    tool = next(tool for tool in studio_tool_inventory() if tool['name'] == 'create_cartesian_grid')
    bounds = tool['inputSchema']['properties']['bounds']
    assert bounds['type'] == bounds['items']['type'] == 'array'
    assert bounds['minItems'] == bounds['maxItems'] == 2
    assert bounds['items']['minItems'] == bounds['items']['maxItems'] == 3
    assert bounds['items']['items']['type'] == 'number'
    assert '[[xmin,ymin,zmin],[xmax,ymax,zmax]]' in bounds['description']
    assert 'units' in bounds['description'] and '默认m' in bounds['description']
    assert 'bounds' not in tool['inputSchema'].get('required', [])
