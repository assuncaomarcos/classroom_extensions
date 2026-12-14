#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Tests how %%mongo splits a cell and renders a mongosh session"""

import os
import shutil
import stat
import tempfile
import unittest
from unittest.mock import patch

from IPython.core.getipython import get_ipython
from IPython.testing.globalipapp import start_ipython

from classroom_extensions.mongodb import split_entries, run_mongosh, _render_entry

# A real mongosh is needed for the end-to-end tests. They run mongosh with
# --nodb, so no MongoDB server is required. Set MONGOSH to its path, or have
# mongosh on the PATH.
MONGOSH = os.environ.get("MONGOSH") or shutil.which("mongosh")


def sends(cell):
    """What would be written to mongosh, one item per entry"""
    return [entry.send for entry in split_entries(cell)]


class TestSplitEntries(unittest.TestCase):
    """The cell is cut where a user would press Enter at a mongosh prompt"""

    def test_one_line_per_entry(self):
        """One line per entry"""
        self.assertEqual(
            sends("use mtlvelo\ndb.counters.countDocuments()\nshow collections"),
            [["use mtlvelo"], ["db.counters.countDocuments()"], ["show collections"]],
        )

    def test_blank_lines_are_skipped(self):
        """Blank lines are skipped"""
        self.assertEqual(sends("\n\nprint(1)\n\n\nprint(2)\n\n"), [["print(1)"], ["print(2)"]])

    def test_open_brackets_continue_the_entry(self):
        """Open brackets continue the entry"""
        cell = "db.trips.aggregate([\n  { $match: { counterId: 1 } },\n\n  { $limit: 5 }\n])"
        entries = split_entries(cell)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].send[0], "db.trips.aggregate([")
        self.assertEqual(entries[0].send[-1], "])")

    def test_chained_call_on_next_line_is_joined(self):
        """Chained call on next line is joined"""
        cell = "db.counters.find({}, { name: 1 })\n  .sort({ id: 1 })\n  .limit(3)"
        self.assertEqual(
            sends(cell),
            [["db.counters.find({}, { name: 1 }) .sort({ id: 1 }) .limit(3)"]],
        )

    def test_chained_call_after_a_comment_drops_the_comment(self):
        """Chained call after a comment drops the comment"""
        cell = 'const url = "http://a.b/c" // note\n  .length'
        self.assertEqual(sends(cell), [['const url = "http://a.b/c" .length']])

    def test_display_keeps_the_original_lines(self):
        """Display keeps the original lines"""
        cell = "db.counters.find()\n  .sort({ id: 1 })"
        entry = split_entries(cell)[0]
        self.assertEqual(entry.display, ["db.counters.find()", "  .sort({ id: 1 })"])

    def test_brackets_inside_strings_and_comments_are_ignored(self):
        """Brackets inside strings and comments are ignored"""
        cell = 'print("(")\nprint(1) // {\nprint(2) /* [ */'
        self.assertEqual(len(split_entries(cell)), 3)

    def test_template_literal_spanning_lines(self):
        """Template literal spanning lines"""
        cell = "const t = `a\n${1 + 1} b`\nt"
        self.assertEqual(sends(cell), [["const t = `a", "${1 + 1} b`"], ["t"]])

    def test_block_comment_spanning_lines(self):
        """Block comment spanning lines"""
        self.assertEqual(len(split_entries("/* one\ntwo */ print(1)\nprint(2)")), 2)

    def test_spread_is_not_a_chained_call(self):
        """Spread is not a chained call"""
        cell = "Math.max(\n  ...[1, 2]\n)"
        self.assertEqual(sends(cell), [["Math.max(", "  ...[1, 2]", ")"]])


class TestContinuationPrompts(unittest.TestCase):
    """Both continuation prompts of the Node.js REPL are removed"""

    CELL = "db.trips.aggregate([\n  { $limit: 1 }\n]).forEach(printjson)"

    def render(self, segment):
        """Renders the single entry of CELL with the given raw output"""
        return _render_entry(split_entries(self.CELL)[0], "mtlvelo", segment, True)

    def test_dots_prompt(self):
        """Older Node.js versions print ... on continuation lines"""
        self.assertEqual(
            self.render("... ... { _id: 1 }\n"),
            "mtlvelo> db.trips.aggregate([\n"
            "...   { $limit: 1 }\n"
            "... ]).forEach(printjson)\n"
            "{ _id: 1 }",
        )

    def test_bar_prompt(self):
        """Newer Node.js versions print | on continuation lines; the echo keeps ..."""
        self.assertEqual(
            self.render("| | { _id: 1 }\n"),
            "mtlvelo> db.trips.aggregate([\n"
            "...   { $limit: 1 }\n"
            "... ]).forEach(printjson)\n"
            "{ _id: 1 }",
        )


@unittest.skipUnless(MONGOSH, "mongosh not available")
class TestRunMongosh(unittest.TestCase):
    """End-to-end rendering with a real mongosh in --nodb mode"""

    def run_cell(self, cell, echo=True):
        """Run cell"""
        return run_mongosh(MONGOSH, ["--nodb"], cell, echo=echo, timeout=120)

    def test_prompt_echo_and_results(self):
        """Prompt echo and results"""
        output = self.run_cell('print("A")\nconst x = { a: 1 }\nx')
        self.assertEqual(output, '> print("A")\nA\n> const x = { a: 1 }\n> x\n{ a: 1 }')

    def test_chained_call_on_next_line_runs(self):
        """Chained call on next line runs"""
        output = self.run_cell("[3, 1, 2]\n  .sort()\n  .join('-')")
        self.assertNotIn("Invalid REPL keyword", output)
        self.assertTrue(output.endswith("1-2-3"))

    def test_multi_line_entry_shows_continuation_prompts(self):
        """Multi line entry shows continuation prompts"""
        output = self.run_cell("const o = {\n  a: 1\n}\no.a")
        self.assertEqual(output, "> const o = {\n...   a: 1\n... }\n> o.a\n1")

    def test_errors_are_shown_and_the_cell_goes_on(self):
        """Errors are shown and the cell goes on"""
        output = self.run_cell("foo.bar\nprint('after')")
        self.assertIn("ReferenceError: foo is not defined", output)
        self.assertNotIn("Uncaught \r", output)
        self.assertTrue(output.endswith("> print('after')\nafter"))

    def test_no_echo(self):
        """No echo"""
        self.assertEqual(self.run_cell("print(1)\n2 + 3", echo=False), "1\n5")

    def test_empty_cell(self):
        """Empty cell"""
        self.assertEqual(self.run_cell("\n\n"), "")


@unittest.skipUnless(MONGOSH, "mongosh not available")
class TestMongoMagic(unittest.TestCase):
    """The %%mongo magic, with mongosh replaced by a --nodb wrapper"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.wrapper = os.path.join(cls.tmp, "mongosh")
        # Drops the connection options and runs mongosh without a server
        with open(cls.wrapper, "w", encoding="utf-8") as script:
            script.write(f'#!/bin/sh\nexec "{MONGOSH}" --nodb --quiet\n')
        os.chmod(cls.wrapper, os.stat(cls.wrapper).st_mode | stat.S_IEXEC)
        cls.ipython = (start_ipython() or get_ipython())
        os.environ["JUPYTER_CONFIG_DIR"] = cls.tmp
        with patch("shutil.which", return_value=cls.wrapper):
            cls.ipython.extension_manager.load_extension("classroom_extensions.mongodb")

    @classmethod
    def tearDownClass(cls):
        cls.ipython.extension_manager.unload_extension("classroom_extensions.mongodb")
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_cell_magic_prints_the_session(self):
        """Cell magic prints the session"""
        with patch("builtins.print") as fake_print:
            self.ipython.run_cell_magic("mongo", "", "print(1)\n[1, 2]\n  .length")
        fake_print.assert_called_once_with("> print(1)\n1\n> [1, 2]\n...   .length\n2")

    def test_cell_magic_no_echo(self):
        """Cell magic no echo"""
        with patch("builtins.print") as fake_print:
            self.ipython.run_cell_magic("mongo", "--no-echo", "print(1)")
        fake_print.assert_called_once_with("1")


if __name__ == "__main__":
    unittest.main()
