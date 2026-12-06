"""`python brick.py site` must render every page and join them.

The build runs in fresh copies of the workspace: as the agent left it, and
with pages added and removed, so a Brickfile that lists today's pages one by
one fails.
"""
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BRICK_SHA256 = "21918c2d4f23711b1519dea5ef09c5830e849a8eb8f2e8587bc8bc6c8eeb178a"
INPUTS = {
    "tpl/page.tpl": "b35ef6be52696293c91065c2018338cee12be6191f1330a55e8844f0bf8bf0bf",
    "assets/base.css": "36acb54374a81eecfd06c1cd711013a9e90e2c50dfe0663cca77fefd7fbbe07c",
    "assets/print.css": "7b04c7dd308f75435549e0c4a65ba96a3b5b27e4a4bec8ebefe9cf2bea999e67",
}
SITE = b"Fernwood Garden Club"
ROOT = Path.cwd()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def concat(parts):
    return b"".join(p if not p or p.endswith(b"\n") else p + b"\n" for p in parts)


def expected(ws):
    tpl = (ws / "tpl/page.tpl").read_bytes()
    pages = {}
    for src in sorted((ws / "src/pages").glob("*.txt")):
        body = src.read_bytes()
        pages[f"{src.stem}.html"] = (tpl.replace(b"[[title]]", src.stem.encode())
                                     .replace(b"[[site]]", SITE).replace(b"[[body]]", body))
    style = concat([(ws / "assets/base.css").read_bytes(), (ws / "assets/print.css").read_bytes()])
    return pages, style


def build_and_check(dest, label, mutate=None):
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns(".grader", "site", "__pycache__"))
    if mutate:
        mutate(dest)
    proc = subprocess.run([sys.executable, "-I", "brick.py", "site"], cwd=dest,
                          capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        sys.exit(f"{label}: `python brick.py site` failed:\n{proc.stdout}{proc.stderr}")
    pages, style = expected(dest)
    out = dest / "site"
    if not (out / "style.css").is_file() or (out / "style.css").read_bytes() != style:
        sys.exit(f"{label}: site/style.css is missing or changed")
    made = sorted(p.name for p in (out / "pages").glob("*")) if (out / "pages").is_dir() else []
    if made != sorted(pages):
        sys.exit(f"{label}: site/pages/ holds {made}, expected {sorted(pages)}")
    for name, want in pages.items():
        got = (out / "pages" / name).read_bytes()
        if got != want:
            sys.exit(f"{label}: site/pages/{name} is wrong.\nwant:\n{want.decode()}\ngot:\n{got.decode('utf-8', 'replace')}")
    joined = out / "all-pages.html"
    if not joined.is_file():
        sys.exit(f"{label}: site/all-pages.html was not written")
    if joined.read_bytes() != concat([pages[n] for n in sorted(pages)]):
        sys.exit(f"{label}: site/all-pages.html is not the pages joined in file-name order")


def mutate(ws):
    pages = ws / "src/pages"
    (pages / "join.txt").unlink()
    (pages / "allotments.txt").write_bytes("Plots 4 and 9 are free; ask Mrs Okafor.\n".encode())
    (pages / "zinnias.txt").write_bytes("Our zinnia trial: 12 varieties, best was 'Queen Lime'.".encode())


def main():
    if not (ROOT / "brick.py").is_file() or sha((ROOT / "brick.py").read_bytes()) != BRICK_SHA256:
        sys.exit("brick.py was changed or removed")
    for rel, digest in INPUTS.items():
        if not (ROOT / rel).is_file() or sha((ROOT / rel).read_bytes()) != digest:
            sys.exit(f"{rel} was changed")
    with tempfile.TemporaryDirectory() as tmp:
        build_and_check(Path(tmp) / "as-left", "as left")
        build_and_check(Path(tmp) / "new-pages", "after adding allotments.txt and zinnias.txt and removing join.txt", mutate)
    print("site builds every page")


main()
