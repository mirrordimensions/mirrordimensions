# SPDX-License-Identifier: Apache-2.0
"""Public material a world is compared with, and how it is fetched.

Three sources, each under a licence that allows this use (owner, 2026-11-28): the 18F
Handbook (CC0 1.0), the Kubernetes community repository (Apache-2.0) and the Sourcegraph
handbook (Apache-2.0). None of it is in this package. The pages listed here are downloaded
when the user runs the test, from one pinned commit of each repository, and kept in the
user's own data folder. A page is text to compare with; nothing in it is run.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.tls import outbound_context

RAW = "https://raw.githubusercontent.com"
LIMIT = 400_000  # bytes: a page far larger than any listed here is not a page


@dataclass(frozen=True)
class Source:
    name: str
    repository: str
    commit: str
    licence: str
    # Names that say whose page it is; replaced, as the world's company name is.
    names: tuple[str, ...]
    pages: tuple[str, ...]


# Each `commit` is a public git commit id, not a credential. The secret scanner reads forty
# hex characters in a file that says "sourcegraph" as an access token, so each is marked.
SOURCES: tuple[Source, ...] = (
    Source(
        name="18F Handbook",
        repository="18F/handbook",
        commit="c220f93896b39e9e4ab0f486a1d5bf346ac06e3e",  # gitleaks:allow
        licence="CC0 1.0 Universal",
        names=("18F", "TTS", "GSA", "Technology Transformation Services"),
        pages=(
            "pages/general-information-and-resources/tech-policies/password-requirements.md",
            "pages/getting-started/classes/meetings-and-meeting-tools.md",
            "pages/tools/slack/guidelines.md",
            "pages/tools/slack/getting-started.md",
            "pages/tools/slack/integrations.md",
            "pages/tools/slack/notifications-general-communication.md",
            "pages/tools/slack/user-management.md",
            "pages/travel-and-leave/going-out-of-office.md",
            "pages/updating-the-handbook/edit-in-github.md",
            "pages/training-and-development/working-groups-and-guilds-101.md",
        ),
    ),
    Source(
        name="Kubernetes community",
        repository="kubernetes/community",
        commit="f9a2228599b006184b1ae879c5a11f8ce73c1e7e",  # gitleaks:allow
        licence="Apache-2.0",
        names=("Kubernetes", "CNCF", "k8s"),
        pages=(
            "communication/best-practices.md",
            "communication/slack-announcement-policy.md",
            "communication/sensitive-comms-guidelines.md",
            "communication/moderators.md",
            "communication/website-guidelines.md",
            "communication/contributor-comms/automation/announcement-guidelines.md",
            "committee-security-response/README.md",
            "contributors/devel/automation.md",
            "contributors/devel/sig-node/cherry-picks.md",
            "contributors/devel/sig-architecture/staging.md",
        ),
    ),
    Source(
        name="Sourcegraph handbook",
        repository="sourcegraph/handbook",
        commit="5752928b213a3ddbc7cee4459524f404a5b96fb4",  # gitleaks:allow
        licence="Apache-2.0",
        names=("Sourcegraph",),
        pages=(
            "content/departments/engineering/dev/process/incidents/on_call.md",
            "content/departments/engineering/infrastructure/on-call.md",
            "content/departments/engineering/dev/process/releases/procedure.md",
            "content/departments/engineering/dev/process/gcp_access_process.md",
            "content/departments/engineering/dev/policies/cloud-access-control-policy.md",
            "content/departments/engineering/dev/onboarding/software-engineer-onboarding.md",
            "content/departments/engineering/teams/devops/deploy-code-change.md",
            "content/departments/engineering/teams/source/support_rotation.md",
            "content/departments/engineering/dev/tools/continuous_releasability.md",
            "content/departments/engineering/dev/process/deployments/security.md",
        ),
    ),
)

Fetch = Callable[[str], bytes]


def _download(url: str) -> bytes:
    if not url.startswith(RAW + "/"):  # only the pinned pages, only over TLS
        raise MirrorError(
            "The discriminator was asked to fetch something it does not list.",
            url,
            "Report this as a bug.",
        )
    request = urllib.request.Request(url, headers={"User-Agent": "mirrordimensions"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=30, context=outbound_context()) as response:  # noqa: S310
            return response.read(LIMIT + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise MirrorError(
            "A reference page could not be downloaded.",
            f"{url}: {exc}",
            "Check this computer's connection and run the command again, or compare with "
            "your own material only: --own <folder> --no-public.",
        ) from None


def url(source: Source, page: str) -> str:
    return f"{RAW}/{source.repository}/{source.commit}/{page}"


def load(cache: Path, fetch: Fetch = _download) -> tuple[list[tuple[Source, str]], int]:
    """Every listed page's text, downloading those not yet in `cache`. Returns the pages
    and how many were downloaded this time."""
    pages: list[tuple[Source, str]] = []
    downloaded = 0
    for source in SOURCES:
        folder = cache / source.repository.replace("/", "-") / source.commit[:12]
        for page in source.pages:
            kept = folder / page.replace("/", "__")
            if not kept.is_file():
                data = fetch(url(source, page))
                if len(data) > LIMIT:
                    raise MirrorError(
                        "A reference page is far larger than expected.",
                        f"{url(source, page)} is over {LIMIT} bytes.",
                        "Report this as a bug.",
                    )
                folder.mkdir(parents=True, exist_ok=True)
                kept.write_bytes(data)
                downloaded += 1
            pages.append((source, kept.read_text(encoding="utf-8", errors="replace")))
    return pages, downloaded
