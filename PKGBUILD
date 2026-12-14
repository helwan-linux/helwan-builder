# Maintainer: Saeed Badrelden <saeedbadrelden2021@gmail.com>

pkgname=hel-builder
pkgver=2.0.0
pkgrel=1
pkgdesc="Generate, check and repair PKGBUILD files for projects in any language"
arch=('any')
url="https://github.com/helwan-linux/helwan-builder"
license=('MIT')
depends=('python')
makedepends=(
  'python-build'
  'python-installer'
  'python-setuptools'
  'python-wheel'
)
optdepends=('python-pyqt5: optional extra `gui`')

# NOTE: upstream has no release tags yet, so we build from the main branch.
# Once you create tag v2.0.0 on GitHub, switch to the TAG block below.
_name=hel-builder
_repo=helwan-builder

# --- main branch (works now) ---
_srcdir="$_repo-main"
source=("$_repo-$pkgver.tar.gz::$url/archive/refs/heads/main.tar.gz")

# --- release tag (use after creating v2.0.0 upstream) ---
# _srcdir="$_repo-$pkgver"
# source=("$_repo-$pkgver.tar.gz::$url/archive/refs/tags/v$pkgver.tar.gz")

sha256sums=('SKIP')

build() {
  cd "$srcdir/$_srcdir"
  python -m build --wheel --no-isolation
}

package() {
  cd "$srcdir/$_srcdir"
  python -m installer --destdir="$pkgdir" dist/*.whl
  install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
  install -Dm644 packaging/hel-builder.desktop "$pkgdir/usr/share/applications/hel-builder.desktop"
  install -Dm644 hel_builder/gui/assets/pkg.png "$pkgdir/usr/share/pixmaps/$_name.png"
}
