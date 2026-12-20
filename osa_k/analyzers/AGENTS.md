# Analyzer drivers

Read the [driver guide](../../doc/ANALYZERS.md) for the affected tool
and the [extension checklist](../../doc/ARCHITECTURE.md#change-or-add-an-analyzer).
Trace the selection from the [registry](../registry.py) through the
driver to its [coverage evidence](../../doc/COVERAGE.md).

- Declare capabilities, selectors, prerequisites and policy hooks in the
  package's `spec.py` using [AnalyzerSpec and PolicySpec](spec.py). Keep
  configuration inspection usable without installed analyzers. Probe
  only selected tools and defer checks that require a build.
- Keep input selection, native execution, assessment and rendering
  separate. Use the shared execution context for process management and
  resolved paths. Leave build choices and model data in the project.
- Preserve repeated compiler commands, targets and argument order.
  Count work in the declared unit. A patch can cover several files and
  one source can produce several translation units.
- Require evidence of completion. Missing inputs, frontend errors and
  unfinished workers must remain visible even with a zero native exit.
  Preserve native output and [exception reasons](../../doc/EXCEPTIONS.md).
  Suppression changes the status of a diagnostic, never the work required.
- Exercise success, active findings, empty selection and incomplete work.
  If evidence changes, check the [offline readers](../reporting/AGENTS.md)
  and the [regression cases](../../tests/AGENTS.md) too.
