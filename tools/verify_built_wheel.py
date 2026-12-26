"""verify_built_wheel.py VERSION WHEEL: look at the package that would be uploaded, not at the tree it was built from.

It refuses (exit 1, one line saying why) unless all of this holds:

- the wheel is named for VERSION and holds exactly two modules, ozma.py and ozma_check_ledger.py, beside its
  own metadata;
- those two files are, byte for byte, ozma.py and check_ledger.py of this checkout, so that reading the file in
  the repository is reading what gets installed;
- the metadata says the name, VERSION, Python 3.9 or later, the MIT licence, and no dependency;
- installed alone into a new environment, away from this checkout, `import ozma` gives VERSION, the client's
  User-Agent carries VERSION, the command ozma-check-ledger passes its own vectors, and the command ozma
  passes a result form that is in order and refuses one whose note is too long, sending nothing.

The standard library only. Nothing goes to the network: the wheel is installed with --no-index --no-deps.
"""
import hashlib
import os
import subprocess
import sys
import tempfile
import venv
import zipfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAME_AS = {"ozma.py": "ozma.py", "ozma_check_ledger.py": "check_ledger.py"}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def problems(version, wheel):
    """Every reason to refuse, as a list of lines; an empty list is a pass."""
    found = []
    want_name = "ozma-%s-py3-none-any.whl" % version
    if os.path.basename(wheel) != want_name:
        found.append("the wheel is named %s, not %s" % (os.path.basename(wheel), want_name))
    info = "ozma-%s.dist-info/" % version
    with zipfile.ZipFile(wheel) as z:
        names = sorted(z.namelist())
        modules = sorted(n for n in names if not n.startswith(info))
        if modules != sorted(SAME_AS):
            found.append("the wheel holds %s beside its metadata, not %s" % (modules, sorted(SAME_AS)))
        for inside, source in SAME_AS.items():
            if inside not in names:
                continue
            with open(os.path.join(HERE, source), "rb") as f:
                if sha256(z.read(inside)) != sha256(f.read()):
                    found.append("%s in the wheel is not this checkout's %s" % (inside, source))
        if info + "METADATA" not in names:
            return found + ["the wheel has no %sMETADATA" % info]
        head = z.read(info + "METADATA").decode("utf-8").split("\n\n", 1)[0].splitlines()
    for line in ("Name: ozma", "Version: " + version, "Requires-Python: >=3.9", "License-Expression: MIT"):
        if line not in head:
            found.append("the metadata lacks the line %r" % line)
    needs = [line for line in head if line.startswith("Requires-Dist:")]
    if needs:
        found.append("the metadata names a dependency: %s" % needs)
    if found:
        return found

    with tempfile.TemporaryDirectory() as work:
        env_dir = os.path.join(work, "env")
        venv.EnvBuilder(with_pip=True).create(env_dir)
        binaries = os.path.join(env_dir, "Scripts" if os.name == "nt" else "bin")
        python = os.path.join(binaries, "python")
        done = subprocess.run([python, "-m", "pip", "install", "--quiet", "--no-index", "--no-deps", os.path.abspath(wheel)],
                              cwd=work, capture_output=True, text=True)
        if done.returncode != 0:
            return ["the wheel does not install: " + (done.stderr or done.stdout).strip()[-300:]]
        # -I: neither this checkout nor the current directory can stand in for the installed module.
        code = "import ozma; print(ozma.__version__); print(ozma.USER_AGENT); print(ozma.__file__)"
        done = subprocess.run([python, "-I", "-c", code], cwd=work, capture_output=True, text=True)
        if done.returncode != 0:
            return ["the installed client does not import: " + done.stderr.strip()[-300:]]
        said_version, said_agent, said_file = done.stdout.splitlines()[:3]
        if said_version != version:
            found.append("the installed client says version %s, not %s" % (said_version, version))
        if said_agent != "ozma.py/" + version:
            found.append("the installed client's User-Agent is %s" % said_agent)
        if not os.path.realpath(said_file).startswith(os.path.realpath(env_dir) + os.sep):
            found.append("the client was imported from %s, outside the new environment" % said_file)
        vectors = os.path.join(HERE, "tests", "fixtures", "ledger_vectors.json")
        done = subprocess.run([os.path.join(binaries, "ozma-check-ledger"), "--selftest", vectors],
                              cwd=work, capture_output=True, text=True)
        if done.returncode != 0 or "vectors agree" not in done.stdout:
            found.append("ozma-check-ledger does not pass its vectors: " + (done.stdout + done.stderr).strip()[-200:])
        # The command `ozma`, on an act that sends nothing: a note of 301 characters is named and refused.
        form = ["check-result", "--decision", "unsure", "--scans", "none", "--drift", "none", "--offset", "none", "--method", "computed"]
        done = subprocess.run([os.path.join(binaries, "ozma")] + form, cwd=work, capture_output=True, text=True)
        if done.returncode != 0 or '"refusals": []' not in done.stdout:
            found.append("the command ozma does not pass a form that is in order: " + (done.stdout + done.stderr).strip()[-200:])
        done = subprocess.run([os.path.join(binaries, "ozma")] + form + ["--note", "n" * 301], cwd=work, capture_output=True, text=True)
        if done.returncode != 1 or "form.note" not in done.stdout:
            found.append("the command ozma does not refuse a note that is too long: " + (done.stdout + done.stderr).strip()[-200:])
    return found


def main(argv):
    if len(argv) != 3:
        print("usage: verify_built_wheel.py VERSION WHEEL")
        return 2
    found = problems(argv[1], argv[2])
    for line in found:
        print("REFUSED: " + line)
    if not found:
        print("OK: the wheel is ozma %s, two files that are this checkout's, no dependency, and it runs installed alone" % argv[1])
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
