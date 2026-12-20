#!/bin/sh
# Build only the libraries needed for a direct audio call. Nothing is installed globally.
set -eu
cd "$(dirname "$0")"
out="$(pwd)/../.local"
if [ "${1:-}" = "--output" ]; then
    out="${2:?Specify an absolute build directory}"
    shift 2
fi
mkdir -p "$out"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cp desk.cpp "$tmp/"
cp Makefile "$tmp/desk.mk"
cd "$tmp"
echo 'Собираю модуль SIP из PJSIP 2.18. Понадобятся curl, make и компилятор C++.' >&2
curl -fsSL --retry 2 --connect-timeout 15 --max-time 240 \
    https://codeload.github.com/pjsip/pjproject/tar.gz/refs/tags/2.18 -o pj.tar.gz
echo '3b5e875d6023e608b3230901cc50b08582d8483a647d0c11578ac29f39101634  pj.tar.gz' | shasum -a 256 -c -
tar -xzf pj.tar.gz
cd pjproject-2.18
(
    set -e
    ./configure --disable-video --disable-sound --disable-ssl --disable-sdl --disable-libyuv \
        --disable-ffmpeg --disable-vpx --disable-openh264 --disable-speex-aec --disable-gsm-codec \
        --disable-ilbc-codec --disable-g7221-codec --disable-speex-codec --disable-l16-codec \
        --disable-opencore-amr --disable-silk --disable-opus --disable-libwebrtc --disable-libsrtp
    make dep
    make -j8 lib
    make -f ../desk.mk cma-desk
    if [ "${1:-}" = "--test-phone" ]; then
        make -C pjsip-apps/build pjsua -j8
        cp pjsip-apps/bin/pjsua-* "$out/pjsua-test"
    fi
) > "$out/build.log" 2>&1
# Replace the inode instead of rewriting an executable in use by a live
# call. macOS can otherwise kill the next launch even with a valid signature.
cp cma-desk "$out/.cma-desk.$$"
mv -f "$out/.cma-desk.$$" "$out/cma-desk"
echo 'Модуль SIP готов.' >&2
