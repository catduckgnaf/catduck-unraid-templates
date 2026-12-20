# inferzero's server container. Build with the exact upstream release tag:
# docker build --build-arg INFERZERO_RELEASE=2026.11.21.18 -t ghcr.io/catduckgnaf/inferzero:2026.11.21.18 .
FROM ubuntu:24.04
ARG INFERZERO_RELEASE
ARG INFERZERO_ASSET_SHA256
ARG INFERZERO_KIT_ASSET_SHA256=""
ARG INTEL_COMPUTE_RUNTIME_VERSION=26.44.40734.8
ARG INTEL_IGC_VERSION=2.43.9
ARG DEBIAN_FRONTEND=noninteractive
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    fp="$(curl -fsSL https://api.launchpad.net/1.0/~kobuk-team/+archive/ubuntu/intel-graphics | sed -n 's/.*"signing_key_fingerprint": *"\([0-9A-F]*\)".*/\1/p')"; \
    test -n "$fp"; \
    install -d /etc/apt/keyrings; \
    curl -fsSL "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x${fp}" -o /etc/apt/keyrings/kobuk-team.asc; \
    . /etc/os-release; \
    printf 'Types: deb\nURIs: https://ppa.launchpadcontent.net/kobuk-team/intel-graphics/ubuntu\nSuites: %s\nComponents: main\nSigned-By: /etc/apt/keyrings/kobuk-team.asc\n' "$VERSION_CODENAME" > /etc/apt/sources.list.d/kobuk-team.sources; \
    apt-get update; \
    apt-get install -y --no-install-recommends intel-opencl-icd libze-intel-gpu1 libze1 ocl-icd-libopencl1 libgomp1 ffmpeg poppler-utils; \
    rm -rf /var/lib/apt/lists/*
RUN set -eux; \
    install -d /tmp/intel-runtime; \
    cd /tmp/intel-runtime; \
    curl -fsSL "https://github.com/intel/compute-runtime/releases/download/${INTEL_COMPUTE_RUNTIME_VERSION}/libze-intel-gpu1_${INTEL_COMPUTE_RUNTIME_VERSION}-0_amd64.deb" -o libze-intel-gpu1.deb; \
    curl -fsSL "https://github.com/intel/compute-runtime/releases/download/${INTEL_COMPUTE_RUNTIME_VERSION}/intel-opencl-icd_${INTEL_COMPUTE_RUNTIME_VERSION}-0_amd64.deb" -o intel-opencl-icd.deb; \
    curl -fsSL "https://github.com/intel/compute-runtime/releases/download/${INTEL_COMPUTE_RUNTIME_VERSION}/libigdgmm12_22.10.2_amd64.deb" -o libigdgmm12.deb; \
    curl -fsSL "https://github.com/intel/intel-graphics-compiler/releases/download/v${INTEL_IGC_VERSION}/intel-igc-core-2_${INTEL_IGC_VERSION}+23453_amd64.deb" -o intel-igc-core-2.deb; \
    curl -fsSL "https://github.com/intel/intel-graphics-compiler/releases/download/v${INTEL_IGC_VERSION}/intel-igc-opencl-2_${INTEL_IGC_VERSION}+23453_amd64.deb" -o intel-igc-opencl-2.deb; \
    printf '%s  %s\n' \
        '9e0a335ffeee6d38974b275d074ef2a95c48ddddbd507af810418857278e8142' libze-intel-gpu1.deb \
        '9d54a23957cb695a9602d389e70d124b3734331a732e7e20074bb6894e221d22' intel-opencl-icd.deb \
        '053fceadb84a1d2f9a30a0d1bc9b16424b3f1a90cc49900fcd80aadcf25c8a4d' libigdgmm12.deb \
        '552916f771d8ec69a04e88f7c5a760f29c9cb2302dbf721ebde2144eae94817f' intel-igc-core-2.deb \
        'aec09bf2e1f30f6bfb79597a42b3f7d9935c5835c5cfbf863f28ceff48fc88d6' intel-igc-opencl-2.deb \
        > SHA256SUMS; \
    sha256sum --check SHA256SUMS; \
    apt-get update; \
    apt-get install -y --allow-downgrades --no-install-recommends \
        ./libze-intel-gpu1.deb ./intel-opencl-icd.deb ./libigdgmm12.deb \
        ./intel-igc-core-2.deb ./intel-igc-opencl-2.deb; \
    dpkg -l libze-intel-gpu1 | awk -v version="${INTEL_COMPUTE_RUNTIME_VERSION}-0" '$1 == "ii" && $2 == "libze-intel-gpu1" && $3 == version { found=1 } END { exit !found }'; \
    rm -rf /tmp/intel-runtime /var/lib/apt/lists/*
RUN set -eux; \
    test -n "$INFERZERO_RELEASE"; \
    test -n "$INFERZERO_ASSET_SHA256"; \
    api="https://api.github.com/repos/rizagp/inferzero/releases/tags/${INFERZERO_RELEASE}"; \
    curl -fsSL "$api" -o /tmp/release.json; \
    asset="$(sed -n 's/.*"browser_download_url": *"\([^"]*linux-x64\.tar\.gz\)".*/\1/p' /tmp/release.json | grep -v -- '-kit-' | head -n 1)"; \
    test -n "$asset"; \
    curl -fsSL "$asset" -o /tmp/inferzero.tar.gz; \
    echo "${INFERZERO_ASSET_SHA256}  /tmp/inferzero.tar.gz" | sha256sum -c -; \
    install -d /opt/inferzero; \
    tar -xzf /tmp/inferzero.tar.gz -C /opt/inferzero --strip-components=1; \
    rm /tmp/inferzero.tar.gz; \
    if [ -n "$INFERZERO_KIT_ASSET_SHA256" ]; then \
        kit_asset="$(sed -n 's/.*"browser_download_url": *"\([^"]*-kit-linux-x64\.tar\.gz\)".*/\1/p' /tmp/release.json | head -n 1)"; \
        test -n "$kit_asset"; \
        curl -fsSL "$kit_asset" -o /tmp/inferzero-kit.tar.gz; \
        echo "${INFERZERO_KIT_ASSET_SHA256}  /tmp/inferzero-kit.tar.gz" | sha256sum -c -; \
        tar -xzf /tmp/inferzero-kit.tar.gz -C /opt/inferzero --strip-components=1; \
        rm /tmp/inferzero-kit.tar.gz; \
    fi; \
    rm -f /tmp/release.json
WORKDIR /opt/inferzero
COPY entrypoint.sh /usr/local/bin/inferzero-entrypoint
RUN chmod 0755 /usr/local/bin/inferzero-entrypoint
EXPOSE 8090
ENTRYPOINT ["/usr/local/bin/inferzero-entrypoint"]
