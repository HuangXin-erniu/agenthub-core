# Contributing

Keep contributions reusable across projects.

## Report a bug or suggest a feature

Use the [issue chooser](https://github.com/HuangXin-erniu/agenthub-core/issues/new/choose) to start a bug report or feature request. For a bug, include the runtime version, operating system, commands that reproduce it, and the expected and actual behavior. A minimal example using a temporary Git repository and a fictional registration helps maintainers reproduce the problem.

For a feature, describe the workflow, where it gets stuck, and what would let you finish it. For vulnerabilities, follow the [security reporting policy](SECURITY.md#reporting). Remove private registrations, hostnames, credentials, business code, state databases, datasets, model artifacts, deployment copies, and identifying details from any commands, logs, or attachments you share.

## Prepare a pull request

1. Read the [repository working rules](AGENTS.md) and make a focused change in an isolated checkout or branch.
2. Preserve the documented CLI and configuration contract, or explain the compatibility impact. Add regression coverage for changes to lifecycle, permissions, isolation, or deployment behavior. Use temporary repositories and fictional identities for tests.
3. Keep English and Simplified Chinese READMEs aligned, including commands, links, and claims about project behavior. Follow the version policy in the [Core specification](docs/SPEC.md#10-version-and-documentation-policy).
4. When adding a public file, list it in `release-files.json` and update the publication test. Review the staged filenames and content before committing.
5. Use the [PR template](.github/pull_request_template.md) to explain the motivation, behavior change, compatibility impact, and validation.

## Verify locally

Run these commands from an isolated Core checkout with disposable registrations.

```sh
python scripts/audit_agenthub.py
python -m unittest discover -s tests -v
python scripts/check_release.py --staged
python scripts/check_release.py --history
```

Run the staged scan after staging changes and the history scan before pushing. The release allowlist and scanner cover the public file set, credentials, and private paths. Review the staged content even when a path is ignored by Git.

Use your GitHub `noreply` email if you want to keep your personal address private. Follow `.gitattributes` for line endings. CI runs on Windows and Linux with read-only repository permissions and uses disposable fixtures. The [release guide](RELEASING.md) covers versioning, tagging, and GitHub Releases.
