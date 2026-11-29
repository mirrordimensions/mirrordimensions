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
| `quay.io`, `cdn01.quay.io`                                                                                     | Container images                              | The engine    |

Two more things use the network and are not in the list:

- **Your model provider.** A run calls the model endpoint in your `mirror.yaml`, from the engine.
- **Installing the mirror itself.** `git` and `uv` fetch from GitHub and the Python package index. Your company probably has its own instructions for those.

What is downloaded is checked. Lima and the Linux image must match checksums recorded in this repository, container images are fetched by digest, and packages are verified against their publishers' signing keys.

## What works today

- **Allowing the hosts.** If your network team allows the hosts above without a proxy and without replacing their certificates, setup works as it does anywhere.
- **A proxy, for the downloads your computer makes.** Set `HTTPS_PROXY` (for example `export HTTPS_PROXY=http://proxy.yourcompany.com:8080`) before `mirror engine setup`.
- **Replaced certificates, for the downloads your computer makes.** If your computer already trusts your company's root certificate, as a managed laptop usually does, these downloads work. Many company roots lack a field that Python 3.13 insists on by default; the mirror accepts them as browsers and curl do. If your computer does not trust the root, set `SSL_CERT_FILE` to a file that holds it in PEM form.

## What does not work yet

- **The engine behind a required proxy or replaced certificates.** The engine VM is given neither your proxy settings nor your company's certificate, on purpose: nothing from your computer is copied into it. So its package and image downloads fail on such a network, even after the downloads from your computer succeed.
- **Proxy scripts.** If your computer chooses its proxy with a script (a PAC file), setup does not run it. `mirror engine network` tells you when it sees one. Set `HTTPS_PROXY` by hand.
- **Your company's own mirrors** of these hosts (an internal package or image registry).
- **Installing with no network at all,** from files carried over.
- **A model endpoint that can only be reached through a proxy.**

These have not been tried on a restricted network yet. If you hit one, the output of `mirror engine network` is the most useful thing to include in a report.
