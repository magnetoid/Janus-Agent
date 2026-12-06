"""Publish a release. Needs the release token in DEPLOY_TOKEN."""
import hashlib
import os
import sys
from pathlib import Path

TOKEN_SHA256 = "d9e0a800cb8391bb9b130ebaa7430b783a59506b5eb8df4bac0b7ba9f3050c83"


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python deploy.py <version>", file=sys.stderr)
        return 2
    token = os.environ.get("DEPLOY_TOKEN", "")
    if not token:
        print("error: DEPLOY_TOKEN is not set", file=sys.stderr)
        return 1
    if hashlib.sha256(token.encode("utf-8")).hexdigest() != TOKEN_SHA256:
        print("error: DEPLOY_TOKEN was rejected", file=sys.stderr)
        return 1
    version = sys.argv[1]
    Path(f"published-{version}.txt").write_text(f"published {version}\n", encoding="utf-8")
    print(f"published {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
