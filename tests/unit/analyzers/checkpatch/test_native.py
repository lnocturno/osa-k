"""Contract between the Linux script and OSA-K, independent of stdout."""

import io
import json
import unittest

from osa_k.analyzers.checkpatch.native import read
from osa_k.analyzers.checkpatch.report import render


def line(**fields):
    return json.dumps(fields).encode() + b"\n"


START = line(event="input", name="a.c")
WARNING = line(event="diagnostic", severity="WARNING", type="STYLE", message="problem\n")
CLEAN = line(event="complete", errors=0, warnings=0, checks=0, lines=4)
END = line(event="complete", errors=0, warnings=1, checks=0, lines=4)


class Stream(unittest.TestCase):
    def test_repeated_inputs_have_independent_totals(self):
        failures = []
        entries = read(START + WARNING + END + START + CLEAN, ["a.c", "a.c"], failures)
        self.assertEqual(failures, [])
        self.assertEqual([len(entry.diagnostics) for entry in entries], [1, 0])
        output = io.BytesIO()
        active = []
        groups = [[dict(severity="warning", rule="STYLE", suppressed=False)], []]
        render(entries, groups, None, output, active)
        self.assertEqual(active, ["WARNING:STYLE: problem\n"])
        self.assertEqual([row for row in output.getvalue().splitlines() if row.startswith(b"total")],
                         [b"total (after policy): 0 errors, 1 warnings, 0 checks; 0 exempt diagnostics",
                          b"total (after policy): 0 errors, 0 warnings, 0 checks; 0 exempt diagnostics"])

    def test_incomplete_or_unexpected_output_cannot_earn_coverage(self):
        for stream in (
            b"", END, WARNING, START, START + END, START + WARNING + CLEAN,
            START + START + CLEAN, START + CLEAN + CLEAN, START + CLEAN + START,
            START + CLEAN.rstrip(), START + CLEAN + b"\xff\n",
            line(event="input", name="b.c") + CLEAN,
            START + b'{"event":"skipped"}\n', START + b'{"event":"input","event":"complete"}\n',
            START + line(event="complete", errors=False, warnings=0, checks=0, lines=4),
            START + line(event="complete", errors=0, warnings=0, checks=0, lines=-1),
            START + line(event="complete", errors=0, warnings=0, checks=0, lines=4, extra=1),
            START + line(event="diagnostic", severity="NOTE", type="STYLE", message="test") + CLEAN,
            START + line(event="diagnostic", severity="WARNING", type="STYLE", message_hex="0g") + END,
            START + line(event="diagnostic", severity="WARNING", type="STYLE",
                         message="ambiguous", message_hex="ff") + END,
            line(event="input", name_hex="ff0") + CLEAN,
        ):
            with self.subTest(stream=stream):
                failures = []
                read(stream, ["a.c"], failures)
                self.assertEqual(len(failures), 1)

    def test_valid_diagnostics_survive_a_broken_stream(self):
        failures = []
        entry, = read(START + WARNING + b"{\n" + END, ["a.c"], failures)
        self.assertTrue(failures)
        self.assertIsNone(entry.lines)
        self.assertEqual(entry.diagnostics, [json.loads(WARNING)])
