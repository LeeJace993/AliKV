# Local ARM64 images only. Build context is assembled by prepare.py.
ARG RUNTIME_BASE
ARG VLLM_BASE
FROM ${RUNTIME_BASE} AS runtime
USER root
ARG SOURCE_ID
ENV LD_LIBRARY_PATH=/home/Mooncake/outputs/lib:/usr/lib64/urma:${LD_LIBRARY_PATH}
COPY etcd /usr/local/bin/etcd
COPY patch_takeover.sh check-runtime.sh /opt/alikv-check/
RUN bash /opt/alikv-check/check-runtime.sh
LABEL org.alikv.nof.role="runtime" org.alikv.nof.source="${SOURCE_ID}"

FROM runtime AS payload
COPY extra/ /opt/extra/
COPY payload.sh /opt/alikv-check/
RUN bash /opt/alikv-check/payload.sh

FROM ${VLLM_BASE} AS vllm
USER root
ARG SOURCE_ID
COPY --from=payload /opt/transfer/ /opt/alikv-nof/
COPY --from=payload /home/Mooncake/outputs/lib/ /home/Mooncake/outputs/lib/
ENV LD_LIBRARY_PATH=/home/Mooncake/outputs/lib:/opt/alikv-nof/lib:/usr/lib64/urma:${LD_LIBRARY_PATH}
ENV PYTHONPATH=/opt/alikv-nof/trace:${PYTHONPATH}
COPY check-vllm.sh /opt/alikv-check/
RUN bash /opt/alikv-check/check-vllm.sh
LABEL org.alikv.nof.role="vllm" org.alikv.nof.source="${SOURCE_ID}"
