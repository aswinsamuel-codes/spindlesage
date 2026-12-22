# Security policy

## Report a vulnerability privately

Please do **not** open a public issue for a security problem.

Use GitHub's private vulnerability reporting: on the repository page, open **Security**, then **Report a vulnerability**. Describe what you found, how to reproduce it, and what it affects. Do not include real secrets, keys, camera addresses or pictures of people.

> Maintainer note: this needs **Private vulnerability reporting** switched on in the repository's Settings, under Security. Until it is, the button does not appear; contact the maintainer through their GitHub profile and ask for a private channel, without details.

This is a research project. There is no promised response time.

## Supported versions

| Version | Supported |
|---|---|
| 0.2.x | Yes |
| 0.1.x and older | No. Upgrade to 0.2 |

## Scope

SpindleSage is **advisory only**. It never sends commands to machines, and its leak and sound checks are experimental and not safety devices. In scope:

- Anything that would let SpindleSage, or someone using it, send a command to a machine.
- Bypassing roles, the approval rules (including the four-eyes rule) or the audit trail.
- Leaking API keys, the Telegram bot token, AI provider keys, camera addresses or leak pictures.
- Raising, hiding or changing leak alerts without the right key.
- Problems in the `Dockerfile` or `compose.yaml` that weaken the container's isolation.

Out of scope: detection accuracy of the experimental checks (please open a normal issue), problems that need an already compromised host, and third-party services such as Telegram, Anthropic or OpenAI.

The security design and known gaps are in [docs/security.md](docs/security.md).
