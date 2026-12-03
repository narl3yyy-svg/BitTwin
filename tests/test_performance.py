"""Speed-ups must give exactly the same results as before."""

import fnmatch
import os
import sys
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import Base, sha, write  # noqa: E402

from bittwin.core import session  # noqa: E402
from bittwin.core.fs_local import LocalFS, is_excluded  # noqa: E402
from bittwin.core.model import (DEFAULT_EXCLUDES, Action, CompareMethod, Entry,  # noqa: E402
                                Options, PlanItem, Status)


class ExcludeMatchTests(unittest.TestCase):
    def test_same_as_fnmatchcase(self):
        pats = DEFAULT_EXCLUDES + ["*.tmp", "node_modules", "cache/*", "a[bc]?.TXT",
                                   "[!x]*.log", "dir/sub/*", "$weird(name)+.x", "back\\slash"]
        names = ["x.tmp", "X.TMP", "node_modules", "cache/a", "cache", "abz.TXT", "abz.txt",
                 "y.log", "x.log", ".Trash-1000", "lost+found", "dir/sub/f", "$weird(name)+.x",
                 "back\\slash", "$RECYCLE.BIN", "a.bittwin-tmp", ".bittwin-archive", "ok.txt",
                 "multi\nline.tmp", "ünï.tmp"]

        def old(rel, name, p):
            return any(fnmatch.fnmatchcase(name, q) or fnmatch.fnmatchcase(rel, q) for q in p)

        for k in range(len(pats) + 1):
            for n in names:
                for rel in (n, "top/" + n):
                    name = rel.rsplit("/", 1)[-1]
                    self.assertEqual(is_excluded(rel, name, pats[:k]), old(rel, name, pats[:k]),
                                     (pats[:k], rel))


class FasterPathsTests(Base):
    def test_buffer_reuse_copies_and_hashes_exactly(self):
        sizes = [0, 1, 4095, 1024 * 1024 - 1, 1024 * 1024, 1024 * 1024 + 1, 3 * 1024 * 1024 + 7]
        for n in sizes:
            write(self.L, f"f{n}.bin", os.urandom(n), time.time() - 100)
        _, s = self.run_sync()
        self.assertEqual(s.failed, 0, s.errors)
        for n in sizes:
            p = f"f{n}.bin"
            self.assertEqual(sha(os.path.join(self.L, p)), sha(os.path.join(self.R, p)))
            d, size = LocalFS(self.R).hash_file(p)
            self.assertEqual((d, size), (sha(os.path.join(self.L, p)), n))
        content = session.compare(LocalFS(self.L), LocalFS(self.R),
                                  Options(compare=CompareMethod.CONTENT))
        self.assertEqual([i.rel for i in content if i.action != Action.NONE], [])

    def test_plan_items_share_one_path_string(self):
        write(self.L, "a/b.txt", b"1")
        write(self.R, "a/b.txt", b"1")
        it = [i for i in self.plan() if i.rel == "a/b.txt"][0]
        self.assertIs(it.left.rel, it.right.rel)
        self.assertFalse(hasattr(it, "__dict__"))     # slots: no per-object dict


class TableSortTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def items(self):
        out = []
        for i, name in enumerate(["b.txt", "A.txt", "c.txt", "a2.txt"]):
            e = Entry(name, False, 10 * (4 - i), 1000.0 + i)
            out.append(PlanItem(name, e, None if i == 2 else e, Status.LEFT_NEWER,
                                Action.COPY_LTR))
        return out

    def test_sorting_and_selection(self):
        from PyQt6.QtCore import QItemSelectionModel, Qt
        from bittwin.gui.plan_model import C_LNAME, C_RSIZE, PlanFilter, PlanModel
        m, p = PlanModel(), PlanFilter()
        p.setSourceModel(m)
        m.set_items(self.items())
        names = lambda: [p.index(r, 0).data() for r in range(p.rowCount())]  # noqa: E731
        self.assertEqual(names(), ["A.txt", "a2.txt", "b.txt", "c.txt"])
        sel = QItemSelectionModel(p)
        sel.select(p.index(2, 0), QItemSelectionModel.SelectionFlag.Select)   # b.txt
        p.sort(C_RSIZE, Qt.SortOrder.DescendingOrder)
        self.assertEqual(names(), ["b.txt", "A.txt", "a2.txt", "c.txt"])     # c has no right
        self.assertEqual([i.data() for i in sel.selectedIndexes()], ["b.txt"])
        p.sort(C_LNAME, Qt.SortOrder.DescendingOrder)
        self.assertEqual(names(), ["c.txt", "b.txt", "a2.txt", "A.txt"])
        p.set_text("a")
        self.assertEqual(names(), ["a2.txt", "A.txt"])

    def test_big_plan_shows_quickly(self):
        from bittwin.gui.plan_model import C_LTIME, PlanFilter, PlanModel
        from PyQt6.QtCore import Qt
        e = Entry("x", False, 1, 1.0)
        items = [PlanItem(f"d/{i:06d}", e, e, Status.LEFT_NEWER, Action.COPY_LTR)
                 for i in range(50_000)]
        m, p = PlanModel(), PlanFilter()
        p.setSourceModel(m)
        t = time.perf_counter()
        m.set_items(items)
        p.sort(C_LTIME, Qt.SortOrder.DescendingOrder)
        self.assertLess(time.perf_counter() - t, 3.0)   # was ~7 s each before


if __name__ == "__main__":
    unittest.main()
