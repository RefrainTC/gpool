# Security

## What gpool protects, and what it doesn't

gpool is made for a trusted network: your LAN, a VPN or a Tailscale tailnet. It has no TLS, so anyone who can see the traffic can read the tokens. Don't expose the server's port (8642 by default) to the internet.

Within that network there are two tokens:

- The **owner token** changes modes, policies and machines, and sends notes and messages. It stays on the server and on machines you choose to give it to (the Windows desktop needs it for the tray).
- The **agent token** claims GPUs and reports progress. It's what agent machines get.

You can also set a **dashboard password** (`gpool password`, or Settings on the dashboard) so a phone or another browser can log in without a token. The server keeps only a salted PBKDF2 hash of it in `server.json`, and an address that gets it wrong 10 times in 10 minutes is refused for the rest of those 10 minutes. Logging in with the password gives the same access as the owner token, so pick one you don't use elsewhere.

The dashboard keeps the token in an HttpOnly, SameSite=Strict cookie and refuses cross-site requests that change things. Agents can't see the Windows foreground app or process list that the owner sees.

gpool doesn't isolate GPUs. It coordinates processes that cooperate with it, and it is not a security boundary between users.

## Reporting a vulnerability

Please don't open a public issue for a security problem. Use GitHub's private reporting instead: the **Security** tab of this repository, then **Report a vulnerability**. Include what an attacker could do, what they would need (for example network access, or the agent token), and how to reproduce it.

You'll get an answer within a week. Fixes go into the next release and the changelog says what was fixed.
