FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md README.zh-CN.md mcs_cli.py ./
COPY mcs ./mcs
COPY mcs_agent ./mcs_agent
COPY mcs_mcp ./mcs_mcp

RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir ".[agent]"

ENV MCS_DB=/data/memory.db
VOLUME ["/data"]
EXPOSE 8000

CMD ["mcs", "serve", "--host", "0.0.0.0", "--port", "8000", "--demo"]
