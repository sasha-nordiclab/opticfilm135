# Publishing optiscan through a Homebrew tap

Rules from docs.brew.sh (How-to-Create-and-Maintain-a-Tap, Python-for-Formula-Authors,
Formula-Cookbook): a GitHub tap repository must be named `homebrew-<name>`, so
`sasha-nordiclab/homebrew-optiscan` is tapped as `sasha-nordiclab/optiscan`.
Formulae live in a `Formula/` directory. Python apps use `Language::Python::Virtualenv`,
`depends_on "python@3.y"` and one `resource` (URL and sha256) per Python dependency,
all of them, installed without dependency resolution. Git `head` must name a `branch:`.
Non-official taps need trust: `brew install user/repo/formula` trusts that formula,
otherwise `brew trust --formula` / `--tap`.

## One-time steps (by hand)

1. Apply the packaging changes first (done in `pyproject.toml`; see the blockers below), commit them in this repo.
2. Tag the release: `git tag v0.0.1 && git push origin v0.0.1`. Optionally create a GitHub release.
3. `curl -L https://github.com/sasha-nordiclab/optiscan135/archive/refs/tags/v0.0.1.tar.gz | shasum -a 256`
4. Create the tap repo (public) on GitHub as `sasha-nordiclab/homebrew-optiscan`.
   Easiest: `brew tap-new sasha-nordiclab/optiscan` (creates a local repo with
   Formula/ and the bottle workflows), then `git remote add origin ...` and push.
5. Copy `optiscan.rb` to `Formula/optiscan.rb`, put the sha256 from step 3 into it, then run
   `brew update-python-resources sasha-nordiclab/optiscan/optiscan` to fill the
   `resource` blocks (check URLs and checksums).
6. Before publishing:
   `brew install --build-from-source sasha-nordiclab/optiscan/optiscan`
   `brew test optiscan`
   `brew audit --strict --online optiscan` (add `--new` for the first time)
7. Commit and push the tap.

Try before a release: `brew install --HEAD sasha-nordiclab/optiscan/optiscan`
(resources still need real sha256 values).

## Users

    brew install sasha-nordiclab/optiscan/optiscan
    # or: brew tap sasha-nordiclab/optiscan && brew install optiscan
    optiscan status

## New release

Bump `version` in `pyproject.toml`, commit, tag `vX.Y.Z`, push; then in the tap
`brew bump-formula-pr --url=<new tarball url> --sha256=<sum> optiscan` (or edit url and
sha256 by hand, re-run `brew update-python-resources`), test, push. Users get it with
`brew update && brew upgrade`.

## Bottles

Not worth it now: the package is pure Python, install is fast. Bottles would only
prebuild the venv (and libusb-package, if it compiles). The `brew tap-new` workflows can
build them later if installs turn out slow.

## Blockers

Solved:

- `pyproject.toml` has a build system, package list, console script and a single version
  (`optiscan.__version__`, read dynamically).
- `optiscan/usbio.py` no longer needs `libusb-package`: it uses it if installed (extra
  `bundled-libusb`), else pyusb's lookup, else `/opt/homebrew/lib` and `/usr/local/lib`.
  The formula has no `libusb-package` resource and relies on `depends_on "libusb"`.
- `optiscan --version` exists; the formula test uses it.

Remaining:

- `app/` (editor) and `tools/` are not packages: they insert the repo root into `sys.path`
  and use `__file__`-relative paths (`app/static`), so they do not work from an installed
  wheel. The formula installs only the `optiscan` driver and its commands. Packaging them
  would mean installing into `pkgshare`/`libexec` or restructuring; not done.
- `numpy` (optiscan/picture, app, tools), Pillow and scipy are in extras (`picture`, `editor`),
  not in the formula; `optiscan` core commands do not need them. Adding them means
  `depends_on "numpy"` and resources, untested.
- Nothing here was installed or built: the formula only passed `ruby -c`; resource
  checksums are placeholders.
