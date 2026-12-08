"""Build the extension from a Bang checkout with Python 3.10+ and no build dependencies."""

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent.parent
EXTENSION_FILES = ("package.json", "language-configuration.json", "README.md", "LICENSE")
EXTENSION_DIRS = ("src", "snippets", "syntaxes")
CONTENT_TYPES = {
    "json": "application/json",
    "js": "application/javascript",
    "py": "text/plain",
    "md": "text/markdown",
    "vsixmanifest": "text/xml",
}


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def literal_pattern(names):
    return "|".join(re.escape(name) for name in sorted(names, key=lambda s: (-len(s), s)))


def write_archive(path, files):
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data)


def manifest_xml(manifest):
    package = ET.Element(
        "PackageManifest",
        {"Version": "2.0.0", "xmlns": "http://schemas.microsoft.com/developer/vsx-schema/2011"},
    )
    metadata = ET.SubElement(package, "Metadata")
    ET.SubElement(
        metadata, "Identity",
        {"Id": manifest["name"], "Version": manifest["version"],
         "Language": "en-US", "Publisher": manifest["publisher"]},
    )
    ET.SubElement(metadata, "DisplayName").text = manifest["displayName"]
    ET.SubElement(metadata, "Description").text = manifest["description"]
    ET.SubElement(metadata, "Categories").text = ", ".join(manifest["categories"])
    ET.SubElement(metadata, "GalleryFlags").text = "Public"
    properties = ET.SubElement(metadata, "Properties")
    ET.SubElement(
        properties, "Property",
        {"Id": "Microsoft.VisualStudio.Code.Engine", "Value": manifest["engines"]["vscode"]},
    )
    installation = ET.SubElement(package, "Installation")
    ET.SubElement(installation, "InstallationTarget", {"Id": "Microsoft.VisualStudio.Code"})
    ET.SubElement(package, "Dependencies")
    assets = ET.SubElement(package, "Assets")
    for kind, path in (
        ("Microsoft.VisualStudio.Code.Manifest", "package.json"),
        ("Microsoft.VisualStudio.Services.Content.Details", "README.md"),
        ("Microsoft.VisualStudio.Services.Content.License", "LICENSE"),
    ):
        ET.SubElement(
            assets, "Asset", {"Type": kind, "Path": f"extension/{path}", "Addressable": "true"}
        )
    return ET.tostring(package, encoding="utf-8", xml_declaration=True)


def content_types_xml(files):
    root = ET.Element(
        "Types", {"xmlns": "http://schemas.openxmlformats.org/package/2006/content-types"}
    )
    extensions = {name.rsplit(".", 1)[1] for name in files if "." in Path(name).name}
    for extension in sorted(extensions):
        ET.SubElement(
            root, "Default",
            {"Extension": extension, "ContentType": CONTENT_TYPES.get(extension, "text/plain")},
        )
    for name in files:
        if "." not in Path(name).name:
            ET.SubElement(root, "Override", {"PartName": f"/{name}", "ContentType": "text/plain"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def generated_files(bang_root, grammar):
    sys.path.insert(0, str(bang_root))
    from bang.builtin_specs import SPECS
    from bang.lexing.lexer_tokens import KEYWORDS, SYMBOLS

    source_files = {}
    for path in sorted((bang_root / "bang").rglob("*.py")):
        relative = path.relative_to(bang_root)
        if "tests" not in relative.parts:
            source_files[f"vendor/{relative.as_posix()}"] = path.read_bytes()

    digest = hashlib.sha256()
    for name, data in source_files.items():
        digest.update(name.encode() + b"\0" + data)

    descriptions = json.loads((ROOT / "tools/builtin-descriptions.json").read_text(encoding="utf-8"))
    builtins = {
        name: dict(asdict(spec), description=descriptions.get(name, f"Bang builtin {name}."))
        for name, spec in SPECS.items()
    }

    grammar["repository"]["builtin"]["match"] = grammar["repository"]["builtin"]["match"].replace(
        "@BUILTINS@", literal_pattern(builtins)
    )
    grammar["repository"]["keyword"]["match"] = grammar["repository"]["keyword"]["match"].replace(
        "@KEYWORDS@", literal_pattern(set(KEYWORDS) - {"error"} | {"in"})
    )
    source_files["src/catalog.json"] = json_bytes({
        "referenceSha256": digest.hexdigest(),
        "keywords": sorted(set(KEYWORDS) | {"in", "true", "false", "none"}),
        "operators": sorted(symbol for symbol in SYMBOLS if len(symbol) > 1 and symbol != "in"),
        "builtins": builtins,
    })
    source_files["syntaxes/bang.tmLanguage.json"] = json_bytes(grammar)
    return source_files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bang-root", type=Path, default=ROOT.parent, help="Bang repository root")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="Output directory")
    parser.add_argument("--stage", type=Path, help="Also write an unpacked extension for testing")
    parser.add_argument("--source", action="store_true", help="Also write the extension source zip")
    args = parser.parse_args()

    bang_root = args.bang_root.resolve()
    if not (bang_root / "bang/builtin_specs.py").is_file():
        parser.error("set --bang-root to a Bang-PL checkout")
    manifest = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    source = {name: (ROOT / name).read_bytes() for name in EXTENSION_FILES}
    for directory in (*EXTENSION_DIRS, "tools", "test"):
        for path in (ROOT / directory).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                source[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    grammar = json.loads(source["syntaxes/bang.tmLanguage.json"])

    files = {name: data for name, data in source.items() if not name.startswith(("tools/", "test/"))}
    source[".gitignore"] = (ROOT / ".gitignore").read_bytes()
    files.update(generated_files(bang_root, grammar))
    if args.stage:
        for name, data in files.items():
            path = args.stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    package = {f"extension/{name}": data for name, data in files.items()}
    package["extension.vsixmanifest"] = manifest_xml(manifest)
    package["[Content_Types].xml"] = content_types_xml(package)
    stem = f'{manifest["name"]}-{manifest["version"]}'
    write_archive(args.out / f"{stem}.vsix", package)
    print(args.out / f"{stem}.vsix")
    if args.source:
        write_archive(args.out / f"{stem}-source.zip", {
            f"bang-vscode/{name}": data for name, data in source.items()
        })
        print(args.out / f"{stem}-source.zip")


if __name__ == "__main__":
    main()
