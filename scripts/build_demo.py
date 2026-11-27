"""Build the static in-browser demo: the real dashboard code running on stlite (Streamlit on Pyodide).

    python scripts/export_demo_snapshot.py --db data/marketdesk.duckdb      # 1. freeze the data
    python scripts/build_demo.py --out ../showcase/demo/market-desk         # 2. write index.html + files

The output is plain static files with relative URLs, so it works from any sub-path (e.g. GitHub Pages at
/demo/market-desk/). Serve it with `python -m http.server` to try it locally; it won't load from file://.
In the browser `sys.platform == "emscripten"`, which switches the app into demo mode (see marketdesk.config.DEMO).
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from marketdesk import snapshot  # noqa: E402

STLITE_VERSION = "1.12.2"  # pinned; bundles Streamlit 1.65 on Pyodide (Python 3.14)
REQUIREMENTS = ["pandas", "altair", "pyyaml"]  # pyarrow/numpy come with Streamlit; duckdb/yfinance not needed

CODE = ["dashboard/*.py", "dashboard/app_pages/*.py", "marketdesk/*.py", "config/*.yaml", "config/*.csv"]
# Mounted path -> published path. Published names avoid leading dots so any static host serves them.
RENAMES = {".streamlit/config.toml": "app/streamlit_config.toml"}
# Theme fonts given as "'Name':https://..." break stlite's renderer (a react-helmet error leaves the page blank),
# so the published config names the family only and index.html loads the stylesheet itself.
FONT_LINE = re.compile(r"""^(font|codeFont)\s*=\s*"'([^']+)':(https://[^"]+)"\s*$""", re.M)

TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, shrink-to-fit=no" />
  <title>Market Desk · live snapshot</title>
  <meta name="description" content="Market Desk, a Streamlit dashboard, running in your browser on a frozen data snapshot (as of {as_of})." />
  <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='%2360A5FA' d='M3 17l5-6 4 4 6-8 3 3v8H3z'/%3E%3C/svg%3E" />
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@stlite/browser@{version}/build/stlite.css" />
{font_links}  <style>
    html, body {{ margin: 0; background: #0F172A; color: #F1F5F9; font-family: Inter, system-ui, sans-serif; }}
    #boot {{ position: fixed; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center;
             gap: 10px; text-align: center; padding: 16px; z-index: -1; }}
    #boot small {{ color: #94A3B8; max-width: 34em; line-height: 1.5; }}
  </style>
</head>
<body>
  <div id="boot">
    <strong>Starting Market Desk in your browser…</strong>
    <small>Python, pandas and Streamlit load via WebAssembly (Pyodide). The first visit takes 10&ndash;30 seconds;
      after that the browser cache makes it quicker. Data is a frozen snapshot as of {as_of}.</small>
  </div>
  <div id="root"></div>
  <script type="module">
    import {{ mount }} from "https://cdn.jsdelivr.net/npm/@stlite/browser@{version}/build/stlite.js";
    const files = {files};
    mount(
      {{
        entrypoint: "dashboard/app.py",
        requirements: {requirements},
        files: Object.fromEntries(Object.entries(files).map(([path, url]) => [path, {{ url }}])),
        streamlitConfig: {{ "client.toolbarMode": "minimal", "client.showErrorDetails": true }},
      }},
      document.getElementById("root"),
    );
  </script>
</body>
</html>
"""


def collect() -> dict[Path, str]:
    """Source file -> mounted path (relative to the Pyodide home dir, which plays the repo root)."""
    out = {}
    for pattern in CODE:
        for src in sorted(ROOT.glob(pattern)):
            out[src] = src.relative_to(ROOT).as_posix()
    out[ROOT / ".streamlit" / "config.toml"] = ".streamlit/config.toml"
    return out


def browser_config(text: str) -> tuple[str, list[str]]:
    """Streamlit config with URL-sourced theme fonts reduced to family names, plus the stylesheet URLs."""
    urls = []

    def plain(m: re.Match) -> str:
        urls.append(m.group(3))
        fallback = "monospace" if m.group(1) == "codeFont" else "sans-serif"
        return f'{m.group(1)} = "{m.group(2)}, {fallback}"'

    return FONT_LINE.sub(plain, text), urls


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True, help="output directory, e.g. showcase/demo/market-desk")
    ap.add_argument("--snapshot", type=Path, default=ROOT / "snapshot", help="from export_demo_snapshot.py")
    ap.add_argument("--stlite", default=STLITE_VERSION, help="@stlite/browser version (pinned)")
    args = ap.parse_args(argv)

    if not snapshot.exists(args.snapshot):
        ap.error(f"no snapshot in {args.snapshot}; run scripts/export_demo_snapshot.py first")
    as_of = snapshot.manifest(args.snapshot).get("as_of", "")

    out = args.out.resolve()
    for sub in ("app", "data"):
        shutil.rmtree(out / sub, ignore_errors=True)

    sources = collect()
    for src in sorted(args.snapshot.glob("*.parquet")) + [args.snapshot / "manifest.json"]:
        sources[src] = f"snapshot/{src.name}"

    files, font_urls = {}, []
    for src, mounted in sources.items():
        published = RENAMES.get(mounted) or (f"data/{src.name}" if mounted.startswith("snapshot/") else f"app/{mounted}")
        dest = out / published
        dest.parent.mkdir(parents=True, exist_ok=True)
        if mounted == ".streamlit/config.toml":
            text, font_urls = browser_config(src.read_text())
            dest.write_text(text)
        else:
            shutil.copyfile(src, dest)
        digest = hashlib.sha1(dest.read_bytes()).hexdigest()[:10]  # cache-buster: changes only when the file does
        files[mounted] = f"./{published}?v={digest}"

    (out / "index.html").write_text(TEMPLATE.format(
        version=html.escape(args.stlite),
        font_links="".join(f'  <link rel="stylesheet" href="{html.escape(u)}" />\n' for u in font_urls),
        as_of=html.escape(as_of or "the last export"),
        files=json.dumps(files, indent=6).replace("\n}", "\n    }"), requirements=json.dumps(REQUIREMENTS)))

    total = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"Wrote {out}/index.html with {len(files)} files ({total / 1e6:.1f} MB), stlite {args.stlite}, data as of {as_of}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
