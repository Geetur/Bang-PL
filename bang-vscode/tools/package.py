"""Build the extension from a Bang checkout with Python 3.10+ and no build dependencies."""

import argparse
import hashlib
import json
import re
import struct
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
    "png": "image/png",
    "vsixmanifest": "text/xml",
    "exe": "application/octet-stream",
}


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def literal_pattern(names):
    return "|".join(re.escape(name) for name in sorted(names, key=lambda s: (-len(s), s)))


def write_archive(path, files, executable=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            entry.create_system = 3
            entry.external_attr = (0o100755 if name in executable else 0o100644) << 16
            archive.writestr(entry, data)


def manifest_xml(manifest, target=None):
    package = ET.Element(
        "PackageManifest",
        {"Version": "2.0.0", "xmlns": "http://schemas.microsoft.com/developer/vsx-schema/2011"},
    )
    metadata = ET.SubElement(package, "Metadata")
    identity = {
        "Id": manifest["name"], "Version": manifest["version"],
        "Language": "en-US", "Publisher": manifest["publisher"],
    }
    if target:
        identity["TargetPlatform"] = target
    ET.SubElement(metadata, "Identity", identity)
    ET.SubElement(metadata, "DisplayName").text = manifest["displayName"]
    ET.SubElement(metadata, "Description").text = manifest["description"]
    ET.SubElement(metadata, "Categories").text = ", ".join(manifest["categories"])
    ET.SubElement(metadata, "GalleryFlags").text = "Public"
    properties = ET.SubElement(metadata, "Properties")
    ET.SubElement(
        properties, "Property",
        {"Id": "Microsoft.VisualStudio.Code.Engine", "Value": manifest["engines"]["vscode"]},
    )
    if icon := manifest.get("icon"):
        ET.SubElement(metadata, "Icon").text = f"extension/{icon}"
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
    if icon:
        ET.SubElement(
            assets,
            "Asset",
            {
                "Type": "Microsoft.VisualStudio.Services.Icons.Default",
                "Path": f"extension/{icon}",
                "Addressable": "true",
            },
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
            {"Extension": extension, "ContentType": CONTENT_TYPES.get(extension.lower(), "text/plain")},
        )
    for name in files:
        if "." not in Path(name).name:
            kind = "application/octet-stream" if name.endswith("/bang-vm") else "text/plain"
            ET.SubElement(root, "Override", {"PartName": f"/{name}", "ContentType": kind})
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

    docs = ROOT / "tools/builtin-descriptions.json"
    descriptions = json.loads(docs.read_text(encoding="utf-8"))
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


def target_for_binary(data):
    if data.startswith(b"\x7fELF") and data[4:6] == b"\x02\x01":
        if struct.unpack_from("<H", data, 18)[0] == 62:
            return "linux-x64"
    if data.startswith(b"MZ"):
        offset = struct.unpack_from("<I", data, 0x3C)[0]
        if data[offset:offset + 4] == b"PE\0\0":
            if struct.unpack_from("<H", data, offset + 4)[0] == 0x8664:
                return "win32-x64"
    if data.startswith(b"\xcf\xfa\xed\xfe") and struct.unpack_from("<I", data, 4)[0] == 0x100000C:
        return "darwin-arm64"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bang-root", type=Path, default=ROOT.parent, help="Bang repository root")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="Output directory")
    parser.add_argument("--stage", type=Path, help="Also write an unpacked extension for testing")
    parser.add_argument("--native", type=Path, help="Include a built Bang VM")
    parser.add_argument("--target", choices=("linux-x64", "win32-x64", "darwin-arm64"))
    parser.add_argument("--source", action="store_true", help="Also write the extension source zip")
    args = parser.parse_args()

    if bool(args.native) != bool(args.target):
        parser.error("--native and --target must be provided together")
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

    icon = manifest.get("icon")
    if icon:
        icon_file = (ROOT / icon.replace("\\", "/")).resolve()
        if not icon_file.is_relative_to(ROOT) or not icon_file.is_file():
            parser.error(f"extension icon {icon!r} must be an existing file inside bang-vscode/")
        icon_data = icon_file.read_bytes()
        png_header = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        if (
            icon_file.suffix.lower() != ".png"
            or len(icon_data) < 24
            or not icon_data.startswith(png_header)
        ):
            parser.error(f"extension icon {icon!r} must be a PNG file")
        if min(struct.unpack_from(">II", icon_data, 16)) < 128:
            parser.error(f"extension icon {icon!r} must be at least 128 × 128 pixels")
        icon = icon_file.relative_to(ROOT).as_posix()
        manifest["icon"] = icon
        source["package.json"] = json_bytes(manifest)
        source[icon] = icon_data

    files = {
        name: data
        for name, data in source.items()
        if name == icon or not name.startswith(("tools/", "test/"))
    }
    source[".gitignore"] = (ROOT / ".gitignore").read_bytes()
    files.update(generated_files(bang_root, grammar))
    executable = None
    if args.native:
        data = args.native.read_bytes()
        try:
            detected = target_for_binary(data)
        except struct.error:
            detected = None
        if detected != args.target:
            parser.error("VM binary does not match the requested target")
        executable = "runtime/bang-vm.exe" if args.target == "win32-x64" else "runtime/bang-vm"
        files[executable] = data
    if args.stage:
        for name, data in files.items():
            path = args.stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if name == executable:
                path.chmod(0o755)

    package = {f"extension/{name}": data for name, data in files.items()}
    package["extension.vsixmanifest"] = manifest_xml(manifest, args.target)
    package["[Content_Types].xml"] = content_types_xml(package)
    stem = f'{manifest["name"]}-{manifest["version"]}'
    name = f"{stem}-{args.target}.vsix" if args.target else f"{stem}.vsix"
    write_archive(args.out / name, package, {f"extension/{executable}"} if executable else ())
    print(args.out / name)
    if args.source:
        write_archive(args.out / f"{stem}-source.zip", {
            f"bang-vscode/{name}": data for name, data in source.items()
        })
        print(args.out / f"{stem}-source.zip")


if __name__ == "__main__":
    main()
