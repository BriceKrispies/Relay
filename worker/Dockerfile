ARG PACKAGES=registry
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS base
WORKDIR /opt/worker
# Native binaries also need a PEM bundle. Use the roots shipped with the pinned Node runtime.
RUN node -e "const fs=require('node:fs');fs.mkdirSync('/etc/ssl/certs',{recursive:true});fs.writeFileSync('/etc/ssl/certs/ca-certificates.crt',require('node:tls').rootCertificates.join('\\n')+'\\n')"
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
COPY package*.json ./

FROM base AS registry
RUN npm ci --no-audit --no-fund && npm cache clean --force

# Optional offline stage for a trusted Linux npm ci on the same architecture.
FROM base AS staged
COPY --chown=node:node node_modules ./node_modules

FROM ${PACKAGES} AS worker
ENV PATH=/opt/worker/node_modules/.bin:$PATH DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
USER node
RUN test -s "$SSL_CERT_FILE" && codex --version && claude --version
ENV HOME=/job/home
