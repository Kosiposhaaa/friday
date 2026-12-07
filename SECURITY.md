# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `main` / latest release | Yes |

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities.

Instead, report security issues privately using **GitHub Security Advisories** ("Report a vulnerability" in the repository's **Security** tab), or contact the repository maintainer directly. Include:

- Affected component and file path (if known)
- Clear reproduction steps or proof of concept
- Potential impact

We aim to acknowledge reports within 72 hours and ship fixes promptly.

## Security Architecture Notes

Friday is designed as a **local-first** Windows assistant with strict boundaries between AI output and privileged actions:

- **Local Web Panel (`127.0.0.1:18766`):** Bound strictly to localhost (`127.0.0.1`) with a per-session random CSRF token (`window.__FRIDAY_TOKEN__`) verified on state-changing requests.
- **DPAPI Encrypted Secret Vault:** Passwords and sensitive credentials stored via the Vault or IMAP configuration are encrypted using Windows DPAPI (`CryptProtectData`) tied to the current Windows user and are never logged or exposed in plaintext to LLM prompts.
- **Confirm Gate:** High-impact or irreversible operations (sending messages, deleting files, running shell commands, submitting forms, or power actions) require explicit interactive user confirmation via Dynamic Island / HUD or chat before execution.
- **Speaker Voiceprint:** Optional local speaker verification prevents voice activation by third parties, TV, or background audio.
- **Local Recall Privacy Filters:** Screen recall runs 100% locally in SQLite FTS5 without continuous screenshots or cloud uploads, automatically pausing for incognito/private windows, banking/login/checkout pages, password managers, games, and fullscreen media.
