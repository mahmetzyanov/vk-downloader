#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
version=${1:-1.2.0}
dpkg --validate-version "$version"
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
app="$root/usr/lib/vk-downloader"
doc="$root/usr/share/doc/vk-downloader"
mkdir -p "$root/DEBIAN" "$root/usr/bin" "$app" "$doc" dist
cat > "$root/DEBIAN/control" <<EOF
Package: vk-downloader
Version: $version
Architecture: all
Maintainer: VK Downloader contributors <mahmetzyanov@users.noreply.github.com>
Depends: python3 (>= 3.11), python3-tk, ffmpeg, xdg-utils, ca-certificates
Section: video
Priority: optional
Homepage: https://github.com/mahmetzyanov/vk-downloader
Description: Download public VK and RUTUBE videos with Tk or the command line
EOF
uv pip install --link-mode=copy --target "$app" --python /usr/bin/python3 --no-deps --only-binary :all: 'yt-dlp==2026.12.12'
rm -rf "$app/bin" "$app/share" "$app/.lock"
install -m644 vk_video.py "$app/"
install -m644 LICENSE "$doc/copyright"
install -m644 "$app"/yt_dlp-*.dist-info/licenses/LICENSE "$doc/yt-dlp-LICENSE"
install -Dm644 packaging/vk-downloader.desktop "$root/usr/share/applications/vk-downloader.desktop"
install -Dm644 packaging/vk-downloader.svg "$root/usr/share/icons/hicolor/scalable/apps/vk-downloader.svg"
cat > "$root/usr/bin/vk-downloader" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 -EsB /usr/lib/vk-downloader/vk_video.py "$@"
EOF
chmod 755 "$root/usr/bin/vk-downloader"
chmod 755 "$root"
dpkg-deb --root-owner-group --build "$root" "dist/vk-downloader_${version}_all.deb"
