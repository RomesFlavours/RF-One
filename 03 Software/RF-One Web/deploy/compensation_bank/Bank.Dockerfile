ARG BASE
FROM ${BASE}
USER root
COPY bank/ /tmp/bank-adp/
RUN python /tmp/bank-adp/install.py && id bank
USER bank
