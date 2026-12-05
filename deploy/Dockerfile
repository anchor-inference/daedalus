# Daedalus runtime image. The agent may edit this file; a change triggers an image rebuild.
#
# Five stages. The environment is assembled where a compiler, a Node and a Go are allowed to live,
# and only the results — the virtualenv, the built Mini App and the two daemons — are copied into
# the image that ships.
# The `speech` extra rides in the default image rather than being an opt-in like `browser`: the two
# wheels together are about fifteen megabytes against Playwright's several hundred, and an installation
# that never downloads a model never loads them. opus-tools comes in with it, from apt-packages.txt,
# because a Telegram voice note is Ogg Opus and a model reads samples: opusdec is one and a quarter
# megabytes and decodes exactly that. ffmpeg would decode everything else too and is deliberately not
# here — it drags four hundred and fifty megabytes of video codecs in behind it, to convert a voice clip.
# The `office` extra and LibreOffice do ride in it, although together they are about half a gigabyte
# (LibreOffice's writer, calc and impress without a GUI: 457 MB measured on a bare ubuntu:24.04, less
# here where Python and the fonts are already in): a report, a coursework, a spreadsheet with
# formulas or a deck is an everyday request, and without LibreOffice the agent can build the file
# but neither turn it into a PDF, nor recompute its formulas, nor render its pages to look at them
# before handing it over. poppler-utils (pdftotext, pdftoppm) adds 29 MB; the Liberation fonts are
# Times New Roman and Arial by metrics with Cyrillic, Carlito and Caladea the same for Calibri and
# Cambria, so a document set in those fonts breaks its pages where Word breaks them.
#
# Two targets come out of it: `runtime` (the default, and what `:latest` is) and `browser`, which
# adds Playwright, the headless Chromium shell the browser skills drive, and the full Chromium the
# `browser` compose service runs under browserd. They share every layer up to the last one, so
# having both costs the difference, not twice the image.

FROM ubuntu:24.04 AS base

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/srv/venv \
    UV_PYTHON=/usr/bin/python3.12 \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/srv/venv/bin:/usr/local/bin:${PATH}"
# UV_PYTHON + UV_PYTHON_DOWNLOADS: the interpreter is the one apt already installed. Left to itself
# uv downloads a second CPython of its own next to it, which nothing ever runs.

COPY deploy/apt-packages.txt /tmp/apt-packages.txt
RUN apt-get update \
    && xargs -a /tmp/apt-packages.txt apt-get install -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man /usr/share/info /usr/share/lintian /usr/share/perl/*/pod

# uv builds and syncs the environment; it stays in the image because the supervisor's preflight runs
# `uv sync` when the agent changes a dependency. uvx goes: nothing in the image runs a tool from an
# ephemeral environment any more.
# No Node, no GitHub CLI, no compiler — the first two build the Mini App and the third builds a
# wheel, and both of those happen in a builder stage.
RUN curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin INSTALLER_NO_MODIFY_PATH=1 sh \
    && rm -f /usr/local/bin/uvx \
    && git config --system --add safe.directory '*'


# -- the virtualenv ---------------------------------------------------------------------------
# Built from the lock file alone, so the stage needs no checkout. The bot itself is left out here and
# reaches the interpreter as a source path in the final stage: it is bind-mounted at run time and the
# agent edits it, so an installed copy would be a stale second copy. The agent core is not the bot's to
# edit: it is a pinned dependency, installed from the lock like every other one.
FROM base AS venv

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY pyproject.toml uv.lock ./
# The lock names the core's wheel by a path under vendor/ until it names a release URL.
COPY vendor ./vendor
# The last step stamps the environment with what it was built for. The runtime mounts a volume over
# /srv/venv and Docker seeds it from here, so the first start finds the stamp already matching the checkout
# and runs no uv at all; a checkout that later declares different dependencies no longer matches it, and
# the supervisor syncs before it starts the bot. The browser list leaves the core out: the environment
# built here already holds it, and the browser stage that installs the list has no copy of its source.
RUN uv venv /srv/venv \
    && uv export --frozen --extra speech --extra office --no-emit-project --format requirements-txt -o /build/requirements.txt \
    && uv export --frozen --extra browser --no-emit-project --no-emit-package protocore-rust --format requirements-txt -o /build/requirements-browser.txt \
    && uv pip install --python /srv/venv/bin/python --no-cache --requirements /build/requirements.txt \
    && python3 -c "import hashlib, pathlib; d = hashlib.sha256(); [d.update(pathlib.Path(n).read_bytes()) for n in ('uv.lock', 'pyproject.toml')]; pathlib.Path('/srv/venv/.daedalus-dependencies').write_text(d.hexdigest())"


# -- the Mini App -----------------------------------------------------------------------------
# The bundle is not in git, and the runtime image has no Node to build one. Built here and baked in;
# the supervisor copies it into a checkout that has none.
FROM node:22-slim AS miniapp

WORKDIR /build/miniapp
COPY miniapp/package.json miniapp/package-lock.json ./
RUN npm ci --no-audit --no-fund
# The type check covers the app's tests too, and one of them reads the daemon's own fixtures from
# beside the app (../ptyd), so the terminal and the daemon are held to the same recorded screens.
# Without these three files `tsc -b` fails and no bundle is built.
COPY ptyd/internal/emulator/ghostty/testdata/snapshots.json /build/ptyd/internal/emulator/ghostty/testdata/
COPY ptyd/internal/emulator/conformance/testdata/cases.json /build/ptyd/internal/emulator/conformance/testdata/
COPY ptyd/internal/answer/testdata/xterm-replies.json /build/ptyd/internal/answer/testdata/
# The companion's stage is shared with the mascot studio and the launcher's setup page, and the app
# imports it from beside itself; without these the bundle cannot resolve ../../mascot-studio.
COPY mascot-studio/*.js /build/mascot-studio/
COPY desktop/ui/assets/setup/stage3d.js desktop/ui/assets/setup/chibi2.js /build/desktop/ui/assets/setup/
COPY desktop/ui/assets/setup/vendor /build/desktop/ui/assets/setup/vendor
COPY miniapp ./
RUN npm run build


# -- the terminal daemon ----------------------------------------------------------------------
# ptyd owns the terminals. It is Go with a C library linked into it — libghostty-vt, the screen
# emulator, which Zig builds from the sources ptyd/libghostty/pins.env names — and neither toolchain
# belongs in the image that ships, so they live in this stage and only the one binary leaves it.
# The binary lands in the same image as the agent because the `terminals` service in
# deploy/compose.yaml is that image started with ptyd as its entrypoint: one image to pull, and the
# daemon is always the build the host beside it was tested against.
#
# Debian bookworm's Go rather than the default tag's newer Debian: the library is static but the C
# runtime is not, and a binary linked against a newer glibc than Ubuntu 24.04's refuses to start.
#
# The stage runs on the machine that builds and compiles for the one the image is for. The published
# image is built for arm64 as well, and Zig building Ghostty under an emulated CPU is many times
# slower than a cross build, which costs nothing extra here: Zig targets any architecture on its own,
# and the Go side needs only Debian's cross C compiler for its few lines of cgo.
FROM --platform=$BUILDPLATFORM golang:1.26-bookworm AS ptyd
ARG TARGETARCH

RUN case "$TARGETARCH" in \
        amd64) triple=x86_64-linux-gnu ;; \
        arm64) triple=aarch64-linux-gnu ;; \
        *) echo "no terminal daemon build for $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && cross="" \
    && if [ "$TARGETARCH" != "$(dpkg --print-architecture)" ]; then cross="gcc-$triple libc6-dev-$TARGETARCH-cross"; fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends xz-utils $cross \
    && rm -rf /var/lib/apt/lists/* \
    && echo "$triple" > /opt/target-triple

WORKDIR /src/ptyd
# The library first, from the pins and the patches alone, so the minutes of Zig are paid again only
# when one of those moves, never for a change to the daemon's Go. Only the installed library is kept:
# the compiler, the Ghostty checkout and Zig's caches are a gigabyte nothing after this step reads.
COPY ptyd/libghostty ./libghostty
RUN PTYD_CACHE=/opt/libghostty LIBGHOSTTY_TARGET="$(cat /opt/target-triple)" libghostty/build.sh > /opt/libghostty.pkgconfig \
    && find /opt/libghostty -mindepth 1 -maxdepth 1 ! -name 'libghostty-*' -exec rm -rf {} +

COPY ptyd/go.mod ptyd/go.sum ./
RUN go mod download
COPY ptyd ./
# The version is a digest of the daemon's sources. The host compares the version of the daemon that
# is running with the one in its own image, and the digest differs exactly when the daemon changed —
# a rebuild of the agent for any other reason does not offer to end every terminal for nothing.
# The binary is asked its version only when this machine can run it.
RUN export PKG_CONFIG_PATH="$(cat /opt/libghostty.pkgconfig)" \
    && triple="$(cat /opt/target-triple)" \
    && cc=gcc \
    && if [ "$TARGETARCH" != "$(dpkg --print-architecture)" ]; then cc="$triple-gcc"; fi \
    && digest="$(find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)" \
    && CGO_ENABLED=1 GOOS=linux GOARCH="$TARGETARCH" CC="$cc" go build -trimpath \
        -ldflags "-s -w -X github.com/ascorblack/daedalus/ptyd/internal/version.Version=src-$digest" \
        -o /out/ptyd ./cmd/ptyd \
    && if [ "$cc" = gcc ]; then /out/ptyd version; fi


# -- the browser daemon -----------------------------------------------------------------------
# browserd owns the agent's browsers (docs/architecture/browser.md). It is plain Go with no C in it,
# so it cross-compiles for the image's architecture with nothing but the Go toolchain. It builds
# against ptyd's shared packages through a replace directive, so the daemon's own module and
# ptyd/proto both come in; ptyd's emulator and its library do not, and a change to them does not
# rebuild this stage.
FROM --platform=$BUILDPLATFORM golang:1.26-bookworm AS browserd
ARG TARGETARCH

WORKDIR /src/browserd
COPY ptyd/go.mod ptyd/go.sum /src/ptyd/
COPY browserd/go.mod browserd/go.sum ./
RUN go mod download
COPY ptyd/proto /src/ptyd/proto
COPY browserd ./
# The version is a digest of what the binary is built from: its own sources, ptyd's shared packages
# and the module files. The host compares it with the running daemon's, and the digest differs
# exactly when the daemon changed, so a rebuild of the agent for any other reason never offers to
# end every browser for nothing. browserd/release.sh computes the same digest over a checkout, so a
# release's daemon and an image's of the same sources report one version.
RUN digest="$(cd /src && find browserd ptyd/proto ptyd/go.mod ptyd/go.sum -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)" \
    && CGO_ENABLED=0 GOOS=linux GOARCH="$TARGETARCH" go build -trimpath \
        -ldflags "-s -w -X github.com/ascorblack/daedalus/browserd/internal/version.Version=src-$digest" \
        -o /out/browserd ./cmd/browserd \
    && if [ "$TARGETARCH" = "$(go env GOHOSTARCH)" ]; then /out/browserd version; fi


# -- what ships -------------------------------------------------------------------------------
FROM base AS runtime

COPY --from=venv /srv/venv /srv/venv
COPY --from=miniapp /build/miniapp/dist /opt/miniapp-dist
# The terminals service runs this as its entrypoint. The agent's container carries it too, and only
# asks it its version: that is how the host knows a newer daemon is in the image than the one running.
COPY --from=ptyd /out/ptyd /usr/local/bin/ptyd
# The same for the browser daemon: the `browser` service runs it, and the agent asks the copy in its
# own image for its version to know when the running one is older.
COPY --from=browserd /out/browserd /usr/local/bin/browserd
# The run directory the agent and the browser service share (the browser-run volume), owned by the
# browser's user. Docker seeds an empty named volume from the first container that mounts it, and
# that may be the agent's: made here, the volume starts owned by the user browserd runs as, whichever
# container comes first. Root in the agent's container reads it all the same. The same for the
# daemon of the operator's Chrome (the browser-user service) and its state.
RUN install -d -m 0700 -o 1001 -g 1001 /run/daedalus-browser /run/daedalus-browser-user /var/lib/browserd-user
# The guest door's volumes, for the same reason. It runs as a user of its own, and so does the front:
# the browser's uid is on another volume, and a socket's owner is how the agent tells who answers it.
# The token's directory is root's and the door only reads it; the front reaches the door's public
# socket, and the key proxy, under whatever uid the operator gives it, writes its guest socket.
RUN install -d -m 0700 -o 1002 -g 1002 /run/daedalus-guest /var/lib/guestd \
    && install -d -m 0755 -o 1002 -g 1002 /run/daedalus-guest-front \
    && install -d -m 0750 -o 0 -g 1002 /run/daedalus-guest-token \
    && install -d -m 0777 /run/keyproxy-guest
# The bot is mounted, not installed: pointing the interpreter at the mounted checkout is what an
# editable install would have written anyway, and it needs no sync at the first start.
RUN printf '%s\n' /srv/daedalus > /srv/venv/lib/python3.12/site-packages/_daedalus_checkouts.pth

# The supervisor lives outside the repositories the agent can change.
COPY launcher /opt/launcher
COPY deploy/dependencies /opt/dependency-recipe
RUN python3 /opt/launcher/dependencies.py /opt/dependency-recipe/local.json
# The key proxy runs from this image as a second container with its own environment; see
# deploy/compose.yaml. Its dependencies are already in the virtualenv above.
COPY deploy/keyproxy /opt/keyproxy
# The guest door runs from this image as a package of its own, baked in: it is what strangers talk to,
# so it does not run from the checkout the agent can write. It needs nothing else of Daedalus.
COPY deploy/guestd /opt/guestd/guestd

WORKDIR /srv/daedalus
# The virtualenv lives outside the mounted checkout so host and container never share one.
ENV DAEDALUS_VENV_EXTRAS=speech,office
ENV DAEDALUS_BOT_REPO=/srv/daedalus \
    DAEDALUS_STATE=/srv/state \
    DAEDALUS_WORKSPACES=/srv/workspaces \
    DAEDALUS_SUPERVISOR_SOCKET=/run/daedalus/supervisor.sock \
    DAEDALUS_BAKED_APP=/opt/miniapp-dist \
    DAEDALUS_BOT_CMD="/srv/venv/bin/python -m daedalus serve"

ENTRYPOINT ["python3", "/opt/launcher/supervisor.py"]


# -- the browser variant ----------------------------------------------------------------------
# `:browser` = the image above plus Playwright and two builds of Chromium, both Playwright's pinned
# ones, fetched by one `playwright install chromium`:
#   - the headless shell, which the browser skills drive: Playwright's `launch(headless=True)` looks
#     for exactly that build, and with only the full one installed it fails (measured, 1.62);
#   - the full Chromium, which browserd runs in the `browser` compose service, headed on a virtual
#     display (Xvfb, from apt-packages-browser.txt) unless the service is told --mode headless.
#     The shell is Chromium's //content without the browser around it; the screencast, the
#     accessibility tree and trusted input the agent's browser rests on were measured on the full
#     build, and the full build is what a site sees as Chrome.
# The browsers live outside the virtualenv so a re-sync of the environment never re-downloads them.
#
# Google Chrome itself is not in the image unless the build asks for it (GOOGLE_CHROME=1, amd64 only:
# Google publishes no other Linux build of it). Three reasons it is not the default: its terms allow
# installing and using it, not handing the binary on, and a published image hands it on; it is some
# 350 MB more next to a Chromium that is already here; and the pinned build is the one the daemon's
# tests run against. What it adds is what a site can tell from a branded Chrome — its own codecs and
# Widevine, the build a challenge expects to meet — so an operator who builds the image locally and
# meets challenges the pinned build fails can have it, and name it to the service with
# BROWSER_CHROMIUM=/opt/google/chrome/chrome in .env.
#
# The Vulkan drivers for a GPU are not in the image unless the build asks for them (BROWSER_GPU=1,
# about 96 MB): only the browser's gpu WebGL mode uses them, and only with a GPU passed into the
# service (the BROWSER_GPU_* lines in deploy/env.example). Xvfb has no DRI3, so OpenGL on the virtual
# display is always Mesa's llvmpipe whatever device is passed in; Vulkan on the render node is the
# browser's one way to the GPU there (measured with a GT 710 on nouveau: Mesa's NVK, WebGL 2, 34-38 fps
# on a three.js scene llvmpipe drew at 12). The agent's own image is this target too, and takes the same
# drivers with the same argument (deploy/compose.yaml) for the GPU its commands get.
#
# Each of Playwright's Chromium binaries is renamed to <name>.real and deploy/chromium-gpu.sh stands in
# its place, in the same layer as the download so the image does not carry the binaries twice: an agent's
# script that launches Chromium plainly gets it on the GPU when the agent's container has one. Why a
# wrapper, and when it adds nothing, is in the script.
FROM runtime AS browser
ARG GOOGLE_CHROME=0
ARG BROWSER_GPU=0
ARG TARGETARCH

ENV DAEDALUS_VENV_EXTRAS=speech,office,browser
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers
COPY --from=venv /build/requirements-browser.txt /tmp/requirements-browser.txt
COPY deploy/apt-packages-browser.txt /tmp/apt-packages-browser.txt
COPY deploy/chromium-gpu.sh /usr/local/lib/daedalus/chromium-gpu.sh
RUN apt-get update \
    && grep -v '^#' /tmp/apt-packages-browser.txt | xargs apt-get install -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man \
    && uv pip install --python /srv/venv/bin/python --no-cache --requirements /tmp/requirements-browser.txt \
    && playwright install chromium \
    && rm -rf /root/.cache \
    && shell="$(find /opt/pw-browsers -type f \( -name chrome-headless-shell -o -name headless_shell \) | head -1)" \
    && test -n "$shell" \
    && ln -s "$shell" /usr/local/bin/chromium \
    && test -n "$(find /opt/pw-browsers -path '*/chromium-*/chrome-linux*/chrome' -type f | head -1)" \
    && for bin in $(find /opt/pw-browsers -type f \( -name chrome-headless-shell -o -name headless_shell -o -path '*/chromium-*/chrome-linux*/chrome' \)); do \
        mv "$bin" "$bin.real" && install -m 0755 /usr/local/lib/daedalus/chromium-gpu.sh "$bin"; \
    done
RUN if [ "$GOOGLE_CHROME" = 1 ]; then \
        test "$TARGETARCH" = amd64 || { echo "Google Chrome has no Linux build for $TARGETARCH" >&2; exit 1; }; \
        curl -fsSLo /tmp/google-chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
        && apt-get update \
        && apt-get install -y --no-install-recommends /tmp/google-chrome.deb \
        && rm -rf /tmp/google-chrome.deb /var/lib/apt/lists/* /etc/apt/sources.list.d/google-chrome.list /etc/cron.daily/google-chrome \
        && /opt/google/chrome/chrome --version; \
    fi
RUN if [ "$BROWSER_GPU" = 1 ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends mesa-vulkan-drivers \
        && rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man; \
    fi
ENV CHROME_PATH=/usr/local/bin/chromium
# The user the `browser` service runs browserd and Chromium as. Chromium's own sandbox gives every
# renderer a user namespace of its own, which it can make as an ordinary user once the container's
# seccomp profile allows it (deploy/compose.yaml) — no added capability, and never --no-sandbox as
# root. Its home and state directory are made here so a fresh volume is seeded with the right owner.
RUN useradd --uid 1001 --user-group --home-dir /var/lib/browserd --no-create-home --shell /usr/sbin/nologin browser \
    && install -d -m 0700 -o browser -g browser /var/lib/browserd
