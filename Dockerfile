# Verified Delivery Harness: one image, linux/amd64, serving Factory contract v1 on $PORT.
#
#   docker build --platform linux/amd64 \
#     --build-context holdouts=../vdh-holdouts/cases -t vdh-harness .
#   docker run -p 8000:8000 -e PORT=8000 -e VDH_SECRET=... vdh-harness
#
# The holdout checks come in through their own build context and land in /opt/vdh-holdouts,
# outside the application folder; nothing the builder stage writes or reads is under that path,
# and the builder's prompts never include it. No secrets are baked in: VDH_SECRET, the model
# gateway (SIMHOURS_MODEL_* or VDH_MODEL_*), SIMHOURS_GIT_REMOTE and the relay key all come from
# the environment at run time. Sandbox names read by the code: SIMHOURS_MODEL_ANTHROPIC_BASE_URL /
# SIMHOURS_MODEL_OPENAI_BASE_URL / SIMHOURS_MODEL_API_KEY (model calls), SIMHOURS_BUDGET_USD (the run's
# cap, 10% kept in reserve), SIMHOURS_GIT_REMOTE (each product pushed to branch products/<id>) and
# SIMHOURS_WORKDIR (database, product repos, logs; /app/data when unset).
FROM --platform=linux/amd64 python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY harness ./harness
COPY products ./products
COPY scripts ./scripts
RUN pip install --no-cache-dir ".[llm]"

COPY --from=holdouts . /opt/vdh-holdouts/cases

RUN useradd --create-home --uid 10001 vdh \
 && mkdir -p /app/data /opt/vdh-holdouts/generated \
 && chown -R vdh:vdh /app/data /opt/vdh-holdouts/generated
USER vdh
RUN git config --global user.name "vdh-harness[bot]" \
 && git config --global user.email "vdh-harness@users.noreply.local" \
 && git config --global init.defaultBranch main

ENV PYTHONUNBUFFERED=1 \
    PORT=8000 \
    VDH_HOLDOUTS_DIR=/opt/vdh-holdouts/cases \
    VDH_EXAMINER_DIR=/opt/vdh-holdouts/generated \
    VDH_MODE=server

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/healthz', timeout=4)" || exit 1

# VDH_MODE=server: the front door on $PORT (put TLS in front of it).
# VDH_MODE=relay: connect out to the Sim Hours relay (needs SIMHOURS_RELAY_KEY); the HTTP server
# still runs on $PORT so /healthz answers, but traffic arrives through the relay.
CMD ["sh", "-c", "if [ \"$VDH_MODE\" = relay ]; then python -m harness.server & exec python -m harness.relay; else exec python -m harness.server; fi"]
