"""Create the self-contained viewer from the native scene and transport archives."""

import argparse
import base64
import json
from pathlib import Path

import package_fields

HERE = Path(__file__).resolve().parent


def data_uri(file):
    return "data:image/png;base64," + base64.b64encode(file.read_bytes()).decode("ascii")


def assets(catalog, cache, root, compact):
    fields = []
    for s in catalog["scenes"]:
        if not compact:
            s["image"] = data_uri(root / "previews" / s["key"] / "lit.png")
        for frame in s["frames"]:
            tag = frame["tag"]
            assert tag.replace("-", "").isalnum()
            encoded = base64.b64encode((cache / (tag + ".deflate")).read_bytes()).decode("ascii")
            fields.append(f'<script id="blob-{tag}" type="application/octet-stream">{encoded}</script>')
    return json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c"), "\n".join(
        fields
    )


def page(root, cache, compact=False):
    catalog = json.loads((cache / "catalog.json").read_text(encoding="utf8"))
    if compact:
        catalog["scenes"] = [
            s
            for s in catalog["scenes"]
            if s["key"] in ("torches", "lanterns", "magma", "storm", "lake", "city")
        ]
        for s in catalog["scenes"]:
            s["frames"] = s["frames"][:1]
    index, fields = assets(catalog, cache, root, compact)
    base = "compact" if compact else "viewer"
    html = (HERE / (base + ".html")).read_text(encoding="utf8")
    for marker, filename in [
        ("__STYLE__", base + ".css"),
        ("__RESOLVE__", "resolve.js"),
        ("__UI__", base + ".js"),
    ]:
        text = (HERE / filename).read_text(encoding="utf8")
        assert "</script" not in text.casefold()
        html = html.replace(marker, text)
    return html.replace("__CATALOG__", index).replace("__FIELDS__", fields)


def publish(root, cache, compact=False):
    file = cache.parent / "inline.html" if compact else root / "EmissionLab.html"
    content = page(root, cache, compact)
    file.write_bytes(content.encode("utf8"))
    print(file.name, file.stat().st_size, "bytes")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=package_fields.OUTPUT)
    cli.add_argument("--cache", type=Path, default=package_fields.CACHE)
    cli.add_argument("--compact", action="store_true")
    cli.add_argument("--repack", action="store_true")
    args = cli.parse_args()
    if args.repack:
        package_fields.main(args.root.resolve(), args.cache.resolve())
    publish(args.root.resolve(), args.cache.resolve(), args.compact)
