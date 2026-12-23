# Windows builds of Blitnoï from Linux (docs/bundle.md): the extension and
# the launcher, cross-compiled with MinGW-w64, and Wine to run a Windows
# bundle's smoke test. Built and used by scripts/build-windows.sh.
FROM rust:1-trixie
RUN dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install --no-install-recommends -y \
        mingw-w64 python3 python3-pip python3-venv wine wine64 xvfb xauth curl procps osslsigncode openssl \
    && rm -rf /var/lib/apt/lists/*
RUN rustup target add x86_64-pc-windows-gnu && rustup component add clippy
# The image's toolchain, not the one rust-toolchain.toml pins for the
# lints: the container runs as the user, who cannot install another.
ENV RUSTUP_TOOLCHAIN=$RUST_VERSION
RUN pip3 install --break-system-packages "maturin>=1.9,<2.0"
ENV WINEDEBUG=-all WINEPREFIX=/wine
RUN wineboot --init 2>/dev/null; wineserver -w; true
WORKDIR /src
