# Release checklist

## Prepare the candidate

1. Set `__version__` in `src/harmony_use/__init__.py`. Setuptools, CLI, MCP and probes read it. Check the README versions, release notes, change log and compatibility table. The signed Helper has an independent version.
2. Review the diff and Git history, including author and committer identities. Before changing repository visibility, review existing issues, PRs, attachments and CI logs. Exclude private device details, captures, signing configuration and local build files. Confirm the mailbox in [SECURITY.md](../SECURITY.md).
3. Run the [offline checks](../CONTRIBUTING.md) with and without Pillow. Run all examples with `--dry-run`. Record actual device and build coverage separately. Keep private diagnostics out of release assets.

## Build locally

Use an empty distribution directory. Build the wheel from the source archive. The checker compares packaged Python sources with the checkout, checks metadata and reports file hashes.

```sh
uv build
uvx twine check --strict dist/*.whl dist/*.tar.gz
python3 scripts/check_release.py > dist/SHA256SUMS
uvx --from dist/harmony_use-0.4.0-py3-none-any.whl harmony-use --version
uvx --from dist/harmony_use-0.4.0.tar.gz harmony-use-mcp --version
```

Test each archive in a clean environment. Run `harmony-use doctor --target TARGET_ID` on an authorized device. Confirm MCP initialization, tool discovery and a read-only model check. Rebuild after any source or metadata changes. Review links in [the PyPI description](PYPI.md).

## Publish after approval

- Verify the intended public history and project ownership on GitHub and PyPI. Confirm the distribution name, project access and release version before uploading. Keep package credentials outside the repository.
- Mark the change log with the actual release date, rebuild from the reviewed revision and verify CI. Tag that revision `v0.4.0`. Check repository visibility and all public links.
- Use [the release notes](release-0.4.0.md) for the GitHub Release. Attach only the checked wheel, sdist and SHA256SUMS. Download all three from GitHub and verify their hashes.
- In PyPI Trusted Publishing, select GitHub owner `liz7up`, repository `harmony-use`, workflow `publish.yml` and environment `pypi`. For the first upload, create a pending publisher under the PyPI account.
- From the public checkout run `gh workflow run publish.yml --ref v0.4.0`. This workflow verifies the two release assets against SHA256SUMS and uploads those exact files. Compare the hashes in PyPI's version metadata to the GitHub downloads.
- Test `uvx --from harmony-use==0.4.0 harmony-use --version` and `uvx --from harmony-use==0.4.0 harmony-use-mcp --version` outside the checkout. Update the roadmap and linked issues.
