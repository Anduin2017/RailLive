"""Permanent architectural health & anti-monolith ratchets enforced on every PR."""
import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]

MAX_PY_FILE_LINES = 1100
MAX_JS_FILE_LINES = 1200
MAX_PY_FUNC_LINES = 310
MAX_OSM_ROUTING_FUNC_LINES = 180

TRANSITION_DATE_RE = re.compile(r'2026(?:1125|1228)')
ALLOWED_TRANSITION_FILES = {
    'backend/train_classes.py',
    'web/train-motion.js',
}
LOCAL_HTML_ASSET_RE = re.compile(r'(?:src|href)=["\'](\./[^"\']+\.(?:js|css)(?:\?[^"\']*)?)["\']')


def _iter_python_files():
    for folder in ('backend', 'tools', 'tests'):
        base = ROOT / folder
        if base.is_dir():
            yield from sorted(base.rglob('*.py'))


def _iter_js_files():
    yield from sorted((ROOT / 'web').glob('*.js'))
    yield from sorted((ROOT / 'tools').rglob('*.cjs'))


class CodeHealthGuardrailsTest(unittest.TestCase):
    def test_python_file_and_function_size_caps(self):
        oversized_files = []
        oversized_funcs = []
        for path in _iter_python_files():
            rel = path.relative_to(ROOT).as_posix()
            lines = path.read_text(encoding='utf-8').splitlines()
            if len(lines) > MAX_PY_FILE_LINES:
                oversized_files.append(f'{rel}: {len(lines)} lines > {MAX_PY_FILE_LINES}')
            tree = ast.parse('\n'.join(lines), filename=rel)
            limit = MAX_OSM_ROUTING_FUNC_LINES if rel.startswith('tools/snapshot/osm_routing/') else MAX_PY_FUNC_LINES
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    span = (node.end_lineno or node.lineno) - node.lineno + 1
                    if span > limit:
                        oversized_funcs.append(f'{rel}:{node.lineno} {node.name}(): {span} lines > {limit}')
        self.assertEqual(oversized_files, [], 'Oversized Python files detected:\n' + '\n'.join(oversized_files))
        self.assertEqual(oversized_funcs, [], 'Oversized Python functions detected:\n' + '\n'.join(oversized_funcs))

    def test_javascript_file_size_caps(self):
        oversized = []
        for path in _iter_js_files():
            rel = path.relative_to(ROOT).as_posix()
            count = len(path.read_text(encoding='utf-8').splitlines())
            if count > MAX_JS_FILE_LINES:
                oversized.append(f'{rel}: {count} lines > {MAX_JS_FILE_LINES}')
        self.assertEqual(oversized, [], 'Oversized JS files detected:\n' + '\n'.join(oversized))

    def test_train_class_transition_dates_have_single_source_of_truth(self):
        stray = []
        for folder in ('backend', 'tools', 'web'):
            for path in sorted((ROOT / folder).rglob('*')):
                if not path.is_file() or path.suffix not in ('.py', '.js', '.cjs'):
                    continue
                if 'vendor' in path.parts or '__pycache__' in path.parts:
                    continue
                rel = path.relative_to(ROOT).as_posix()
                if rel in ALLOWED_TRANSITION_FILES:
                    continue
                text = path.read_text(encoding='utf-8')
                if TRANSITION_DATE_RE.search(text):
                    stray.append(rel)
        self.assertEqual(
            stray,
            [],
            'Transition date literals (20261125/20261228) must live only in '
            f'{sorted(ALLOWED_TRANSITION_FILES)}, found in: {stray}',
        )

    def test_index_html_assets_exist_and_avoid_manual_cache_busters(self):
        index_html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        refs = LOCAL_HTML_ASSET_RE.findall(index_html)
        self.assertGreater(len(refs), 10)
        for ref in refs:
            self.assertNotIn(
                '?v=',
                ref,
                f'web/index.html must not hardcode manual ?v= cache busters ({ref}); build_static.py hashes assets automatically.',
            )
            asset_path = ROOT / 'web' / ref.lstrip('./')
            self.assertTrue(asset_path.is_file(), f'web/index.html references missing asset: {ref}')

    def test_ci_cache_keys_and_fingerprints_cover_new_modules(self):
        workflow = (ROOT / '.github/workflows/pages.yml').read_text(encoding='utf-8')
        self.assertIn('tools/snapshot/osm_routing/*.py', workflow)
        self.assertIn('backend/train_classes.py', workflow)
        self.assertIn('ruff check', workflow)
        self.assertIn('oxlint', workflow)
        self.assertIn('tests/unit', workflow)

        build_rel = (ROOT / 'tools/snapshot/build_relations.py').read_text(encoding='utf-8')
        self.assertIn('train_classes.py', build_rel)
        space_tiles = (ROOT / 'tools/snapshot/space_tiles.py').read_text(encoding='utf-8')
        self.assertIn('osm_routing', space_tiles)


if __name__ == '__main__':
    unittest.main()
