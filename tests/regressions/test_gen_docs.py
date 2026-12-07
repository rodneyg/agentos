import importlib.util, json, os, re, tempfile, unittest, unittest.mock
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('gen_docs',ROOT/'tools/gen_docs.py')
gen=importlib.util.module_from_spec(spec); spec.loader.exec_module(gen)
class GeneratedDocsTests(unittest.TestCase):
 def test_deterministic_and_check_clean(self):
  first=gen.generate(); second=gen.generate(); self.assertEqual(first,second)
  for rel,data in first.items(): self.assertEqual((ROOT/rel).read_text(),gen.safe(data))
 def test_manifest_is_complete_and_value_free(self):
  m=gen.generate()['docs/generated/components.json']
  self.assertIn('kill_switches',m); self.assertIn('config_keys',m)
  self.assertNotIn('/Users/',m)
 def test_policy_discovery_ignores_hidden_worktrees(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp)
   (root/'tools').mkdir()
   (root/'tools'/'public_policy.py').write_text('# public\n')
   (root/'.worktree'/'tools').mkdir(parents=True)
   (root/'.worktree'/'tools'/'private_policy.py').write_text('# transient\n')
   with unittest.mock.patch.object(gen,'ROOT',root):
    manifest=json.loads(gen.generate()['docs/generated/components.json'])
   self.assertEqual(manifest['policies'],['tools/public_policy.py'])
 def test_component_files_exist_in_repo(self):
  arch=gen.generate()['docs/ARCHITECTURE.md']
  rows=re.findall(r'^\| [^|]+ \| `([^`]+)` \|',arch,re.M)
  self.assertGreaterEqual(len(rows),9)
  for cell in rows:
   for rel in re.split(r', | \+ ',cell):
    self.assertTrue((ROOT/rel.strip()).exists(),f'ARCHITECTURE.md names missing path {rel!r}')
 def test_redaction(self):
  value='path /Users/someone/private and a@b.example and +1 (212) 555-0100'
  out=gen.safe(value)
  self.assertNotIn('/Users/',out); self.assertNotIn('a@b.example',out); self.assertNotIn('212',out)
if __name__=='__main__': unittest.main()
