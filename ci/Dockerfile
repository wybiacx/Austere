# Build once on the Linux amd64 Runner; see doc/gitlab_ci.md#ci-test-image.
# Keep the full Python image: source dependencies can require its build tools.
FROM python:3.12-trixie

# Match the locally verified uv version. Bump the published image tag on changes.
ARG UV_VERSION=0.10.8

RUN sed -i \
    -e 's|http://deb.debian.org/debian-security|https://mirrors.tuna.tsinghua.edu.cn/debian-security|g' \
    -e 's|http://deb.debian.org/debian|https://mirrors.tuna.tsinghua.edu.cn/debian|g' \
    /etc/apt/sources.list.d/debian.sources

RUN apt-get update \
    && apt-get install -y --no-install-recommends git nodejs npm tmux screen \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --no-cache-dir \
    -i https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple \
    "uv==${UV_VERSION}"

# Fail the image build if any tool needed by verification is unavailable.
RUN python --version \
    && uv --version \
    && git --version \
    && node --version \
    && npm --version \
    && tmux -V \
    && screen --version

# Project sources and dependencies are installed by each job from its checkout.
