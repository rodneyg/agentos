"""Nov 24 2026: Jobs Resume cells held Mini paths. Drain must upload them and queue Drive links instead."""
import json
from pathlib import Path
from _rt import Base
import google_outbox as go

class ResumeDriveLinks(Base):
    def test_paths(self):
        for p in ('/Users/u/resume.pdf','~/resume.pdf','file:///tmp/r.pdf'):
            self.assertTrue(go.is_local_path(p))
        self.assertFalse(go.is_local_path('https://drive.google.com/file/d/id/view'))
        self.assertFalse(go.is_local_path(''))

    def test_upload_then_queue_link_deduped(self):
        p=self.queue/'resume.pdf'; p.write_bytes(b'%PDF-test')
        go.queue_resume_upload(self.queue,'https://example/job','Resume',str(p))
        go.queue_resume_upload(self.queue,'https://example/job','Resume',str(p))
        seen=[]
        def uploader(files,queue):
            seen.extend(files)
            return [dict(path=f['path'],ok=True,link='https://drive.google.com/file/d/real-id/view') for f in files]
        self.assertEqual(go.resolve_resume_links(self.queue,uploader),1)
        self.assertEqual(len(seen),1)
        self.assertIn('-',seen[0]['name'])
        (op,)=go.pending(self.queue)
        self.assertEqual(op['rows'],[['https://example/job','https://drive.google.com/file/d/real-id/view']])
        self.assertEqual(go.resume_link_cache(self.queue)[str(p)],'https://drive.google.com/file/d/real-id/view')
        self.assertEqual(go.resolve_resume_links(self.queue,uploader),0)

    def test_upload_failure_stays_pending_no_local_sheet_value(self):
        p=self.queue/'resume.pdf'; p.write_bytes(b'%PDF-test')
        go.queue_resume_upload(self.queue,'123','Resume',str(p))
        self.assertEqual(go.resolve_resume_links(self.queue,lambda f,q:[]),0)
        self.assertEqual(go.pending(self.queue),[])
        self.assertIn(str(p),(self.queue/go.RESUME_PENDING_REL).read_text())

    def test_drain_uses_guard(self):
        import inspect
        src=inspect.getsource(go.drain_task_pending)
        self.assertIn('field in RESUME_LINK_FIELDS and is_local_path(value)',src)
        self.assertIn('queue_resume_upload(queue, key, field, value)',src)
        self.assertIn('resolve_resume_links(queue, now=now)',src)

    def test_js_uploader(self):
        import shutil, subprocess
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        root = Path(__file__).resolve().parents[2]
        r = subprocess.run([node, str(root / "tests/regressions/js/drive_resume_upload.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

if __name__=='__main__':
    import unittest
    unittest.main()
