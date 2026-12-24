# Releasing

A release is a tag `vX.Y.Z` on `master`. The tag is the decision: pushing it builds the package
and offers it to PyPI as `ozma`. A pushed tag is never moved, and PyPI never takes the same
version twice, so everything below the tag is checked before the tag.

## What a version is

The version is one line, `__version__` in `ozma.py`. The package reads it from there
(`pyproject.toml` has no number of its own), and the client's User-Agent carries it.

A change that is not a release leaves that line alone and writes its changelog entry under
`## Unreleased`. Only the release commit moves the number and gives the heading its version and
date. A number claimed earlier is a number that can be spent on a release that never happens.

## The steps

1. `master` is green, and holds what the release should hold.
2. The release commit, and nothing else in it:
   - `__version__` in `ozma.py`;
   - `## Unreleased` in `CHANGELOG.md` becomes `## X.Y.Z (YYYY-MM-DD)`;
   - the tag named in `README.md` under "Getting it".
3. Build it and look at the build, on your own machine, before any tag:

   ```
   python3 -m unittest discover -s tests
   python3 -m build
   python3 tools/verify_built_wheel.py X.Y.Z dist/ozma-X.Y.Z-py3-none-any.whl
   ```

4. Push the release commit to `master` and wait for its checks, the `package` job among them.
5. Tag that commit and push the tag:

   ```
   git tag -a vX.Y.Z -m "ozma X.Y.Z" <the release commit>
   git push origin vX.Y.Z
   ```

6. The `publish` workflow runs. Its first job checks the tag against the client's version, against
   `master` and against the changelog, runs the tests, builds, and runs
   `tools/verify_built_wheel.py` on what it built. Its second job waits in the `pypi` environment
   until a maintainer named there lets it through, and then uploads.
7. Afterwards, from a new environment and not from this checkout:

   ```
   python3 -m pip install ozma==X.Y.Z
   python3 -I -c "import ozma; print(ozma.__version__)"
   ```

   and the file PyPI serves is the file at the tag: compare the SHA-256 of the installed `ozma.py`
   with the one of `ozma.py` at `vX.Y.Z`.
8. The Ozma site names the tag it is tested against. It is moved to the new tag in the site's own
   repository, with the site's own tests, as a step of its own.

## Who can publish

Nobody holds a PyPI password or token for this. PyPI trusts one thing: the workflow
`publish.yml` of this repository, running in the environment `pypi`. That environment asks for
the approval of a maintainer named in its settings before the upload job starts, so pushing a tag
is not enough to publish.

## If a publish stops halfway

Run the `publish` workflow by hand against the same tag (the ref picker offers tags). It builds
the same tree again. If PyPI already holds the version, the upload is refused and nothing
changes: a version that is wrong is not repaired, it is followed by the next one, and may be
yanked on PyPI.

## The single file stays the first way

The package is a convenience. Its wheel holds two files, `ozma.py` and the ledger checker (as
`ozma_check_ledger.py`, with the command `ozma-check-ledger`), and they are byte for byte the
files of the tag. An agent can still take the one file at a tag, read it, and run it with
nothing installed.
