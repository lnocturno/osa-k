"""Check the local guide map and the CLI names used in examples."""

import re
import unittest

from osa_k.cli import COMMANDS
from osa_k.registry import ANALYZERS
from tests.fixtures.project import KIT


def guides():
    for pattern in ("README.md", "CONTRIBUTING.md", "SECURITY.md", "examples/README.md", "doc/*.md",
                    "AGENTS.md"):
        yield from KIT.glob(pattern)
    for tree in ("osa_k", "tests", "examples", "doc", "schemas"):
        yield from (KIT / tree).rglob("AGENTS.md")


class DocumentationTests(unittest.TestCase):
    def test_local_links_and_guide_reachability(self):
        # The guides use inline links and simple, unique ATX headings.
        pages = {path: re.sub(r"^```.*?^``` *$", "", path.read_text(), flags=re.M | re.S) for path in guides()}
        visited = set()
        pending = [KIT / "README.md"]
        while pending:
            page = pending.pop()
            if page in visited:
                continue
            visited.add(page)
            for link in re.findall(r"\]\(([^)\s]+)\)", pages[page]):
                if "://" in link:
                    continue
                path, _, anchor = link.partition("#")
                target = (page.parent / path).resolve() if path else page
                with self.subTest(page=page.relative_to(KIT), link=link):
                    self.assertTrue(target.is_relative_to(KIT) and target.exists(), link)
                    if target.suffix == ".md":
                        self.assertIn(target, pages.keys())
                        pending.append(target)
                    if anchor:
                        headings = re.findall(r"^#+ (.+)$", pages[target], re.M)
                        self.assertIn(anchor, {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings})
        self.assertEqual(set(pages) - visited, set())

    def test_public_commands_and_analyzers_are_documented(self):
        readme = (KIT / "README.md").read_text()
        self.assertEqual(set(re.findall(r"`osa-k run ([\w-]+)`", readme)) - {"all"}, set(ANALYZERS))
        text = "\n".join(path.read_text() for path in guides())
        examples = re.findall(r"^```sh\n(.*?)^```", text, re.M | re.S)
        commands = re.findall(r"(?:^|\s)(?:\./)?osa-k ([a-z][\w-]*)", "\n".join(examples))
        self.assertEqual(set(commands), set(COMMANDS))
