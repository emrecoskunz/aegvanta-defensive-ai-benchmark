# Security

The preview accepts locally generated synthetic records. It has no provider network transport, application credentials or deployment targets. Do not submit company logs, personal identifiers, model keys, study seeds or unreleased observations in issues.

For a sensitive report, use GitHub's private vulnerability reporting option when available. Otherwise open a minimal issue asking the maintainer for a private contact channel. Include the affected release and the impact. Use synthetic examples for reproduction.

CI checks pull requests with read-only repository permissions. A successful default-branch build produces a downloadable wheel. The workflow has no package-registry credentials. The runtime uses the Python standard library. Build-time dependencies and GitHub Actions require review when updating their pins. Access to hosted runners, release tags and the maintainer account remains part of the supply chain.
