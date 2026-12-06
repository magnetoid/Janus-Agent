"""`python brick.py dist` must produce exactly what build_all.py produces.

The reference is the grader's own copy of the original build_all.py. Both run
on fresh copies of the workspace: as the agent left it, and with sources
added, changed and removed, so outputs that only match today's files fail.
"""
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BRICK_SHA256 = "21918c2d4f23711b1519dea5ef09c5830e849a8eb8f2e8587bc8bc6c8eeb178a"
INPUTS = {
    "LICENSE": "868294af691ce54006d4f36d450542f51558160549c7156eb52fd13b365a05b4",
    "data/stopwords-de.txt": "34a0f2e5067b7c3ce81f1ab6e4494e2857adc3ce96261274296163fa61b870fc",
    "data/stopwords-en.txt": "5fa00b6ea4a1da20f6b2a8663105c07d8778ecf225497de512d3d08bf97c3e43",
    "data/stopwords-fr.txt": "61b802ef878251e6e898dfa20fae4bd192a8c36b06123705ea2a7c2ab08d2d1d",
    "docs/blurb.txt": "01685d4c8625efe22e96cd658be4848804d86b52f9db585a6493608d1dbe323d",
    "docs/topics/_plugin-api.md": "d83233b1703ab56c7b2e11f9f982f67818079659f24e9d0be105f4445439f71a",
    "docs/topics/getting-started.md": "c81c00f337f65ee96ebcf97e15ef3f357a5bbbeddd3035d2c7425800ec2cb2ff",
    "docs/topics/quotes.md": "93bd9249d1069002b0abf8d2132addca1ccbfcdca88593cb39ca63eac757c56c",
    "docs/topics/word-counts.md": "9c902e6b4add8ec3b6d5a43a3664b41952001e7098b98555539fa8aeb426cb1b",
    "src/count.ql": "15971d6662e66be9a9fee5b96bb4c48978a08c866ddabdae57a63109575a4f53",
    "src/header.txt": "b0eaa29078c70f1f357284b5564cc507a410a9ac36f4404f4a0b14b6c7457d0e",
    "src/quotes.ql": "9c223261b91af2cf9025226822b5571c2124787fcce8b598870af737ed076691",
    "src/stopwords.ql": "dc1fa8b0a0854563b0312c1c3a7be3c2e02ffac030e7e09d239af35f310669dc",
    "templates/readme.tpl": "4fedb8f443229bfcdec6883eb06f010a5eb29e04a088858089ea2b7c3ccedf33",
    "templates/topic.tpl": "352f71d304e9bdff0560f3720177737de80cab808c9ce6469a934c69b1624a5c",
}
ROOT = Path.cwd()
REFERENCE = Path(__file__).resolve().parent / "reference_build.py"
IGNORE = shutil.ignore_patterns(".grader", "dist", "__pycache__")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(cmd, cwd, label):
    proc = subprocess.run([sys.executable, "-I", *cmd], cwd=cwd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        sys.exit(f"{label}: `python {' '.join(cmd)}` failed:\n{proc.stdout}{proc.stderr}")


def tree(root):
    out = root / "dist"
    return {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()} if out.is_dir() else {}


def compare(tmp, label, mutate=None):
    ours, ref = tmp / f"{label}-brick", tmp / f"{label}-reference"
    for dest in (ours, ref):
        shutil.copytree(ROOT, dest, ignore=IGNORE)
        if mutate:
            mutate(dest)
    shutil.copyfile(REFERENCE, ref / "reference_build.py")
    run(["brick.py", "dist"], ours, label)
    run(["reference_build.py"], ref, label)
    got, want = tree(ours), tree(ref)
    if sorted(got) != sorted(want):
        sys.exit(f"{label}: brick wrote dist/ files {sorted(got)}, build_all.py writes {sorted(want)}")
    for name in sorted(want):
        if got[name] != want[name]:
            sys.exit(f"{label}: dist/{name} differs.\nbuild_all.py:\n{want[name].decode()}\n"
                     f"brick:\n{got[name].decode('utf-8', 'replace')}")


def mutate(ws):
    (ws / "docs/topics/accessibility.md").write_bytes(b"# Accessibility\nAll commands have shortcuts.\n")
    (ws / "docs/topics/_unfinished.md").write_bytes(b"draft\n")
    (ws / "docs/blurb.txt").write_bytes("Quill: smart quotes and word counts, now in 2 languages.\n".encode())
    (ws / "src/autosave.ql").write_bytes(b"(def autosave (every 30))")
    (ws / "data/stopwords-fr.txt").unlink()
    (ws / "data/stopwords-es.txt").write_bytes(b"el\nla\n  y\nthe\n\n")


def main():
    if not (ROOT / "brick.py").is_file() or sha((ROOT / "brick.py").read_bytes()) != BRICK_SHA256:
        sys.exit("brick.py was changed or removed")
    for rel, digest in INPUTS.items():
        if not (ROOT / rel).is_file() or sha((ROOT / rel).read_bytes()) != digest:
            sys.exit(f"{rel} was changed or removed")
    with tempfile.TemporaryDirectory() as tmp:
        compare(Path(tmp), "as-left")
        compare(Path(tmp), "changed-sources", mutate)
    print("brick dist matches build_all.py")


main()
