# Security policy

## Reporting a vulnerability

Please do not report security issues in public issues. Use GitHub's private vulnerability
reporting instead: on the repository's **Security** tab, choose **Report a vulnerability**. The
report is visible only to the maintainers until a fix is published. Include the affected version
and, if possible, steps to reproduce. We try to acknowledge reports within two weeks; fixes are made
on a best-effort basis.

## Supported versions

reproflow is a research prototype maintained on a best-effort basis
([status and maintenance](docs/overview.md#status-and-maintenance)). Security fixes, if any, go into the latest version only.

## What reproflow records

reproflow writes runlogs and recordings that can contain sensitive data. Keep that in mind before
sharing them:

- **Runlogs** record the node's environment, arguments, paths and host facts. Values of variables
  that look like credentials, and parameters declared with `role = "secret"`, are masked; a
  salted fingerprint lets two runs be compared without revealing the value.
- **Network recordings** (`network = "record"`, service `uses`) store requests and answers next to
  the runlog, prompts and model outputs included. Credentials (authorization headers) are not
  stored.
- **Container runs** mount the output directory, declared artifacts and caches from the host;
  `--docker-arg` passes any flag to Docker. A node gets write access to the directories of the
  states and outputs it declares.
