# Commits

> **Status:** Normative (Mandatory) · **Scope:** All Contributors & AI Agents

Commit messages follow
[Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/) as
[`@commitlint/config-conventional`](https://www.npmjs.com/package/@commitlint/config-conventional)
checks it. Those two are the reference; this file does not restate them.

## Scopes in this repository

None fixed yet. Add a scope here only when it names an area of this repository
that a reader of `git log` would not recognise unaided.

## What enforces this

Where `scripts/git-hooks/commit-msg` exists (`just install-hooks` wires it), it
checks the header rules of the preset — type, lowercase start, at most 100
characters, no full stop, the `!` after the scope — and the blank line before
the body. It runs in milliseconds and never inspects your files.

If the hook rejects a message, your text is not lost:

```sh
git commit -e -F .git/COMMIT_EDITMSG
```
