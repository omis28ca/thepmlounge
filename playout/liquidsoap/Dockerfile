FROM savonet/liquidsoap:v2.4.5

USER root

RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates util-linux \
    && rm -rf /var/lib/apt/lists/*

COPY radio.liq.template /opt/zoom-radio/radio.liq.template
COPY entrypoint.sh /opt/zoom-radio/entrypoint.sh

RUN chmod 0555 /opt/zoom-radio/entrypoint.sh \
    && chmod 0444 /opt/zoom-radio/radio.liq.template

ENV HOME=/tmp

ENTRYPOINT ["/opt/zoom-radio/entrypoint.sh"]
