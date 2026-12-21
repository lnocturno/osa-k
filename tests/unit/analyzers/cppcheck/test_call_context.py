"""Check the exact native definition and the boundaries of compiler evidence."""

from pathlib import PurePosixPath
import unittest

from osa_k.analyzers.cppcheck.call_context import definitions, declarations
from osa_k.analyzers.cppcheck.call_evidence import check_actions
from osa_k.analyzers.cppcheck.diagnostics import read_xml
from osa_k.analyzers.cppcheck.gcc_graph import edges
from osa_k.integration.scope import Scope

ROOT = PurePosixPath("/p")
ACTION = dict(directory="/p/lib", source="lib/driver.c", index=2)
GRAPH = br'''graph: { title: "driver.c"
node: { title: "entry" label: "entry\ndriver.c:2:5" }
node: { title: "driver.c:helper" label: "helper\n../src/api.h:3:19" }
edge: { sourcename: "entry" targetname: "driver.c:helper" label: "driver.c:7:2" }
}'''
XML = '''<results version="2"><cppcheck version="2.23"/><errors>
<error id="unusedFunction" severity="style" msg="unused">
<location file="/p/src/api.h" line="3" column="19"/>{}</error></errors></results>'''


class CallEvidenceTest(unittest.TestCase):
    def test_exact_header_symbol_and_site_in_batch_one(self):
        scope = Scope(ROOT, dict(source_roots=["src"], source_suffixes=[".h"], exclude_files=[]), effective=[])
        row = dict(profile="core", target="module")
        finding = dict(action=dict(row, batch=1), file="src/api.h", line=3, column=19,
                       message="unused", severity="style", context=[], rule="unusedFunction")
        site, call = next(edges(GRAPH, ROOT, ACTION))
        for symbol, changes, count in (("<symbol>helper</symbol>", {}, 1), ("", {}, 0),
                                       ("<symbol>other</symbol>", {}, 0),
                                       ("<symbol>helper</symbol>" * 2, {}, 0),
                                       ("<symbol>helper</symbol>", dict(line=2), 0),
                                       ("<symbol>helper</symbol>", dict(column=18), 0),
                                       ("<symbol>helper</symbol>", dict(action=dict(row, batch=2)), 0)):
            with self.subTest(symbol=symbol, changes=changes):
                symbols = definitions(read_xml(XML.format(symbol)), ROOT, scope)
                matches = list(declarations(row, [dict(finding, **changes)], symbols, {site: [call]}))
                self.assertEqual(len(matches), count)

    def test_incomplete_or_unrelated_graph(self):
        for graph in (b"", GRAPH[:-1], GRAPH.replace(b"driver.c", b"else.c"),
                      GRAPH.replace(b'"entry" targetname', b'"missing" targetname'),
                      GRAPH.replace(b"edge:", b"unsupported:")):
            with self.subTest(graph=graph), self.assertRaises(ValueError):
                list(edges(graph, ROOT, ACTION))
        for graph in (GRAPH.replace(b"driver.c:7:2", b"header.h:7:2"),
                      GRAPH.replace(b' label: "driver.c:7:2"', b""),
                      GRAPH.replace(b'driver.c:helper', b'helper')):
            with self.subTest(graph=graph):
                self.assertEqual(list(edges(graph, ROOT, ACTION)), [])

    def test_all_and_only_repetitions_for_this_target(self):
        export = dict(sources=[ACTION["source"]] * 3, command_targets=["kernel", "program", "kernel"])
        rules = dict(profiles=[dict(name="core", call_context=[ACTION["source"]])])
        for indices in ([0, 2], [0], [1, 2], [0, 1, 2], [2, 0]):
            with self.subTest(indices=indices):
                row = dict(target="kernel", profile="core", call_context=dict(
                    actions=[dict(ACTION, index=i) for i in indices]))
                if indices == [0, 2]:
                    check_actions(row, rules, export)
                else:
                    with self.assertRaises(ValueError):
                        check_actions(row, rules, export)
