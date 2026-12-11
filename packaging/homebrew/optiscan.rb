# Draft formula for the tap sasha-nordiclab/homebrew-optiscan (goes to Formula/optiscan.rb).
# NOT USABLE FOR A RELEASE YET: the url, sha256 and resource blocks are placeholders.
# Not tested: nothing was installed. See README.md next to this file.
class Optiscan < Formula
  include Language::Python::Virtualenv

  desc "NordicLab OptiScan 135, open driver for the Plustek OpticFilm 135 film scanner"
  homepage "https://github.com/sasha-nordiclab/optiscan135"
  # Fill in after the release is tagged: url of the GitHub tag tarball and its sha256
  # (curl -L <url> | shasum -a 256).
  url "https://github.com/sasha-nordiclab/optiscan135/archive/refs/tags/v0.0.1.tar.gz"
  sha256 "REPLACE_WITH_SHA256_OF_RELEASE_TARBALL"
  license "MIT"
  head "https://github.com/sasha-nordiclab/optiscan135.git", branch: "main"

  depends_on "libusb"
  depends_on :macos
  depends_on "python@3.13"

  # Generate the real blocks with `brew update-python-resources optiscan` once the release
  # exists; the values below are placeholders. Dependencies of optiscan (pyproject.toml):
  # pyusb only (libusb-package is an optional extra, not used here).
  resource "pyusb" do
    url "https://files.pythonhosted.org/packages/source/p/pyusb/pyusb-1.3.1.tar.gz"
    sha256 "REPLACE_WITH_SHA256"
  end

  def install
    virtualenv_install_with_resources
  end

  def caveats
    <<~EOS
      optiscan talks to the scanner through Homebrew's libusb (a dependency of this formula);
      it looks in #{HOMEBREW_PREFIX}/lib itself, since ctypes does not search it on Apple Silicon.
      If libusb is still not found:
        export DYLD_FALLBACK_LIBRARY_PATH=#{Formula["libusb"].opt_lib}
      Quit Plustek QuickScan Plus before running any scanner command. Start with
        optiscan status
    EOS
  end

  test do
    # No scanner needed: only checks that the console script and its imports work.
    assert_match "optiscan #{version}", shell_output("#{bin}/optiscan --version")
  end
end
