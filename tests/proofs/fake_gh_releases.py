"""A stand-in for the gh CLI's release commands (view, create, upload, download) that keeps releases in the folder
named by FAKE_GH_RELEASES. The publish-on-tag proof runs scripts/publish_release.py against it."""
import json
import os
import shutil
import sys

STORE = os.environ["FAKE_GH_RELEASES"]


def option(args, name):
    return args[args.index(name) + 1] if name in args else None


def files_of(args):
    out = []
    for arg in args:
        if arg.startswith("--"):
            break
        out.append(arg)
    return out


def main(args):
    if args[:1] != ["release"]:
        print("fake gh: only release commands", file=sys.stderr)
        return 2
    verb, tag, rest = args[1], args[2], args[3:]
    folder = os.path.join(STORE, tag)
    with open(os.path.join(STORE, "calls.log"), "a", encoding="utf-8") as log:
        shown = [os.path.basename(a) if os.path.exists(a) else a.split("\n")[0] + (" ..." if "\n" in a else "") for a in args]
        log.write("gh " + " ".join(shown) + "\n")
    if verb == "view":
        if not os.path.isdir(folder):
            print("release not found", file=sys.stderr)
            return 1
        print(json.dumps({"assets": [{"name": n} for n in sorted(os.listdir(folder))]}))
        return 0
    if verb == "create":
        if os.path.isdir(folder):
            print("a release with the same tag name already exists", file=sys.stderr)
            return 1
        os.makedirs(folder)
    if verb in ("create", "upload"):
        for path in files_of(rest):
            target = os.path.join(folder, os.path.basename(path))
            if os.path.exists(target) and "--clobber" not in rest:
                print("asset %s already exists" % os.path.basename(path), file=sys.stderr)
                return 1
            shutil.copy(path, target)
        return 0
    if verb == "download":
        name = option(rest, "--pattern")
        shutil.copy(os.path.join(folder, name), os.path.join(option(rest, "--dir"), name))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
