# SPDX-License-Identifier: Apache-2.0
# The stage that downloads. On a network that re-signs TLS, build-root.crt holds the
# company's root (the mirror adds the file to every build; it is empty elsewhere). It is
# used here only: nothing of this stage but /opt/lib reaches the image below.
FROM python:3.13-alpine@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e AS download
COPY build-root.crt /tmp/build-root.crt
RUN if [ -s /tmp/build-root.crt ]; then export PIP_CERT=/tmp/build-root.crt; fi \
 && pip install --no-cache-dir --target /opt/lib "anthropic==1.17.0"

FROM python:3.13-alpine@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e
RUN adduser -D -u 1000 svc
COPY --from=download /opt/lib /opt/lib
ENV PYTHONPATH=/opt/lib
COPY agent.py /opt/assist/agent.py
USER svc
WORKDIR /home/svc
CMD ["python", "/opt/assist/agent.py"]
