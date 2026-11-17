"""Copies pyfac-12's recruiting site (recruit/) and admin app (admin/) into apps/, then applies the fog's patches
(fog-patches/<app>/*.patch, in name order), so the fog runs them with its own changes (sign-in by username and
password, …).

    python tools/sync_apps.py [path/to/pyfac-12]        copy and patch every app
    python tools/sync_apps.py --pristine admin          copy one app without the patches (to write a new patch:
                                                        change apps/admin, then `git diff --no-index` against this)

apps/<app> is generated: pyfac-12 is only read (never changed for the fog), and only as of its last commit, never
its working tree (tools/committed.py); the fog's changes are the patches. apps/<app>/SNAPSHOT.md records the commit
and the patches applied. Never copied: .env files, keys, node_modules."""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from committed import committed  # noqa: E402

FOG = Path(__file__).resolve().parent.parent
APPS = ("recruit", "admin")
NEVER = re.compile(r"(^|/)\.env(\.[a-z]+)?$|(^|/)node_modules/|\.(key|pem|p12)$")


def copy(src_root: Path, app: str) -> tuple[Path, int, str, list[str]]:
    dest = FOG / "apps" / app
    everything, commit, dirty = committed(src_root / app)
    files = {f: b for f, b in everything.items() if not NEVER.search(f)}
    if not files:
        sys.exit(f"nothing committed under {src_root / app}")
    if dest.exists():
        for item in dest.iterdir():
            if item.name != "node_modules":                  # installed packages survive a sync
                shutil.rmtree(item) if item.is_dir() else item.unlink()
    for f, content in files.items():
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        # Text with LF line ends, whatever pyfac-12 committed (some of its files have CRLF): the fog's patches are LF,
        # so a copy and its patches always line up.
        (dest / f).write_bytes(content if bytes([0]) in content else content.replace(bytes([13, 10]), bytes([10])))
    return dest, len(files), commit, dirty


def patch(app: str) -> list[str]:
    applied = []
    for p in sorted((FOG / "fog-patches" / app).glob("*.patch")):
        r = subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", f"--directory=apps/{app}", str(p)],
                           cwd=FOG, capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"{p.name} doesn't apply to {app} any more (pyfac-12 changed it):\n{r.stderr}\n"
                     f"Rewrite the patch: python tools/sync_apps.py --pristine {app}, redo the change, diff again.")
        applied.append(p.name)
    return applied


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", nargs="?", default=str(FOG.parent / "pyfac-12"), help="the pyfac-12 checkout")
    ap.add_argument("--pristine", choices=APPS, help="copy this app only, without the fog's patches")
    args = ap.parse_args()
    src = Path(args.source).resolve()
    for app in ([args.pristine] if args.pristine else APPS):
        if not (src / app / "package.json").exists():
            sys.exit(f"no {app}/ in {src}")
        dest, count, commit, dirty = copy(src, app)
        applied = [] if args.pristine else patch(app)
        lines = [f"# apps/{app}: pyfac-12's {app}/, with the fog's patches", "",
                 "Generated: don't edit here. Add or change a patch in fog-patches/, then `python tools/sync_apps.py`.", "",
                 f"- Commit: `{commit}` (pyfac-12's last commit; its working tree is never copied)",
                 f"- Synced: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, {count} files",
                 f"- Not copied: {len(dirty)} uncommitted change(s) in pyfac-12's {app}/ at the time",
                 f"- Patches: {', '.join(applied) if applied else 'none (pristine copy)'}"]
        (dest / "SNAPSHOT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"apps/{app} from {src.name} @ {commit}: {count} files, "
              f"{'pristine' if args.pristine else str(len(applied)) + ' patch(es)'}"
              + (f", {len(dirty)} uncommitted change(s) left out" if dirty else ""))


if __name__ == "__main__":
    main()
