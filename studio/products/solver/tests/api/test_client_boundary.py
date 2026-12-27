"""Client packages never import a private numerical engine or old API execution layer."""
import ast
from pathlib import Path


def test_client_packages_do_not_import_private_solver_code():
    root = Path(__file__).parents[4]
    for package in ['solver-sdk', 'solver-mcp']:
        for filename in (root / 'packages' / package / 'src').rglob('*.py'):
            tree = ast.parse(filename.read_text(encoding='utf8'))
            for node in ast.walk(tree):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ''] if isinstance(node, ast.ImportFrom) else []
                assert all(name.split('.')[0] not in {'tianix_solver_api', 'mpm'} for name in names), filename
