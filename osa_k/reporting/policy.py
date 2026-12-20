"""Display the effective policy, native model limits and source exceptions."""

import json
import textwrap

from osa_k.policy.schema import COMMON
from osa_k.integration.scope import enabled


def exception_scope_summary(entries):
    models = sum(bool(entry.get("model")) for entry in entries)
    selected = sum(entry["selected_by_policy"] for entry in entries if not entry.get("model"))
    summary = f"{selected} in scope; {len(entries) - selected - models} outside scope"
    if models:
        summary += f"; {models} in integration models"
    return summary


def exception_lines(entries):
    if entries is None:
        return ["  Inline exception inventory is not supported for this analyzer; see its policy."]
    lines = [f"  Inline exceptions: {len(entries)} declarations "
             f"({exception_scope_summary(entries)})",
             "  Declaration inventory does not count matched diagnostics."]
    for entry in entries:
        state = ("integration model" if entry.get("model") else
                 "in scope" if entry["selected_by_policy"] else "outside scope")
        lines.append(f"    {entry['file']}:{entry['line']} ({state}; "
                     f"comment at line {entry['comment_line']})")
        if "symbol" in entry:
            label = f"{entry['rule']} / {entry['scope']}"
            if entry["scope"] == "macro":
                label += f" {entry['target']}"
            elif entry["symbol"]:
                label += f" / symbolName={entry['symbol']}"
            lines.append(f"      {label} (lines {entry['line']}-{entry['end_line']})")
            lines.extend(textwrap.wrap(entry["reason"], width=96,
                                       initial_indent="      ", subsequent_indent="      "))
        elif "scope" in entry and "rule" in entry:
            lines.append(f"      {entry['rule']} / {entry['scope']} {entry['target']} "
                         f"(lines {entry['line']}-{entry['end_line']}): {entry['reason']}")
        elif "rule" in entry:
            lines.append(f"      {entry['rule']}: {entry['reason']}")
            lines.append(f"      {entry['source']}")
        else:
            lines.append(f"      {entry['source']}")
    return lines


def text_fields(values, indent="  "):
    """Render nested rule data without JSON punctuation or escaped newlines."""
    lines = []
    for key, value in values.items():
        label = key if key.isupper() else key.replace("_", " ").capitalize()
        if isinstance(value, dict):
            lines.append(f"{indent}{label}:")
            lines.extend(text_fields(value, indent + "  "))
        elif isinstance(value, (list, tuple)) and any(isinstance(item, dict) for item in value):
            lines.append(f"{indent}{label}:")
            for item in value:
                entry = text_fields(item, indent + "    ")
                entry[0] = indent + "  - " + entry[0].lstrip()
                lines.extend(entry)
        else:
            if isinstance(value, (list, tuple)):
                value = ", ".join(map(str, value)) or "none"
            elif isinstance(value, bool):
                value = "yes" if value else "no"
            elif value is None:
                value = "unset"
            lines.extend(textwrap.wrap(f"{label}: {value}", width=96, initial_indent=indent,
                                       subsequent_indent=indent + "  ",
                                       break_long_words=False, break_on_hyphens=False))
    return lines


def integration_lines(setup, *, compact=False):
    """Keep policy inspection and analyzer reports consistent about coverage and models."""
    if compact:
        return text_fields({"coverage_limitations": setup.get("coverage_limitations", {}),
                            "models (partial contracts)": [row["path"] for row in
                                                          setup.get("models", [])]})
    return text_fields({key: setup[key] for key in
                        ("coverage_limitations", "native_libraries", "models", "model_sources", "checker_includes",
                         "clang_includes", "limitations")
                        if setup.get(key)})


def policy_exception_sections(policy):
    """Describe policy effects without inventing native suppression hit counts."""
    layouts = [dict(rule, rule="PARENTHESIS_ALIGNMENT")
               for rule in policy.get("macro_body_layouts", [])]
    layouts.extend(policy.get("line_layouts", []))
    for group, rule in (("version_comparisons", "CONSTANT_COMPARISON"), ("logging_calls", "LONG_LINE_STRING")):
        layouts.extend(dict(item, rule=rule) for item in policy.get(group, ()))
    unmatched = policy.get("unmatched_inline_advice", {})
    notices = policy.get("omitted_system_headers", [])
    macro_errors = policy.get("macro_definition_errors", {})
    return [
        ("Disabled categories", policy.get("disabled_checks", [])),
        ("Project diagnostic exceptions", layouts),
        ("External diagnostic exceptions", policy.get("external_diagnostics", [])),
        ("Exact source excerpts", policy.get("anchors", [])),
        ("Kernel header exceptions", policy.get("kernel_exceptions", [])),
        ("Source function exceptions", policy.get("source_exceptions", [])),
        ("Dependency diagnostics", policy.get("diagnostic_dependencies", []) if "profiles" in policy else []),
        ("Kernel macro exceptions", policy.get("macro_exceptions", [])),
        ("Compiler compatibility exceptions", policy.get("compiler_warnings", [])),
        ("Native check tuning", policy.get("check_options", [])),
        ("Non-blocking source rules", policy.get("advisories", [])),
        ("Non-blocking macro definition errors", [dict(
            id="standalone_macro_definition", reason=macro_errors["reason"])]
            if macro_errors.get("enabled") else []),
        ("Non-blocking callback patterns", policy.get("callback_patterns", [])),
        ("Coverage notice rules (exact header groups)", notices),
        ("Unmatched-suppression rules", [dict(
            id="unmatchedSuppression", scope="validated source declarations only",
            reason=unmatched["reason"])] if unmatched.get("enabled") else []),
    ]


def diagnostic_rules(policy, compact):
    lines = []
    sections = policy_exception_sections(policy)
    if compact and not any(rules for _, rules in sections):
        lines.append("    Diagnostic exception rules: none")
    for label, rules in sections:
        if compact and not rules:
            continue
        lines.append(f"    {label}: {len(rules)}")
        if compact:
            ids = list(dict.fromkeys(rule["id"] for rule in rules if "id" in rule))
            if ids:
                lines += textwrap.wrap(", ".join(ids), width=96, initial_indent="      ",
                                       subsequent_indent="      ")
        else:
            for rule in rules:
                details = text_fields(rule, indent="        ")
                details[0] = "      - " + details[0].lstrip()
                lines += details
    return lines


def policy_exception_lines(result, *, compact=False):
    """Share exception terminology between policy, inventories and run headers."""
    policy = result["configured_policy"]
    lines = ["  Exceptions (configured rules and declarations, not matched diagnostics):"]
    if not compact:
        lines.append("    Excluded directories:")
        for rule in policy["exclude_directories"]:
            state = "included by opt-in" if enabled(rule) else "excluded"
            condition = f"; opt-in: {rule['unless_env']}" if rule["unless_env"] else ""
            lines.append(f"      {rule.get('path') or rule['glob']} ({state}{condition}): {rule['reason']}")
        if not policy["exclude_directories"]:
            lines.append("      none")
    lines += text_fields(
        {"effective_excluded_directories": result["effective_excluded_directories"]}, indent="    ")
    if compact:
        lines += text_fields({"excluded_file_patterns": [row["glob"] for row in
                                                        policy["exclude_files"]]}, indent="    ")
    else:
        lines += text_fields({"excluded_files": policy["exclude_files"],
                              "scope_environment": result["scope_environment"]}, indent="    ")
    lines += diagnostic_rules(policy, compact)
    entries = result.get("inline_exceptions")
    if compact and entries is not None:
        lines.append(f"    Inline exceptions: {len(entries)} declarations "
                     f"({exception_scope_summary(entries)})")
    elif not compact:
        lines += ["  " + line for line in exception_lines(entries)]
    if compact:
        lines.append("    Details: exceptions.log in the report directory")
    return lines


def save_policy(directory, policy):
    (directory / "policy.json").write_text(json.dumps(policy, indent=2) + "\n")
    (directory / "policy.log").write_text(text_report([policy], "show") + "\n")
    (directory / "exceptions.log").write_text(text_report([policy], "exceptions") + "\n")


def text_report(results, action):
    sections = []
    for result in results:
        name = result["analyzer"]
        lines = [f"Analyzer: {name}"]
        if action == "show":
            policy = result["configured_policy"]
            lines += [f"  Policy: {result.get('policy_file', name + '.json')}",
                      f"  Coverage: {policy['coverage']}",
                      f"  Included paths: {', '.join(policy['source_roots'])}",
                      f"  File types: {', '.join(policy['source_suffixes'])}"]
            if policy.get("required_coverage"):
                lines += text_fields({"required_coverage": policy["required_coverage"]})
            exception_keys = {"disabled_checks", "macro_body_layouts", "line_layouts",
                              "advisories", "callback_patterns", "omitted_system_headers",
                              "unmatched_inline_advice", "external_diagnostics"}
            exception_keys.update({"macro_exceptions", "compiler_warnings", "check_options"})
            settings = {key: value for key, value in policy.items()
                        if key not in COMMON and key not in exception_keys}
            lines += text_fields(settings)
            lines += policy_exception_lines(result)
            setup = result["tool_setup"]
            if setup.get("options"):
                lines += text_fields({"options": setup["options"]})
            lines += integration_lines(setup)
            if "generated_native_config" in result:
                lines.append("  Generated Checkpatch options:")
                lines += ["    " + line for line in result["generated_native_config"].splitlines()]
        elif action == "exceptions":
            lines += policy_exception_lines(result)
        elif action == "files":
            lines += [f"  Coverage: {result['coverage']}",
                      f"  Selected tracked files: {result['count']}"]
            lines += ["    " + path for path in result["selected_tracked_files"]]
        else:
            lines.append("  Policy: valid")
        sections.append("\n".join(lines))
    return "\n\n".join(sections)
