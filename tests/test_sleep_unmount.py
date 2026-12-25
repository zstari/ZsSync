"""1.0.1: sleep handler must actually unmount (live freeze 2026-12-25).

Root cause: a second, legacy ``_on_prepare_for_sleep`` definition
later in MainWindow silently overrode the real item-47 handler, so
PrepareForSleep arrived, syncs stopped, but mounts never unmounted
and suspend froze on a stuck FUSE listing.
"""
import ast, logging, pathlib, time, unittest
import zssync_core as core
ROOT = pathlib.Path(__file__).resolve().parent.parent

class Sleep101Test(unittest.TestCase):
    def test_no_duplicate_methods_in_mainwindow(self):
        tree = ast.parse((ROOT/"zssync_app.py").read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                names=[n.name for n in node.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))]
                dup={n for n in names if names.count(n)>1}
                self.assertEqual(dup,set(),f"{node.name}: {dup}")
    def test_handler_logs_and_unmounts(self):
        src=(ROOT/"zssync_app.py").read_text()
        self.assertEqual(src.count("def _on_prepare_for_sleep"),1)
        self.assertIn("sleep: handler entered",src)
        self.assertIn("prepare_mounts_for_sleep",src)
        self.assertNotIn("self._refresh_activity()",src)
    def test_parallel_unmount_logs_each_step(self):
        msgs=[]
        class L:
            def info(self,m,*a): msgs.append(m%a)
            def warning(self,m,*a): msgs.append(m%a)
        stopped=[]
        def unmount(aid,remaining):
            time.sleep(0.05); stopped.append(aid)
        res=core.prepare_mounts_for_sleep(["a","b","c","d","e"],unmount,timeout=2,logger=L())
        self.assertTrue(all(r.ok for r in res)); self.assertEqual(sorted(stopped),list("abcde"))
        for aid in "abcde":
            self.assertTrue(any(f"unmount {aid} started" in m for m in msgs))
            self.assertTrue(any(f"unmount {aid} ok=True" in m for m in msgs))
    def test_stuck_unmount_times_out(self):
        res=core.prepare_mounts_for_sleep(["x"],lambda a,r: time.sleep(2),timeout=0.2)
        self.assertFalse(res[0].ok); self.assertEqual(res[0].reason,"timeout")
    def test_mount_log_summary_short(self):
        cmd=["rclone","mount","remote:","/home/u/Box"]+["--exclude","*.key"]*50
        out=core.summarize_mount_command(cmd)
        self.assertIn("remote=remote:",out); self.assertIn("excludes=50",out)
        self.assertLess(len(out),120); self.assertNotIn("*.key",out)
    def test_version(self):
        self.assertEqual(core.__version__,"1.2.1")
if __name__=="__main__": unittest.main()
