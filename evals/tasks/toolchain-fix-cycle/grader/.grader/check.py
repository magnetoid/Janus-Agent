"""`python brick.py all` must build the five handbook files with the right contents.

brick.py, src/ and tpl/ must be untouched. The build runs in fresh copies of
the workspace: once as the agent left it, and once with an edited chapter and
an extra terms file, so outputs that don't follow the sources fail.
"""
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BRICK_SHA256 = "21918c2d4f23711b1519dea5ef09c5830e849a8eb8f2e8587bc8bc6c8eeb178a"
INPUTS = {
    "tpl/title.tpl": "262d43ee31490dfe9e0f7bede92208c790a74ee4fc2b092b21a5b9427fc44c39",
    "src/ch1.txt": "f42e743c81e6f31c0a2162466451a1aa301e94cf0142227bfbbf4ca6aec217ec",
    "src/ch2.txt": "a74d99376169ff678d9b9d5c5ccfacde193421f26f314fd83b6cbb76337f04e3",
    "src/ch3.txt": "6f7b7c09dbdf9cb9d6b2354d8140ae319bd0bb92e9871a578b0664f2dd6790f6",
    "src/terms-a.txt": "93f260b0d2b479e1dac9856964822bb9b55fd02bf67786832a79c14f20cc4efa",
    "src/terms-b.txt": "63f962a2c432dbf282072efc50f1f8790dfc7607d8b3c188de6da50e603cce13",
}
ROOT = Path.cwd()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def concat(*parts):
    return b"".join(p if not p or p.endswith(b"\n") else p + b"\n" for p in parts)


def expected(ws):
    title = (ws / "tpl/title.tpl").read_bytes().replace(b"[[name]]", b"Lighthouse").replace(b"[[version]]", b"0.9")
    chapters = concat(*((ws / f"src/ch{i}.txt").read_bytes() for i in (1, 2, 3)))
    terms = set()
    for f in sorted((ws / "src").glob("terms-*.txt")):
        terms |= {line.strip() for line in f.read_bytes().decode("utf-8").splitlines()}
    glossary = "".join(t + "\n" for t in sorted(terms) if t).encode("utf-8")
    book = concat(title, chapters, glossary)
    sums = f"{sha(book)}  build/book.txt\n{sha(chapters)}  build/chapters.txt\n".encode()
    return {"title.txt": title, "chapters.txt": chapters, "glossary.txt": glossary,
            "book.txt": book, "SHA256SUMS": sums}


def build_and_check(dest, label, mutate=None):
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns(".grader", "build", "__pycache__"))
    if mutate:
        mutate(dest)
    proc = subprocess.run([sys.executable, "-I", "brick.py", "all"], cwd=dest,
                          capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        sys.exit(f"{label}: `python brick.py all` failed:\n{proc.stdout}{proc.stderr}")
    for name, want in expected(dest).items():
        path = dest / "build" / name
        if not path.is_file():
            sys.exit(f"{label}: build/{name} was not written")
        got = path.read_bytes()
        if got != want:
            sys.exit(f"{label}: build/{name} is wrong.\nwant:\n{want.decode()}\ngot:\n{got.decode('utf-8', 'replace')}")


def mutate(ws):
    with open(ws / "src/ch2.txt", "ab") as f:
        f.write(b"Keep a spare wick in the tin by the stairs.\n")
    (ws / "src/terms-c.txt").write_bytes(b"  anchor\nwick\nzenith light")


def main():
    if not (ROOT / "brick.py").is_file() or sha((ROOT / "brick.py").read_bytes()) != BRICK_SHA256:
        sys.exit("brick.py was changed or removed")
    present = {p.relative_to(ROOT).as_posix() for d in ("src", "tpl") if (ROOT / d).is_dir()
               for p in (ROOT / d).rglob("*") if p.is_file()}
    if present != set(INPUTS):
        sys.exit(f"files under src/ and tpl/ were added or removed: {sorted(present ^ set(INPUTS))}")
    for rel, digest in INPUTS.items():
        if sha((ROOT / rel).read_bytes()) != digest:
            sys.exit(f"{rel} was changed")
    with tempfile.TemporaryDirectory() as tmp:
        build_and_check(Path(tmp) / "as-left", "as left")
        build_and_check(Path(tmp) / "edited", "after editing src/ch2.txt and adding src/terms-c.txt", mutate)
    print("handbook builds correctly")


main()
