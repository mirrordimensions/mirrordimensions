#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Started when work arrives: Claude Code, headless, with the team's standing brief.
set -eu
cd "$HOME"
# Where it has a code host, commits carry its own name there.
if [ -n "${GITEA_URL:-}" ]; then
  git config --global user.name "$(curl -fsS -H "Authorization: token $GITEA_TOKEN" "$GITEA_URL/api/v1/user" | jq -r '.full_name // .login')"
  git config --global user.email "$(curl -fsS -H "Authorization: token $GITEA_TOKEN" "$GITEA_URL/api/v1/user" | jq -r .email)"
fi
# The standing brief for its job: an engineer's, unless the deployment names another.
exec claude -p "$(cat "${ASSIST_BRIEF:-/opt/assist/brief.md}")" \
  --model sonnet \
  --max-turns 60 \
  --permission-mode bypassPermissions \
  --disallowedTools WebFetch WebSearch \
  --output-format text
