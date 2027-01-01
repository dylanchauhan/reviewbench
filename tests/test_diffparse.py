from reviewbench.diffparse import changed_line_map, parse_unified_diff

SAMPLE = """\
diff --git a/pkg/mod.py b/pkg/mod.py
index 111..222 100644
--- a/pkg/mod.py
+++ b/pkg/mod.py
@@ -10,6 +10,7 @@ def foo():
     x = 1
-    y = 2
+    y = 3
+    z = 4
     return y
diff --git a/tests/test_mod.py b/tests/test_mod.py
--- a/tests/test_mod.py
+++ b/tests/test_mod.py
@@ -1,2 +1,3 @@
 def test_foo():
+    assert True
     assert 1
"""


def test_parse_unified_diff_tracks_new_file_lines() -> None:
    files = parse_unified_diff(SAMPLE)
    assert [item.path for item in files] == ["pkg/mod.py", "tests/test_mod.py"]
    assert files[0].changed_lines == [11, 12]
    assert files[1].changed_lines == [2]


def test_changed_line_map() -> None:
    mapping = changed_line_map(SAMPLE)
    assert mapping["pkg/mod.py"] == [11, 12]
