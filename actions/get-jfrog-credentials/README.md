# Get JFrog Credentials

A reusable GitHub Action that gets a **short-lived JFrog access token** — no static secrets required.
It logs in to JFrog in one of two ways:

- **GitHub OIDC** (`oidc-provider`), for github.com:
  1. Requests a GitHub OIDC ID token scoped to the configured audience.
  2. POSTs it to JFrog's `/access/api/v1/oidc/token` endpoint, naming the OIDC provider configured in JFrog.
- **AWS IAM role** (`aws-role-arn`), for GHES, where JFrog cannot verify GitHub OIDC tokens:
  1. Assumes the role with the job's AWS credentials (for example a CodeBuild runner's role).
  2. Signs an STS `GetCallerIdentity` request as the role (SigV4a) and POSTs it to JFrog's `/access/api/v1/aws/token` endpoint.
     JFrog checks it with STS and returns a token for the JFrog user mapped to the role, valid for 10 minutes.

Either way, the action then takes the JFrog user name for basic auth and (by default) writes `~/.netrc` so `curl -n`, Terraform, and similar tools pick the credentials up transparently.
For GitHub OIDC that's the `sub` claim of the access token; for an AWS role it's the user JFrog returned with the token, because JFrog refuses the `sub` claim of those tokens in basic auth.

The access token is also exposed as a step output and as the `JF_ACCESS_TOKEN` environment variable for callers that prefer Bearer auth.

---

## Inputs

| Name | Description | Required | Default |
|------|-------------|----------|---------|
| `jfrog-url` | JFrog platform base URL | No | `https://toyotaresearchinstitute.jfrog.io` |
| `oidc-provider` | Name of the OIDC provider configured in JFrog (Administration → Security → OIDC). Set this or `aws-role-arn`. | One of the two | — |
| `audience` | OIDC audience to request from GitHub. Must match the audience configured on the JFrog provider. | No | `jfrog-github-oidc` |
| `aws-role-arn` | IAM role mapped to a JFrog user (`platform_aws_iam_role` in `TRI-IE/jfrog-access`), for example `arn:aws:iam::371027173325:role/jfrog-reader`. The job's AWS credentials assume it. Set this or `oidc-provider`. | One of the two | — |
| `write-netrc` | If `true`, write `~/.netrc` with the access token so `curl -n` / Terraform pick it up automatically | No | `true` |

## Outputs

| Name | Description |
|------|-------------|
| `access-token` | Short-lived JFrog access token |
| `username` | JFrog user name for basic auth with the token: the `sub` claim of the access token (GitHub OIDC) or the user mapped to the role (AWS IAM role) |

## Environment variables exported

| Name | Description |
|------|-------------|
| `JF_ACCESS_TOKEN` | The same access token, exposed to subsequent steps via `$GITHUB_ENV`. Matches the convention used by the JFrog CLI. |

---

## Prerequisites

### GitHub OIDC (`oidc-provider`)

- **Caller workflow must grant `id-token: write`** at the job (or workflow) level. Composite actions cannot grant permissions on the caller's behalf:
  ```yaml
  permissions:
    id-token: write
    contents: read
  ```
- **JFrog OIDC provider must exist** with an Identity Mapping whose **Claims JSON** matches the caller. The simplest stable filter is on the `repository` claim:
  ```json
  {"repository": "TRI-IE/<your-repo>"}
  ```
  Pinning to a specific workflow file is a stronger option:
  ```json
  {"repository": "TRI-IE/<your-repo>", "job_workflow_ref": "TRI-IE/<your-repo>/.github/workflows/<file>.yaml@*"}
  ```

### AWS IAM role (`aws-role-arn`)

- **The job has AWS credentials that may assume the role.**
  On a CodeBuild runner that is the runner's role: its policy needs `sts:AssumeRole` on the role, and the role's trust policy must allow the runner role.
  `jfrog-reader` trusts every role named `*-build-role-*` in TRI's AWS organization.
- **JFrog maps the role to a user** with `platform_aws_iam_role` in `TRI-IE/jfrog-access`.
  `jfrog-reader` maps to `ghes-shared-ci`, which can read the Terraform modules (`ie-tf-modules-readers`).
- **The runner has `python3`** and can reach `pypi.org`, `sts.amazonaws.com` and JFrog.
  The action installs `boto3[crt]` from public PyPI into a temporary virtual environment, because SigV4a needs `awscrt`.
- No `id-token: write` is needed.

---

## Example usage

```yaml
name: Publish module
on:
  pull_request:
    branches: [main]

jobs:
  publish:
    runs-on: ubuntu-latest
    permissions:
      id-token: write
      contents: read

    steps:
      - uses: actions/checkout@v4

      - name: Get JFrog Credentials
        uses: TRI-Actions/custom-actions/actions/get-jfrog-credentials@v1
        with:
          oidc-provider: ie-tf-modules

      # ~/.netrc is now populated; curl -n authenticates transparently
      - name: Upload artifact
        run: |
          curl -n -sSL -T module.zip \
            https://toyotaresearchinstitute.jfrog.io/artifactory/my-repo/module-1.0.0.zip

      # Or use Bearer auth via the exported env var
      - name: List repositories
        run: |
          curl -sSL -H "Authorization: Bearer $JF_ACCESS_TOKEN" \
            https://toyotaresearchinstitute.jfrog.io/artifactory/api/repositories | jq 'length'

      - name: Cleanup credentials
        if: always()
        run: rm -f ~/.netrc
```

### On GHES, with the CodeBuild runner's AWS role

```yaml
jobs:
  plan:
    runs-on: codebuild-<RUNNER_STACK>-<REPO>-${{ github.run_id }}-${{ github.run_attempt }}
    permissions:
      contents: read

    steps:
      - name: Get JFrog Credentials
        id: jfrog
        uses: TRI-Actions/custom-actions/actions/get-jfrog-credentials@main
        with:
          aws-role-arn: arn:aws:iam::371027173325:role/jfrog-reader

      - name: Terraform init
        env:
          TF_TOKEN_toyotaresearchinstitute_jfrog_io: ${{ steps.jfrog.outputs.access-token }}
        run: terraform init
```

### Cleanup

When `write-netrc` is left at its default, add an `if: always()` step that runs `rm -f ~/.netrc` as the last step in the job. Composite actions cannot register post-cleanup steps, so this stays the caller's responsibility.

---

## Troubleshooting

### GitHub OIDC

If the token exchange fails, the action prints JFrog's full error response **and** a redacted view of the GitHub ID-token claims (`sub`, `aud`, `repository`, `event_name`, `ref`, `job_workflow_ref`). Compare those values against the Identity Mapping's Claims JSON in JFrog — `FORBIDDEN` almost always means the caller's `sub` (or whichever claim you're filtering on) doesn't match the mapping.

### AWS IAM role

- `Could not assume <role> with the job's AWS credentials`: the job has no AWS credentials, its role may not call `sts:AssumeRole` on the role, or the role's trust policy doesn't allow it.
  The AWS error in the log says which.
- `JFrog refused the token request`: the action prints JFrog's response.
  Usually no JFrog user is mapped to the role in `TRI-IE/jfrog-access`.
