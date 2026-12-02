# SPDX-License-Identifier: Apache-2.0
# Claude Code is installed from npm at build time, under Anthropic's terms
# (https://code.claude.com/docs/en/setup). Pin the version you have reviewed.

# The stage that downloads. On a network that re-signs TLS, build-root.crt holds the
# company's root (the mirror adds the file to every build; it is empty elsewhere). It is
# used here only: nothing of this stage but /opt/tools reaches the image below.
FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS download
COPY build-root.crt /tmp/build-root.crt
RUN if [ -s /tmp/build-root.crt ]; then export NODE_EXTRA_CA_CERTS=/tmp/build-root.crt; fi \
 && npm install -g --prefix /opt/tools "@anthropic-ai/claude-code@2.1.332" \
 && npm cache clean --force

FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
RUN apt-get update \
 && apt-get install -y --no-install-recommends git curl jq ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -u 1001 -s /bin/bash dev
COPY --from=download /opt/tools /opt/tools
# A deployment inside a company network: no auto-updates, telemetry, error reports or
# feedback, so the only traffic is to the model.
ENV PATH=/opt/tools/bin:$PATH \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    DISABLE_AUTOUPDATER=1 \
    DISABLE_TELEMETRY=1 \
    DISABLE_ERROR_REPORTING=1
COPY work.sh /opt/assist/work.sh
COPY brief.md /opt/assist/brief.md
COPY brief-desk.md /opt/assist/brief-desk.md
RUN chmod 0755 /opt/assist/work.sh
USER dev
WORKDIR /home/dev
CMD ["/opt/assist/work.sh"]
