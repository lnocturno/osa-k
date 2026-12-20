"""Repair exact upstream SmPL defects in private copies, retaining the changes."""

import hashlib


NAMESPACE_SHA256 = "0315f99b173db1169fb955717b630b82d3cf93c6d6bc292271c5cd4b15711dbd"


def adapt(rule, original):
    text = original.decode(errors="surrogateescape").replace("\r\n", "\n").replace("\r", "\n")
    changes = []
    digest = hashlib.sha256(original).hexdigest()
    if rule.name == "add_namespace.cocci" and digest == NAMESPACE_SHA256:
        # Its nsdeps declarer changes parsing of #undef MODULE_IMPORT_NS even
        # under -D report. The report script is independent of that declaration.
        text = text[:text.index("@has_ns_import@")] + text[text.index("// Dummy rule for report mode"):]
        changes.append("Remove the nsdeps-only declarer and transformation in report mode.")
    if rule.name == "stream_open.cocci":
        anchor = "@ stream_reader @\n"
        symbols = "symbol noop_llseek, nonseekable_open;\n"
        if text.count(anchor) == 1 and symbols not in text:
            text = text.replace(anchor, anchor + symbols, 1)
            changes.append("Declare noop_llseek/nonseekable_open as literal symbols.")
        empty = ("@ has_no_llseek @\nidentifier fops0.fops;\n@@\n"
                 "  struct file_operations fops = {\n  };\n\n")
        if text.count(empty) == 1 and text.count(" || has_no_llseek") == 1:
            text = text.replace(empty, "").replace(" || has_no_llseek", "")
            changes.append("Remove the empty has_no_llseek alternative matching custom seekers.")
    return text, {"source": str(rule),
                  "source_sha256": digest,
                  "adapted_sha256": hashlib.sha256(text.encode(errors="surrogateescape")).hexdigest(),
                  "changes": changes}


DO_DIV_SHA256 = "bb55159e488296ada89bc4e0097c71d217a3a810ada4a05c6680cc467c24a9e3"
DO_DIV_WARNING = "<string>:33: SyntaxWarning: 'return' in a 'finally' block"


def tool_warning(rule, line, digest):
    if rule == "do_div" and digest == DO_DIV_SHA256 and line == DO_DIV_WARNING:
        return "The upstream do_div Python constant parser returns from a finally block."
    return None
