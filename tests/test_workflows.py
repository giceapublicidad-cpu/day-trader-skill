import os
import re
import unittest

from _load import ROOT

WF = os.path.join(ROOT, ".github", "workflows")


def steps(text):
    """Split a workflow into its steps (each starts with '- name:' or '- uses:' under steps:)."""
    out, cur = [], None
    for line in text.splitlines():
        if re.match(r"^\s{6}- (name|uses):", line):
            cur = [line]
            out.append(cur)
        elif cur is not None and re.match(r"^\s{8}\S", line):
            cur.append(line)
        elif cur is not None and line.strip() and not re.match(r"^\s{8}", line):
            cur = None
    return out


class Workflows(unittest.TestCase):
    """GitHub rejects a whole workflow file for a duplicated key, silently stopping every run. A YAML
    parser that keeps the last duplicate would not notice: these checks look at the text itself."""

    def files(self):
        return [os.path.join(WF, f) for f in sorted(os.listdir(WF)) if f.endswith((".yml", ".yaml"))]

    def test_no_step_has_a_key_twice(self):
        for path in self.files():
            with open(path, encoding="utf-8") as fh:
                for st in steps(fh.read()):
                    keys = [m.group(1) for m in (re.match(r"^\s{8}([a-z][\w-]*):", l) for l in st) if m]
                    first = re.match(r"^\s{6}- (\w+):", st[0]).group(1)
                    keys.append(first)
                    dup = sorted({k for k in keys if keys.count(k) > 1})
                    self.assertEqual(dup, [], "%s: a step repeats %s: %s" % (os.path.basename(path), dup, st[0]))

    def test_every_run_step_has_a_name(self):
        for path in self.files():
            with open(path, encoding="utf-8") as fh:
                for st in steps(fh.read()):
                    if any(re.match(r"^\s{8}run:", l) for l in st):
                        self.assertTrue(st[0].lstrip().startswith("- name:"),
                                        "%s: a run step without a name: %s" % (os.path.basename(path), st[0]))

    def test_panel_publishes_and_watchdog_exists(self):
        with open(os.path.join(WF, "panel.yml"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("- name: Publish to the panel branch", text)
        self.assertIn("- name: Alerts (Telegram and email)", text)
        self.assertTrue(os.path.exists(os.path.join(WF, "watchdog.yml")))


if __name__ == "__main__":
    unittest.main()
