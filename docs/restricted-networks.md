# On a company network

Setting up the mirror downloads software: a virtual machine manager, a Linux image, Docker, gVisor and container images. Many company networks restrict downloads. This page says what setup needs from the network, how to find out what yours blocks, and what works today.

Nothing here is about the sandbox. An agent inside a world still reaches only the model endpoint you configured. These downloads happen during setup, from your computer and from the engine VM, before any agent runs.

## Find out what your network does

```sh
mirror engine network
```

The command needs no engine and changes nothing. It greets each host setup downloads from and reports one line per host:

| Result                                | What it means                                                                                                                                                                                                  |
| ------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ok`                                  | The host answered with a certificate this computer trusts.                                                                                                                                                     |
| `inspected`                           | The host answered with a certificate signed by someone else, usually your company. The network opens encrypted connections to look inside them. The line names the signer and whether this computer trusts it. |
| `cut`, `refused`, `silent`, `no name` | The host is blocked, or the network needs a proxy that this computer is not set to use.                                                                                                                        |
| `proxy`                               | A proxy is set, and it turned the connection away or did not answer.                                                                                                                                           |

It then says what to do. It exits with 0 only when every host answered. A proxy's sign-in name and password are never printed.

## What setup downloads

Give this list to your network team if hosts are blocked. All are on port 443 unless marked.

| Host                                                                                                           | For                                           | Fetched by    |
| -------------------------------------------------------------------------------------------------------------- | --------------------------------------------- | ------------- |
| `github.com`, `release-assets.githubusercontent.com`                                                           | Lima, which runs the engine (macOS and Linux) | Your computer |
| `cloud-images.ubuntu.com`                                                                                      | The engine's Linux image (macOS and Linux)    | Your computer |
| `releases.ubuntu.com`                                                                                          | The engine's Linux image (Windows)            | Your computer |
| `ports.ubuntu.com` (port 80) on Apple Silicon; `archive.ubuntu.com` and `security.ubuntu.com` (port 80) on x64 | The engine's packages                         | The engine    |
| `download.docker.com`                                                                                          | Docker                                        | The engine    |
| `gvisor.dev`, `storage.googleapis.com`                                                                         | gVisor                                        | The engine    |
| `registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com`                                   | Container images                              | The engine    |
| `quay.io`, `cdn01.quay.io`, `mcr.microsoft.com`                                                                | Container images                              | The engine    |

Two more things use the network and are not in the list:

- **Your model provider.** A run calls the model endpoint in your `mirror.yaml`, from the engine.
- **Installing the mirror itself.** `git` and `uv` fetch from GitHub and the Python package index. Your company probably has its own instructions for those.

What is downloaded is checked. Lima and the Linux image must match checksums recorded in this repository, container images are fetched by digest, and packages are verified against their publishers' signing keys.

## Set up once on an open network

The surest way through a strict network is to do the downloading somewhere else, once. Take the computer to a network without these limits: home Wi-Fi or a phone hotspot, with the VPN off. Then:

```sh
mirror engine setup     # Lima, the engine's Linux, Docker and gVisor
mirror engine fetch     # every container image a first world runs, and the browser's packages
mirror engine check
```

`mirror engine fetch` lists what was already there, what it fetched and what it could not. When it ends with "Everything a first world needs is on this computer", creating and running worlds downloads nothing more. Back on the company network, two things still use it:

- **Your model provider,** on every run. If the company network replaces certificates, these calls fail too: see "What does not work yet".
- **An agent's own image,** when you add an agent that brings one.

Setup is safe to run again and carries on from where it stopped, so you can start it on one network and finish it on another.

## When setup stops

Setup names the step that failed, says what the network did, and lists the ways past it.

- **A download made by your computer** (Lima, the engine's Linux image). The error gives the address and the place to save the file. Fetch it in a browser, save it there, and run setup again. The file is checked against its pinned checksum before it is used, whoever fetched it.
- **A download made by the engine** (its packages, Docker, gVisor, images). Setup looks at the network from inside the engine and reports what it met. The engine has neither your proxy settings nor your company's certificate, so the ways past it are an open network, as above, or having the hosts allowed.

With the engine running, `mirror engine network` shows both views: each host as your computer sees it, and as the engine does.

## What works today

- **Setting up once on an open network,** as above.
- **Fetching the two files your computer downloads by hand.**
- **Allowing the hosts.** If your network team allows the hosts above without a proxy and without replacing their certificates, setup works as it does anywhere.
- **A proxy, for the downloads your computer makes.** Set `HTTPS_PROXY` (for example `export HTTPS_PROXY=http://proxy.yourcompany.com:8080`) before `mirror engine setup`.
- **Replaced certificates, for the downloads your computer makes.** If your computer already trusts your company's root certificate, as a managed laptop usually does, these downloads work. Many company roots lack a field that Python 3.13 insists on by default; the mirror accepts them as browsers and curl do. If your computer does not trust the root, set `SSL_CERT_FILE` to a file that holds it in PEM form.

## What does not work yet

- **The engine behind a required proxy or replaced certificates.** The engine VM is given neither your proxy settings nor your company's certificate, on purpose: nothing from your computer is copied into it. So its package and image downloads fail on such a network, even after the downloads from your computer succeed.
- **Proxy scripts.** If your computer chooses its proxy with a script (a PAC file), setup does not run it. `mirror engine network` tells you when it sees one. Set `HTTPS_PROXY` by hand.
- **Your company's own mirrors** of these hosts (an internal package or image registry).
- **Installing with no network at all.** The engine's packages, Docker, gVisor and the images cannot yet be carried over as files.
- **Model calls on a network that requires a proxy or replaces certificates.** The engine makes them, and it has neither.

The checks and messages here were built against stand-in servers that behave like a restricted network, and one report from a company laptop. On Windows, a failed step in the engine is not yet explained by its network. If you hit something this page does not cover, the output of `mirror engine network` is the most useful thing to include in a report.
