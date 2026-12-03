"""Check the rendered project license and local merge instructions offline."""

import re
import subprocess
import sys
import tempfile
import tomllib
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import TreeBuilder


GUIDE = Path("docs/CONTRIBUTING.md")
GATE = "python3 scripts/local-ci.py --base origin/main"


class RustdocHTML(HTMLParser):
    """Collect the rendered elements and their text, including inline markup."""

    void = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.tree = TreeBuilder()

    def handle_starttag(self, tag, attrs):
        self.tree.start(tag, dict(attrs))
        if tag in self.void:
            self.tree.end(tag)

    def handle_endtag(self, tag):
        if tag not in self.void:
            self.tree.end(tag)

    def handle_data(self, data):
        self.tree.data(data)


def render(path):
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / path.name
        copy.write_text("% Project documentation\n\n" + path.read_text(encoding="utf-8"),
                        encoding="utf-8")
        subprocess.run(["rustdoc", "--markdown-no-toc", "-o", directory, copy], check=True)
        parser = RustdocHTML()
        parser.feed(copy.with_suffix(".html").read_text(encoding="utf-8"))
        parser.close()
        return parser.tree.close()


def links_to_file(readme, url, expected):
    path = Path(unquote(url.path))
    if url.scheme or url.netloc or url.query or path.anchor:
        return False
    target = readme.parent / path
    return target.is_file() and target.resolve() == (readme.parent / expected).resolve()


def links_to_license(readme, href):
    try:
        url = urlsplit(href)
    except ValueError:
        return False
    return not url.fragment and links_to_file(readme, url, "LICENSE")


def check_merge_badge(readme, document):
    links = [link for link in document.iter("a") for image in link.iter("img")
             if image.get("alt") == "Local merge checks"]
    field = "README.md: merge-check badge"
    if len(links) != 1:
        yield f"{field}: expected one linked Local merge checks badge"
        return

    href = links[0].get("href", "")
    try:
        url = urlsplit(href)
    except ValueError:
        url = None
    if url is None or not links_to_file(readme, url, GUIDE):
        yield f"{field} destination: expected {GUIDE.as_posix()}"
        return

    anchor = unquote(url.fragment)
    in_section = False
    for element in render(readme.parent / GUIDE).find("body").iter():
        if element.tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            if in_section:
                break
            in_section = element.get("id") == anchor
        elif in_section and element.tag == "code":
            if any(line.strip() == GATE for line in "".join(element.itertext()).splitlines()):
                return
    if in_section:
        yield f"{field}: {href} must document `{GATE}`"
    else:
        yield f"{field} heading: {href} does not exist"


def license_link(document):
    in_section = False
    for element in document.find("body"):
        if element.tag in {"h1", "h2"}:
            in_section = element.get("id") == "license"
        elif in_section and element.tag == "p":
            link = element.find(".//a")
            if link is not None:
                return link
    return None


def check():
    try:
        with open("Cargo.toml", "rb") as source:
            license_id = tomllib.load(source)["workspace"]["package"]["license"]
        if not isinstance(license_id, str) or not license_id.strip():
            raise ValueError("expected a nonempty license identifier")
    except (KeyError, TypeError, ValueError, OSError) as error:
        yield f"Cargo.toml: workspace.package.license: {error}"
        return

    readme = Path("README.md")
    document = render(readme)
    yield from check_merge_badge(readme, document)
    badges = [(link, image) for link in document.iter("a") for image in link.iter("img")
              if image.get("alt", "").startswith("License:")]
    if len(badges) != 1:
        yield "README.md: license badge label: expected one linked License badge"
    else:
        link, image = badges[0]
        if image.get("alt") != f"License: {license_id}":
            yield f"README.md: license badge label: expected License: {license_id}"
        message = license_id.replace("-", "--")
        if image.get("src") != f"https://img.shields.io/badge/license-{message}-blue.svg":
            yield f"README.md: license badge image URL: expected a {license_id} badge"
        if not links_to_license(readme, link.get("href", "")):
            yield "README.md: license badge link: expected LICENSE"

    link = license_link(document)
    if link is None or "".join(link.itertext()) != license_id:
        yield f"README.md: License section identifier: expected a linked {license_id}"
    if link is not None and not links_to_license(readme, link.get("href", "")):
        yield "README.md: License section link: expected LICENSE"

    airplay = render(Path("docs/airplay.md"))
    components = []
    for table in airplay.iter("table"):
        if table.findtext("thead/tr/th") == "Component":
            for cell in table.findall("tbody/tr/td[1]"):
                text = "".join(cell.itertext()).strip()
                if re.match(r"Crossglide\b", text):
                    components.append(text)
    if components != [f"Crossglide ({license_id})"]:
        yield f"docs/airplay.md: Crossglide row license: expected {license_id}"


if __name__ == "__main__":
    try:
        errors = list(check())
    except (OSError, UnicodeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
    if errors:
        sys.exit("\n".join(errors))
