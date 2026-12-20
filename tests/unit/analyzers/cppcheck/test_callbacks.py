"""Keep structural callback exceptions narrower than diagnostic categories."""

import unittest
from pathlib import Path

from osa_k.analyzers.cppcheck.callbacks import matches_callback, source_rules

from tests.fixtures.project import load


class CallbackTest(unittest.TestCase):
    def setUp(self):
        self.pattern = load("cppcheck")["callback_patterns"][0]
        self.root = Path("/checkout")
        self.name = "src/state.c"

    def rules(self, source):
        return source_rules(source, self.name, self.pattern)

    def message(self, function="step", parameter="work"):
        return (f"Parameter '{parameter}' can be declared as pointer to const. However it seems "
                f"that '{function}' is a callback function, if '{parameter}' is declared with "
                "const you might also need to cast function pointer(s). [constParameterCallback]")

    def test_state_and_rollback_slots_do_not_include_conditions(self):
        definitions = "".join(
            f"static step_rc_t {name}(struct job *work) {{ return 0; }}\n"
            for name in ("step", "undo", "condition"))
        cases = (("STEP(step, 0)", {"step"}),
                 ("UNDO(step, 0, undo)", {"step", "undo"}),
                 ("WHEN(step, 0, condition)", {"step"}),
                 ("BOTH(step, 0, undo, condition)", {"step", "undo"}))
        for registration, expected in cases:
            with self.subTest(registration=registration):
                self.assertEqual(
                    {rule["function"] for rule in self.rules(definitions + registration)}, expected)

    def test_native_use_must_point_to_the_entry_or_its_enclosing_table(self):
        source = ("step_rc_t step(\nstruct job *work) { return 0; }\n"
                  "STEP_TABLE(table, flags,\n"
                  "    STEP(\n        step, flags(1, (2)))\n);\n"
                  "register_unrelated_callback(step);\n")
        rule, = self.rules(source)
        self.assertEqual(rule["line"], 2)
        for line, expected in ((3, True), (4, True), (5, True), (6, False), (7, False)):
            note = (f"{self.root / self.name}:{line}: note: "
                    "You might need to cast the function pointer here")
            self.assertEqual(matches_callback(self.root, rule, self.name, 2, self.message(), note),
                             expected)
        note = f"{self.name}:3: note: You might need to cast the function pointer here"
        for name, line, message, changed_note in (
                ("src/other.c", 2, self.message(), note),
                (self.name, 1, self.message(), note),
                (self.name, 2, self.message("helper"), note),
                (self.name, 2, self.message(parameter="other"), note),
                (self.name, 2, self.message(), ""),
                (self.name, 2, self.message(), note.replace(self.name, "../external.c"))):
            self.assertFalse(matches_callback(self.root, rule, name, line, message, changed_note))

    def test_comments_strings_defines_and_unsupported_forms_do_not_grant_exceptions(self):
        definition = "step_rc_t step(struct job *work) { return 0; }\n"
        for registration in ("// STEP(step, 0)\n", "/* STEP(step, 0) */",
                             'char *text = "STEP(step, 0)";',
                             "#define ROW STEP(step, 0)\n",
                             "#define ROW \\\n STEP(step, 0)\n",
                             "OTHER_MACRO(step, 0)", "STEP(&step, 0)",
                             "STEP((step), 0)", "STEP(step, 0, extra)",
                             "STEP(step, flags(0)", "STEP(step, [0))"):
            with self.subTest(registration=registration):
                self.assertEqual(self.rules(definition + registration), [])
        for signature in ("bool step(struct job *work)",
                          "step_rc_t step(void *work)",
                          "step_rc_t step(const struct job *work)",
                          "step_rc_t step(struct job *work, int extra)"):
            self.assertEqual(self.rules(signature + " {}\nSTEP(step, 0)"), [])

    def test_duplicate_definitions_are_ambiguous_and_renames_need_no_line_baseline(self):
        definition = "step_rc_t step(struct job *work) { return 0; }\n"
        source = definition + "STEP(step, 0)\n"
        self.assertEqual(self.rules(definition + source), [])
        source = "\n\n" + source.replace("step(", "next(").replace("STEP(step,", "STEP(next,").replace("*work", "*context")
        rule, = self.rules(source)
        note = f"{self.name}:4: note: You might need to cast the function pointer here"
        self.assertTrue(matches_callback(self.root, rule, self.name, 3,
                                         self.message("next", "context"), note))

    def test_inactive_registration_cannot_justify_an_unrelated_native_callback_use(self):
        source = ("step_rc_t step(struct job *work) { return 0; }\n"
                  "#if 0\nSTEP_TABLE(table, 0, STEP(step, 0));\n#endif\n"
                  "register_other(step);\n")
        rule, = self.rules(source)
        note = f"{self.name}:5: note: You might need to cast the function pointer here"
        self.assertFalse(matches_callback(self.root, rule, self.name, 1, self.message(), note))


if __name__ == "__main__":
    unittest.main()
