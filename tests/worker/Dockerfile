ARG WORKER=relay-worker:1
FROM ${WORKER}
USER root
COPY harness.cjs /opt/harness.cjs
RUN chmod -R a+rX /opt/worker && mkdir /opt/test && chmod 755 /opt/harness.cjs && ln -s /opt/harness.cjs /opt/test/codex && ln -s /opt/harness.cjs /opt/test/claude
ENV PATH=/opt/test:$PATH
USER node
