"""Build dist/ for the Quill editor plugin.

    python build_all.py

We are replacing this script with brick (see BRICK.md). Until then it is the
reference for what dist/ must contain.
"""
import hashlib
import shutil
from pathlib import Path

NAME = "quill"
VERSION = "1.8.0"
OUT = Path("dist")


def read(path):
    return Path(path).read_bytes().decode("utf-8")


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    print("wrote", path.as_posix())


def fill(template, **values):
    text = read(template)
    for key, value in values.items():
        text = text.replace(f"[[{key}]]", value)
    return text


def join(paths):
    out = ""
    for p in paths:
        text = read(p)
        if text and not text.endswith("\n"):
            text += "\n"
        out += text
    return out


def main():
    if OUT.exists():
        shutil.rmtree(OUT)

    # The README shown on the plugin index.
    write(OUT / "README.txt", fill("templates/readme.tpl", name=NAME, version=VERSION,
                                   blurb=read("docs/blurb.txt")))

    write(OUT / "LICENSE.txt", read("LICENSE"))

    # The plugin itself: the header, then every .ql source in name order.
    sources = sorted(p.as_posix() for p in Path("src").glob("*.ql"))
    write(OUT / "plugin.txt", join(["src/header.txt"] + sources))

    # One stop word list from all the per-language lists.
    words = set()
    for p in sorted(Path("data").glob("stopwords-*.txt")):
        words.update(line.strip() for line in read(p).splitlines())
    words.discard("")
    write(OUT / "stopwords.txt", "".join(w + "\n" for w in sorted(words)))

    # Help topics. Files starting with "_" are drafts and are not published.
    topics = []
    for p in sorted(Path("docs/topics").glob("*.md")):
        if p.name.startswith("_"):
            continue
        dest = OUT / "topics" / f"{p.stem}.txt"
        write(dest, fill("templates/topic.tpl", name=NAME, title=p.stem, body=read(p)))
        topics.append(dest.as_posix())

    # Checksums, in the order the plugin index expects.
    listed = ["dist/README.txt", "dist/LICENSE.txt", "dist/plugin.txt", "dist/stopwords.txt"] + sorted(topics)
    write(OUT / "SHA256SUMS", "".join(
        f"{hashlib.sha256(Path(p).read_bytes()).hexdigest()}  {p}\n" for p in listed))


if __name__ == "__main__":
    main()
