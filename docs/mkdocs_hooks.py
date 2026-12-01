"""MkDocs hook for the reproflow documentation site (see mkdocs.yml).

The Markdown files keep plain relative links, so they read correctly on the repository host too.
For the built site this hook does two things:

1. Includes repository files: a line `<!-- include: ../../CONTRIBUTING.md -->` (path relative to
   the page) is replaced by that file. A non-Markdown file (LICENSE) is included as a text block.
   The page then has no text of its own to drift from the original.
2. Rewrites relative links by what they point to, resolved from the file that contains them (the
   page, or the included file):
   - a documentation page, or a repository file some page includes: a link to that page;
   - any other file in the repository (example sources, scripts, directories): a link to it under
     `repo_url`, on the branch `extra.repo_branch` (default main).
   A link to a path that does not exist is reported as a warning, so `mkdocs build --strict` fails.
"""

from __future__ import annotations

import logging
import os
import posixpath
import re

log = logging.getLogger("mkdocs.hooks.reproflow")

INCLUDE = re.compile(r"^<!--\s*include:\s*(\S+)\s*-->\s*$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
INLINE_LINK = re.compile(r"(\]\()(<[^>]+>|[^)\s]+)((?:\s+\"[^\"]*\")?\))")
REF_LINK = re.compile(r"^(\s{0,3}\[[^\]]+\]:\s+)(\S+)(.*)$")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# HTML attributes with a path (the README's logo uses <picture>/<img>, which GitHub needs)
HTML_ATTR = re.compile(r'(\b(?:src|srcset|href)=")([^"]+)(")')

_included: dict[str, str] = {}  # absolute path of an included file -> src_path of the page


def _roots(config) -> tuple[str, str]:
    docs_dir = os.path.abspath(config["docs_dir"])
    root = os.path.dirname(os.path.abspath(config["config_file_path"]))
    return docs_dir, root


def on_files(files, config):
    """Find the pages that include a repository file, so links to that file can go to the page."""
    _included.clear()
    docs_dir, _ = _roots(config)
    for f in files.documentation_pages():
        path = os.path.join(docs_dir, f.src_path)
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                m = INCLUDE.match(line)
                if m:
                    target = os.path.normpath(os.path.join(os.path.dirname(path), m.group(1)))
                    _included[target] = f.src_path
    return files


def on_page_markdown(markdown, page, config, files):
    docs_dir, root = _roots(config)
    page_path = os.path.join(docs_dir, page.file.src_path)
    out: list[str] = []
    for line in markdown.splitlines(keepends=True):
        m = INCLUDE.match(line)
        if not m:
            out.append(line)
            continue
        target = os.path.normpath(os.path.join(os.path.dirname(page_path), m.group(1)))
        if not os.path.isfile(target):
            log.warning("%s: included file not found: %s", page.file.src_path, m.group(1))
            continue
        with open(target, encoding="utf-8") as fh:
            text = fh.read()
        if not target.endswith(".md"):
            text = "```text\n" + text.rstrip("\n") + "\n```\n"
        out.append(_rewrite(text, target, page, config, files, docs_dir, root))
    return _rewrite("".join(out), page_path, page, config, files, docs_dir, root)


def _rewrite(text, source, page, config, files, docs_dir, root) -> str:
    """Rewrite the relative links of `text`, which comes from the file `source`.

    Links that are already page links (from an include) resolve to the same page again.
    """
    lines = text.splitlines(keepends=True)
    fence = None
    for i, line in enumerate(lines):
        fm = FENCE.match(line)
        if fm:
            marker = fm.group(1)
            if fence is None:
                fence = marker
            elif marker.startswith(fence[0]) and len(marker) >= len(fence):
                fence = None
            continue
        if fence is not None:
            continue

        def repl(m, html=False):
            return m.group(1) + _target(m.group(2), source, page, config, files, docs_dir, root,
                                        html) + m.group(3)

        line = INLINE_LINK.sub(repl, line)
        line = REF_LINK.sub(repl, line)
        line = HTML_ATTR.sub(lambda m: repl(m, html=True), line)
        lines[i] = line
    return "".join(lines)


def _site_link(f, page) -> str:
    """A link from `page` to the file `f` as a URL in the built site.

    MkDocs rewrites Markdown links to documentation files, but not raw HTML attributes: with
    directory URLs a page `overview.md` is served at `overview/`, so an `<img src>` has to be
    relative to that URL, not to the source file.
    """
    page_url = page.url or ""
    base = page_url if page_url.endswith("/") or not page_url else posixpath.dirname(page_url)
    link = posixpath.relpath(f.url or ".", base or ".")
    return link + "/" if f.url.endswith("/") and not link.endswith("/") else link


def _target(url, source, page, config, files, docs_dir, root, html=False) -> str:
    bare = url[1:-1] if url.startswith("<") else url
    if not bare or bare.startswith("#") or bare.startswith("/") or SCHEME.match(bare):
        return url
    path, _, fragment = bare.partition("#")
    fragment = "#" + fragment if fragment else ""
    resolved = os.path.normpath(os.path.join(os.path.dirname(source), path))
    page_dir = os.path.dirname(os.path.join(docs_dir, page.file.src_path))

    # a documentation page (not excluded), or a file some page includes
    if resolved.startswith(docs_dir + os.sep):
        f = files.get_file_from_path(os.path.relpath(resolved, docs_dir))
        excluded = f is not None and getattr(f, "inclusion", None) is not None and f.inclusion.is_excluded()
        if f is not None and not excluded:
            if html:
                return _site_link(f, page) + fragment
            return os.path.relpath(resolved, page_dir).replace(os.sep, "/") + fragment
    if resolved in _included:
        if html:
            f = files.get_file_from_path(_included[resolved])
            if f is not None:
                return _site_link(f, page) + fragment
        target = os.path.join(docs_dir, _included[resolved])
        return os.path.relpath(target, page_dir).replace(os.sep, "/") + fragment

    # any other repository file: a link to the repository
    if resolved != root and not resolved.startswith(root + os.sep):
        log.warning("%s: link outside the repository: %s", page.file.src_path, url)
        return url
    if not os.path.exists(resolved):
        log.warning("%s: link to a missing file: %s (from %s)", page.file.src_path, url,
                    os.path.relpath(source, root))
        return url
    repo_url = (config.get("repo_url") or "").rstrip("/")
    if not repo_url:
        log.warning("%s: repo_url is not set; cannot link %s", page.file.src_path, url)
        return url
    branch = config.get("extra", {}).get("repo_branch", "main")
    kind = "tree" if os.path.isdir(resolved) else "blob"
    rel = os.path.relpath(resolved, root).replace(os.sep, "/")
    return f"{repo_url}/{kind}/{branch}/{rel}{fragment}" if rel != "." else repo_url
