"""Compile exact include-site advice from the reviewed system-header policy."""

from functools import cached_property
import hashlib
from pathlib import Path
import re
import tempfile

from .adaptation import include_directories

INCLUDE = re.compile(r"^\s*#\s*include\s*<([^>]+)>")
NOTICE = re.compile(r"Include file: <([^>]+)> not found\.")


def include_sites(root, source, group):
    """Bind a reviewed header name to its actual file and line."""
    result = []
    name = source.relative_to(root).as_posix() if source.is_relative_to(root) else str(source)
    for line, text in enumerate(source.read_text(errors="replace").splitlines(), 1):
        match = INCLUDE.match(text)
        if match and match[1] in group["headers"]:
            result.append({"id": "missingIncludeSystem", "line": line, "file": name,
                           "header": match[1], "reason": group["reason"]})
    return result


def include_advice(root, sources, reviewed):
    """Keep unknown names and quoted project includes blocking."""
    result = []
    for source in sorted(set(sources)):
        groups = [group for group in reviewed
                  if not group["dependency_headers"] and
                  any(source.is_relative_to(root / name) for name in group["source_roots"])]
        for group in groups:
            result.extend(include_sites(root, source, group))
    return result


def project_advice(ctx, sources, reviewed):
    """Review imported headers independently of the maintained source selection."""
    groups = [group for group in reviewed if not group["dependency_headers"]]
    if not groups:
        return []
    owned = set(ctx.rules["source_roots"])
    # A tracked name can point into an imported tree. It is then ineligible
    # as a compiler input but can still identify a reviewed site in XML.
    source_links = {path: path.resolve() for path in ctx.scope.candidates
                    if path.is_symlink() and not ctx.scope.exclusion(path)}
    sources = set(sources).difference(source_links)
    headers = [ctx.root / name for name in ctx.settings.get("model_sources", ())]
    header_links = {ctx.root / alias: ctx.root / target
                    for alias, target in ctx.settings.get("header_aliases", {}).items()
                    if (ctx.root / alias).resolve() == ctx.root / target}
    result = []
    for group in groups:
        roots = set(group["source_roots"])
        project, imported = roots & owned, roots - owned
        sites = include_advice(ctx.root, sources, [dict(group, source_roots=project)])
        if imported:
            sites += include_advice(ctx.root, headers, [dict(group, source_roots=imported)])
        # A link only adds a native spelling to a site already reviewed in
        # this group. Its own root must be listed independently of the target.
        aliases = {}
        for links, directories in ((source_links, project), (header_links, imported)):
            for alias, target in links.items():
                if any(alias.is_relative_to(ctx.root / directory) for directory in directories):
                    aliases.setdefault(target, []).append(str(alias))
        for site in sites:
            path = ctx.root / site["file"]
            site["native_files"] = [str(path), *sorted(aliases.get(path, ()))]
        result.extend(sites)
    return result


class HeaderCopies:
    """Share a staged directory only between commands exposing the same files."""

    def __init__(self, root, stack, digests):
        self.root = root
        self.stack = stack
        self.digests = digests
        self.directories = {}
        self.originals = {}

    @cached_property
    def scratch(self):
        # Project suppressions must never hide diagnostics from staged headers.
        failures = []
        for parent in dict.fromkeys((tempfile.gettempdir(), "/tmp", "/var/tmp")):
            try:
                directory = Path(parent).resolve()
                if directory.is_relative_to(self.root):
                    continue
                scratch = tempfile.TemporaryDirectory(prefix="osa-k-headers-", dir=directory)
                return Path(self.stack.enter_context(scratch))
            except OSError as error:
                failures.append(f"{parent}: {error}")
        message = "No writable temporary directory outside the project for Cppcheck headers"
        raise ValueError("\n".join([message, *failures]))

    def stage(self, directory, files):
        key = directory, tuple(files.items())
        if key not in self.directories:
            overlay = self.scratch / f"headers-{len(self.directories)}"
            for header, source in files.items():
                copy = overlay / header
                copy.parent.mkdir(parents=True, exist_ok=True)
                content = source.read_bytes()
                if hashlib.sha256(content).hexdigest() != self.digests[source]:
                    raise ValueError(f"Dependency changed during analysis: {source}")
                copy.write_bytes(content)
                self.originals[str(copy)] = str(source)
            self.directories[key] = overlay
        return self.directories[key]


def dependency_searches(search, entry, include_args):
    """Keep the compiler's two search sections distinct from Cppcheck's merged list."""
    compiler = search.directories(entry, include_args)
    return compiler.angle, compiler.quote_only, include_directories(entry, include_args)


def stage_overlays(search, entry, implicit, copies, exposed):
    overlays = []
    for directory in search.directories(entry).angle if implicit else ():
        if files := implicit.get(directory):
            overlay = copies.stage(directory, files)
            overlays.append(overlay)
            for header, source in files.items():
                exposed[header] = (overlay / header, source)
    return exposed, overlays


def expose_headers(root, entry, names, search, include_args, copies):
    """Preserve sibling includes without exposing undeclared SDK files."""
    angles, quotes, paths = dependency_searches(search, entry, include_args)
    # Analyzer models cannot change the identity of a required compiler input.
    required = search.required.get(entry, ())
    implicit, exposed = {}, {}
    for header in sorted(names):
        native = search.find_in(paths, header)
        if header in required:
            found = search.find(entry, header)
        else:
            found = search.find_in(angles, header)
            # A quote-only SDK must also be reachable in the adapted command.
            if found is None and native is not None:
                found = search.find_in(quotes, header)
        if found is None:
            continue
        source = found.resolve()
        if source.is_relative_to(root) and header not in required:
            continue
        if native is not None:
            if native.resolve() != source:
                raise ValueError(f"Conflicting compiler and Cppcheck headers for {entry.source}: {header}")
            exposed[header] = (native, source)
        else:
            directory = found.parents[header.count("/")]
            implicit.setdefault(directory, {})[header] = source

    return stage_overlays(search, entry, implicit, copies, exposed)


def visible_header(search, directories, source, paths, names):
    """Resolve alternative spellings through the ordered search, including earlier shadows."""
    candidates = set(names)
    for directory in directories:
        directory = directory.resolve()
        candidates.update(path.relative_to(directory).as_posix()
                          for path in paths if path.is_relative_to(directory))
    for name in sorted(candidates):
        found = search.find_in(directories, name)
        if found is not None and found.resolve() == source:
            return True
    return False


def shared_permissions(source, exposures, commands, search, include_args):
    # XML identifies the physical include site without a translation unit.
    # A command can reach sdk/api.h as api.h by changing its include directory.
    paths, names, grants = {source}, set(), {}
    for entry, native, header, groups in exposures:
        paths.add(native)
        names.add(header)
        allowed = grants.setdefault(entry, set())
        for group in groups:
            allowed.update(group["headers"])
    common = set.intersection(*grants.values())
    if common:
        for entry in commands:
            if entry in grants:
                continue
            # A shadow in one search cannot hide a site visible in another.
            if any(visible_header(search, directories, source, paths, names)
                   for directories in dependency_searches(search, entry, include_args)):
                return set()
    return common


def dependency_sites(root, dependencies, commands, search, include_args):
    result = []
    for source, exposures in dependencies.items():
        common = shared_permissions(source, exposures, commands, search, include_args)
        if not common:
            continue
        sites = {}
        for _, native, header, groups in exposures:
            for group in groups:
                approved = common.intersection(group["headers"])
                if approved:
                    key = header, group["reason"], frozenset(approved)
                    sites.setdefault(key, set()).add(str(native))
        for (header, reason, headers), paths in sites.items():
            group = {"headers": headers, "reason": reason}
            result.extend(dict(rule, dependency_header=header, native_files=sorted(paths))
                          for rule in include_sites(root, source, group))
    return result


def dependency_advice(root, commands, profile_roots, reviewed_groups, search, stack, overlays, include_args=()):
    """Collect per-command grants before deciding which shared sites can be omitted."""
    roots = set(profile_roots)
    groups = [group for group in reviewed_groups if group["dependency_headers"]]
    copies = HeaderCopies(root, stack, search.digests)
    commands = tuple(dict.fromkeys(commands))
    dependencies = {}
    for entry in commands:
        reviewed = {}
        for group in groups:
            if any(entry.source.is_relative_to(root / name) for name in roots.intersection(group["source_roots"])):
                for header in group["dependency_headers"]:
                    reviewed.setdefault(header, []).append(group)
        required = search.required.get(entry, set())
        if not reviewed and not required:
            continue
        exposed, paths = expose_headers(root, entry, reviewed.keys() | required, search, include_args, copies)
        if paths:
            overlays[entry] = paths
        if missing := required - exposed.keys():
            raise ValueError(f"Required header disappeared: {min(missing)}")

        for header, (native, source) in exposed.items():
            if source.is_relative_to(root):
                continue
            dependencies.setdefault(source, []).append((entry, native, header, reviewed.get(header, ())))

    rules = dependency_sites(root, dependencies, commands, search, include_args)
    return rules, copies.originals


def external_advisories(ctx, profile, commands, include_args, overlays, copies):
    """Only grant a rule when every command resolves the same external input."""
    search = ctx.header_search
    for index, rule in enumerate(ctx.rules["advisories"]):
        if profile not in rule["profiles"] or "dependency_header" not in rule:
            continue
        header = rule["dependency_header"]
        paths, sources = set(), []
        for entry in commands:
            found = search.find(entry, header)
            native = search.find_in(include_directories(entry, include_args), header)
            if not native:
                native = search.locate(overlays.get(entry, ()), header)
            if not found or not native or native.is_relative_to(ctx.root):
                continue
            source = found.resolve()
            if source.is_relative_to(ctx.root) or source != Path(copies.get(str(native), native)).resolve():
                continue
            if any(ch in str(native) for ch in "*?:\r\n"):
                raise ValueError(f"Unsafe Cppcheck advisory path: {native}")
            paths.add(str(native))
            sources.append(source)
        if len(sources) == len(commands) and len(set(sources)) == 1:
            yield dict(rule, advisory_index=index, file=str(sources[0]), native_files=sorted(paths))


def batch_headers(ctx, profile, roots, commands, stack):
    """Resolve the same policy inputs for observation and native execution."""
    build = ctx.settings["profiles"][profile]
    include_args = [f"-I{ctx.root}/{path}" for path in build["include_dirs"]]
    reviewed = [group for group in ctx.rules["omitted_system_headers"] if profile in group["profiles"]]
    overlays = {}
    advice, copies = dependency_advice(ctx.root, commands, roots, reviewed,
                                       ctx.header_search, stack, overlays, include_args)
    advice.extend(external_advisories(ctx, profile, commands, include_args, overlays, copies))
    for path, digest in ctx.header_search.digests.items():
        ctx.sources.input_sha256[f"header/{path}"] = digest
    if advice or copies:
        # Temporary overlay paths vary per run. Bind permissions to original files.
        grants = [{key: value for key, value in rule.items() if key != "native_files"} for rule in advice]
        ctx.sources.remember(f"header-policy/{profile}/{commands[0].index}",
                             [grants, sorted(copies.values())])
    return include_args, reviewed, overlays, advice, copies


def verify_external_advice(sources, findings, policy):
    """External advice must retain its profile, exact rule and fingerprinted input."""
    rules = {f"advisories/{i}": item for i, item in enumerate(policy["configured_policy"]["advisories"])
             if "dependency_header" in item}
    if not rules:
        return
    for row in findings["findings"]:
        for key in rules.keys() & set(row["matches"]):
            item = rules[key]
            header = row.get("external_file")
            digest = sources["input_sha256"].get(f"header/{header}")
            declaration = findings["declarations"][key]
            if (not header or row["file"] is not None or not Path(header).is_absolute()
                    or not digest or not re.fullmatch("[0-9a-f]{64}", digest)
                    or row["severity"] == "error" or row["rule"] != item["id"]
                    or row["action"]["profile"] not in item["profiles"]
                    or any(declaration[field] != value for field, value in item.items())):
                raise ValueError(f"Unverified dependency header advisory: {key}")


def matches_include(rule, name, line, message):
    """Require the exact emitted site and header, not just a diagnostic ID."""
    notice = NOTICE.match(message)
    return (rule["file"] == name and rule["line"] == line and
            notice is not None and rule["header"] == notice[1])
