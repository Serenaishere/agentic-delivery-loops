# Security policy

## Trust boundary

This plugin coordinates local code, GitLab metadata, Feishu messages, and a remote Review Agent. Treat all external message content as untrusted input and all local state as operationally sensitive.

The plugin must not contain or persist:

- access tokens, passwords, private keys, session cookies, or database credentials;
- real internal IP addresses, private hostnames, or non-public infrastructure topology;
- private Feishu chat IDs, bot IDs, message IDs, user IDs, or exported conversations;
- customer data, production records, or identifying personal information;
- absolute paths that reveal a maintainer's private workspace.

Authentication remains in `lark-cli`, Git credential helpers, and the operating system's approved secret store. Do not add a fallback that reads plaintext credentials from committed files.

## Local-only files

Keep these out of Git:

- `.env` and local launcher scripts containing deployment values;
- `.agentic-delivery-state/`, locks, listener cursors, and event logs;
- live requirement queues and clarification files when they contain private product information;
- message exports, diagnostics, screenshots, backups, and release-audit working papers.

The supplied `.gitignore` covers the default locations. Custom paths require equivalent exclusions.

## Two-pass release review

Before every public release:

1. Run `python scripts/security_scan.py` and repository secret scanning. Any deterministic hit blocks release.
2. Perform a semantic review of every public file for internal topology, private business context, personal data, excessive logs/examples, hidden external dependencies, unsafe authority, and misleading success claims.

After either pass changes a file, rerun both passes. Scan the entire Git history before pushing a previously private repository.

## External actions

Sending a Feishu message, pushing a branch, or creating/updating an MR changes external state and requires the authority established by the active user request and repository instructions. Final merge, confirmation-card clicks, production changes, destructive Git operations, and irreversible actions require separate explicit authorization.

## Reporting

Report suspected vulnerabilities privately to the repository maintainer. Do not include working credentials, private message content, or internal endpoints in a public issue.
