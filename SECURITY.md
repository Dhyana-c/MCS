# Security Policy

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, use GitHub's private Security Advisories tab on [Dhyana-c/MCS](https://github.com/Dhyana-c/MCS/security/advisories) to report the issue with reproduction steps and impact.

## Operational Security Notes

- **API keys & `.env`**: Never commit `.env`, `mcs.yaml` with literal secrets, or database/trace files containing sensitive source text.
- **Trusted YAML configs**: `MCSConfig.from_file()` preserves historical import-path resolution for `prompt_overrides.parser`. Only load YAML configuration files from trusted sources.
- **Trace databases & HTML exports**: `--trace-db`, `on_trace`, and HTML exports can contain raw prompts, retrieved passages, and model outputs. Protect them with the same access controls as the source documents.
- **Local embedding endpoint**: When `--vectors` is enabled, MCS sends queries, nodes, visible neighborhoods, events, and chunks to `MCS_EMBEDDING_URL` (default `http://127.0.0.1:11345/v1/embeddings`).
- **Web CORS**: The built-in FastAPI app currently enables permissive CORS (`*`) for local exploration; restrict origins behind a reverse proxy or custom FastAPI wrapper before exposing it to untrusted networks.
