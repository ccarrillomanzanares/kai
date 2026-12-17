# Security

## Reporting a problem

Please report security problems privately, not in a public issue:
[open a private report](https://github.com/ccarrillomanzanares/kai/security/advisories/new)
on GitHub ("Report a vulnerability" in the repository's Security tab). Say what you did,
what happened and which version of kai and operating system you used. You will get an
answer there.

Only the latest release gets fixes.

## What kai defends against

kai lets a language model act on your computer, so the main risk is the model being
fooled by text it reads (a web page, a window, a file name) into doing something you
did not ask for. kai's defences are the confirmation dialogs described under
"Permissions" in the [README](README.md), which the model cannot answer, and the stop
key. They are a safety net, not a guarantee. These count as security problems:

- An action that should ask for permission at the level in use and runs without asking.
- A way for the model, or for what it reads, to answer or hide a confirmation dialog, or
  to make it show something other than what will run.
- kai sending anything anywhere other than to Google's Gemini API (the conversation and
  the screenshots kai takes), to the sites you ask it to open, to GitHub (the check for
  a new version), to the browser's download site the first time no browser is installed
  and to the diagnostics server when you press Send.
- The API key ending up in logs, diagnostics or anywhere but your system's keychain.
- A problem in the diagnostics receiver (`server/`), the installers or the release
  workflow.

Known limits, documented rather than fixed: at the level "Only ask before destructive
commands" the check for destructive commands is a list of patterns and can be got
around; the check for text read in a private place and sent to a website misses text
that is reworded, encoded or very short; and anything that runs as you on your computer
can change kai's settings.
