#!/bin/sh
# UserPromptSubmit wrapper: stdin carries the hook payload, stdout is injected
# into the conversation as pre-turn context.
# Set AGENTDOCK_PYTHON to your interpreter if `python` is not on PATH.
exec "${AGENTDOCK_PYTHON:-python}" \
     "$(dirname "$0")/agentdock-triage-hook.py"
