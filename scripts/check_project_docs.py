"""Check Crossglide's published license and local merge instructions offline."""

import posixpath
import re
import sys
import tomllib
from pathlib import Path

BADGE = re.compile(r"\[!\[([^\]\n]*)\]\(([^)\n]+)\)\]\(([^)\n]+)\)")
GUIDE = "docs/CONTRIBUTING.md"
GATE = "python3 scripts/local-ci.py --base origin/main"


def read_markdown(path, *, include_examples=False):
    """Return (line, is_example) pairs for prose and fenced example contents."""
    fence = ""
    list_indents = []
    in_comment = False
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.expandtabs(4)
        indent = len(line) - len(line.lstrip(" "))
        # Fence indentation is relative to the containing list item's content.
        while line.strip() and list_indents and indent < list_indents[-1]:
            list_indents.pop()
            fence = ""
        if list_indents:
            line = line[list_indents[-1]:]
        if not fence and not in_comment:
            item = re.match(r"^ {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?: {1,4}(?! )| )", line)
            if item:
                list_indents.append((list_indents[-1] if list_indents else 0) + item.end())
                line = line[item.end():]

        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip(" \t"):
                fence = ""
            elif include_examples:
                yield line, True
            continue

        if not in_comment and marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            continue

        visible = ""
        while line:
            delimiter = "-->" if in_comment else "<!--"
            prefix, found, line = line.partition(delimiter)
            if not in_comment:
                visible += prefix
            if found:
                in_comment = not in_comment
        yield visible, False


def sections(lines):
    """Pair each published heading with the instructions immediately beneath it."""
    title = None
    body = []
    for line, is_example in lines:
        heading = re.fullmatch(r"#{1,6} +(.+?) *", line)
        if heading and not is_example:
            if title is not None:
                yield title, "\n".join(body)
            title = heading[1]
            body = []
            continue
        body.append(line)
    if title is not None:
        yield title, "\n".join(body)


def local_file(link, expected):
    return (not link.startswith("/") and posixpath.normpath(link) == expected
            and Path(link).is_file() and Path(link).resolve() == Path(expected).resolve())


def check():
    try:
        with open("Cargo.toml", "rb") as source:
            license_id = tomllib.load(source)["workspace"]["package"]["license"]
        if not isinstance(license_id, str) or not license_id.strip():
            raise ValueError("expected a nonempty license identifier")
    except (KeyError, TypeError, ValueError, OSError) as error:
        yield f"Cargo.toml: workspace.package.license: {error}"
        return

    readme = list(read_markdown("README.md"))
    badges = [badge for line, _ in readme for badge in BADGE.findall(line)]
    licenses = [badge for badge in badges if badge[0].startswith("License:")]
    if len(licenses) != 1:
        yield "README.md: license badge label: expected one linked License badge"
    else:
        label, image, target = licenses[0]
        if label != f"License: {license_id}":
            yield f"README.md: license badge label: expected License: {license_id}"
        message = license_id.replace("-", "--")
        if image != f"https://img.shields.io/badge/license-{message}-blue.svg":
            yield f"README.md: license badge image URL: expected a {license_id} badge"
        if not local_file(target, "LICENSE"):
            yield "README.md: license badge link: expected LICENSE"

    body = next((text for title, text in sections(readme) if title == "License"), "")
    link = re.search(r"\[([^\]\n]+)\]\(([^)\n]+)\)", body)
    if not link or link[1] != license_id:
        yield f"README.md: License section identifier: expected a linked {license_id}"
    if link and not local_file(link[2], "LICENSE"):
        yield "README.md: License section link: expected LICENSE"

    airplay = "\n".join(line for line, _ in read_markdown("docs/airplay.md"))
    cells = re.findall(r"^\|[ \t]*(Crossglide\b[^|\n]*)\|", airplay, re.MULTILINE)
    if [cell.strip() for cell in cells] != [f"Crossglide (`{license_id}`)"]:
        yield f"docs/airplay.md: Crossglide row license: expected {license_id}"

    targets = [target for label, _, target in badges if label == "Local merge checks"]
    if len(targets) != 1:
        yield "README.md: merge-check badge: expected one linked Local merge checks badge"
        return
    path, _, anchor = targets[0].partition("#")
    if not local_file(path, GUIDE):
        yield f"README.md: merge-check badge destination: expected {GUIDE}"
        return
    for heading, text in sections(read_markdown(path, include_examples=True)):
        slug = re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
        if slug == anchor:
            if f"`{GATE}`" not in text and GATE not in (line.strip() for line in text.splitlines()):
                yield f"README.md: merge-check badge: {targets[0]} must document `{GATE}`"
            return
    yield f"README.md: merge-check badge heading: {targets[0]} does not exist"


if __name__ == "__main__":
    try:
        errors = list(check())
    except (OSError, UnicodeError) as error:
        sys.exit(str(error))
    if errors:
        sys.exit("\n".join(errors))
