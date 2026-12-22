"""Command-line entry point for Open BP Assistant."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .knowledge import default_pack_dir, load_knowledge_pack, verify_pack_integrity
from .profile import ProfileStore
from .server import run_server
from .solver import solve


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="open-bp", description="Open-Source Peak Arena BP Assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Start the local Web UI server")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8790)

    p_desk = sub.add_parser("desktop", help="Launch standalone sidebar desktop window")
    p_desk.add_argument("--width", type=int, default=380)
    p_desk.add_argument("--height", type=int, default=720)
    p_desk.add_argument("--no-ontop", action="store_true")

    p_verify = sub.add_parser("verify-pack", help="Verify open knowledge pack SHA-256 integrity")
    p_verify.add_argument("--pack-dir", default=None)

    p_solve = sub.add_parser("solve", help="Solve a BP JSON state from CLI")
    p_solve.add_argument("state_json", help="Path to BP state JSON file (or '-' for sample)")
    p_solve.add_argument("--data-dir", default=None)
    p_solve.add_argument("--pack-dir", default=None)

    p_imp = sub.add_parser("import-portraits", help="Import user-owned <hero_id>.png portraits into local user_data/cv_templates/")
    p_imp.add_argument("source_dir", help="Local directory containing <hero_id>.png files")
    p_imp.add_argument("--data-dir", default=None)
    p_imp.add_argument("--pack-dir", default=None)

    args = parser.parse_args(argv)

    if args.command == "serve":
        run_server(host=args.host, port=args.port)
        return 0

    if args.command == "desktop":
        from .desktop import launch_desktop

        return launch_desktop(width=args.width, height=args.height, on_top=not args.no_ontop)

    if args.command == "verify-pack":
        pdir = Path(args.pack_dir) if args.pack_dir else default_pack_dir()
        res = verify_pack_integrity(pdir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "solve":
        pack = load_knowledge_pack(args.pack_dir)
        data_dir = Path(args.data_dir) if args.data_dir else pack.pack_dir.parent / "user_data"
        profile = ProfileStore(data_dir, pack).load()
        if args.state_json == "-":
            state = pack.sample_draft(0)
            state["steps"] = state["steps"][:2]
        else:
            state = json.loads(Path(args.state_json).read_text(encoding="utf-8"))
        out = solve(state, pack, profile)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.command == "import-portraits":
        from PIL import Image

        from .vision import TemplateLibrary

        pack = load_knowledge_pack(args.pack_dir)
        data_dir = Path(args.data_dir) if args.data_dir else pack.pack_dir.parent / "user_data"
        lib = TemplateLibrary(data_dir / "cv_templates")
        src = Path(args.source_dir).resolve()
        imported = 0
        for p in sorted(src.glob("*.png")):
            if p.stem.isdigit() and p.stem in pack.catalog.get("heroes", {}):
                with Image.open(p) as im:
                    lib.save_template_crop(int(p.stem), im)
                    imported += 1
        print(json.dumps({"ok": True, "imported": imported, "templates_dir": str(lib.templates_dir)}, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
