#!/usr/bin/env python3
"""Build kit.pyz from src/kit: one Python zip app, byte-for-byte reproducible (fixed file times and order).

    python3 scripts/build_pyz.py --version release-1 --out dist/kit.pyz
"""
import argparse
import hashlib
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, "src", "kit")
FIXED_TIME = (2020, 1, 1, 0, 0, 0)


def build(version: str, out: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    files = sorted(f for f in os.listdir(SOURCE) if f.endswith(".py") and f != "_version.py")
    tmp = "%s.%d.tmp" % (out, os.getpid())
    try:
        with open(tmp, "wb") as raw:
            raw.write(b"#!/usr/bin/env python3\n")
            with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
                def add(name: str, data: bytes) -> None:
                    info = zipfile.ZipInfo(name, FIXED_TIME)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o644 << 16
                    archive.writestr(info, data)
                add("__main__.py", b"import sys\nfrom kit.cli import main\nsys.exit(main(sys.argv[1:]))\n")
                for name in files:
                    with open(os.path.join(SOURCE, name), "rb") as handle:
                        add("kit/" + name, handle.read())
                add("kit/_version.py", ("VERSION = %r\n" % version).encode())
        os.chmod(tmp, 0o755)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    with open(out, "rb") as handle:
        return "sha256:" + hashlib.sha256(handle.read()).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", default="dev")
    parser.add_argument("--out", default=os.path.join(ROOT, "dist", "kit.pyz"))
    args = parser.parse_args()
    print(build(args.version, args.out))
