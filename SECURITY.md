# Security policy

## Supported versions

Only the latest release gets security fixes. Older versions do not.

## Reporting a vulnerability

Please report it privately, not in a public issue:

1. Open the repository's **Security** tab.
2. Choose **Report a vulnerability** (GitHub's private vulnerability reporting).
3. Fill in the form. Only you and the maintainer can see the report.

Please include:

- the version or commit you tested;
- what an attacker can do, and what they need first (local access, a planted
  document, a malicious web page, and so on);
- steps to reproduce, and a proof of concept if you have one;
- any fix or mitigation you suggest.

This is a solo project, so replies and fixes are best effort. The fix ships in
the next release and the advisory is published once it is out.

## Scope and known limits

Personal Copilot is a local, single-user app. The threat model, the controls in
place and the known open findings (for example, a hostile document can still
steer an answer sometimes) are in [docs/security.md](docs/security.md). A report
that a listed limit can be triggered is still welcome if it goes further than
the document says.
