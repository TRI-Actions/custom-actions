# Get JFrog Credentials (GHES)

A reusable GitHub Action that gets a **short-lived (10-minute), read-only JFrog token** for jobs on our GHES server (`github.shared-services.aws.tri.global`). It needs no stored secret, no JFrog account request, no GitHub secret, and no `id-token: write` permission.

It packages step **A2** of the Confluence page [JFrog login from GHES Actions, without stored secrets](https://toyotaresearchinstitute.atlassian.net/wiki/spaces/IKB/pages/5541724179/JFrog+login+from+GHES+Actions+without+stored+secrets) as one `uses:` line. On github.com, use [`get-jfrog-credentials`](../get-jfrog-credentials/README.md) (GitHub OIDC) instead.

## How it works

1. The CodeBuild runner already has its own AWS role. The action assumes IE's shared hub role `arn:aws:iam::371027173325:role/jfrog-reader`. Only CodeBuild runner roles (`*-build-role-*`) in TRI's AWS org may assume it, and the role has no AWS permissions.
2. It signs an STS `GetCallerIdentity` request as that role with **SigV4a** and sends only the signed headers to JFrog's `/access/api/v1/aws/token`.
3. JFrog verifies the signature with AWS, sees `jfrog-reader` (mapped to `ghes-shared-ci`), and returns a read-only token.

Each login shows up in CloudTrail in account 371027173325 under the session name `<org>-<repo>-<run id>`.

---

## Prerequisites

- The job runs on a **CodeBuild runner** (`runs-on: codebuild-<runner>-...`). GitHub-hosted and other self-hosted runners won't work.
- The runner image has `python3` with `venv` and can reach public PyPI. The action installs `boto3[crt]` into a throwaway venv.
- The packages you need are in one of the repositories below.

## What the token can read

| What | JFrog index URL path |
|------|----------------------|
| CDK construct library (Python), plus a public PyPI proxy | `api/pypi/ie-cdk-construct-library-pypi-dev/simple` |
| RSE Python libraries | `api/pypi/rse-packages-python-libraries/simple` (in uv, mark the index `explicit = true`) |
| CDK construct library (npm), plus a public npm proxy | `api/npm/ie-cdk-construct-library-npm-dev/` |
| Terraform modules | `ie-tf-modules-aws` |

If you need another repository, ask IE. Access is granted to `ie-tf-modules-readers` in `TRI-IE/jfrog-access` `shared/permissions.tf`. This login can't publish.

---

## Inputs

| Name | Description | Default |
|------|-------------|---------|
| `jfrog-url` | JFrog platform base URL | `https://toyotaresearchinstitute.jfrog.io` |
| `role-arn` | AWS IAM hub role to assume | `arn:aws:iam::371027173325:role/jfrog-reader` |
| `aws-region` | Region for the STS client | `us-east-1` |
| `expires-in` | Token lifetime in seconds | `600` |
| `python` | Python interpreter used to build the helper venv | `python3` |
| `write-netrc` | If `true`, write `~/.netrc` so `curl -n` / Terraform pick the token up | `true` |

## Outputs

| Name | Description |
|------|-------------|
| `user` / `username` | JFrog user, always `ghes-shared-ci` |
| `token` / `access-token` | Short-lived JFrog token, masked in logs |

`user` and `token` match the inline step on the Confluence page, so its A3 snippets work unchanged. `username` and `access-token` match `get-jfrog-credentials`. The token is also exported as `JF_ACCESS_TOKEN`.

---

## Usage

Add the step directly before the step that installs packages:

```yaml
jobs:
  build:
    runs-on: codebuild-<RUNNER_STACK>-<REPO>-${{ github.run_id }}-${{ github.run_attempt }}
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v4

      - name: Get JFrog token
        id: jfrog
        uses: TRI-Actions/custom-actions/actions/get-jfrog-credentials-ghes@get-jfrog-credentials-ghes/v1
```

Then pass the token to your package tool.

**uv** (your `pyproject.toml` has `[[tool.uv.index]] name = "tri-cdk"`):

```yaml
      - name: Install
        env:
          UV_INDEX_TRI_CDK_USERNAME: ${{ steps.jfrog.outputs.user }}
          UV_INDEX_TRI_CDK_PASSWORD: ${{ steps.jfrog.outputs.token }}
        run: uv sync --locked
```

The variable names are your index name in upper case. An index named `my-index` uses `UV_INDEX_MY_INDEX_USERNAME` / `UV_INDEX_MY_INDEX_PASSWORD`.

**pip:**

```yaml
      - name: Install
        env:
          PIP_EXTRA_INDEX_URL: https://${{ steps.jfrog.outputs.user }}:${{ steps.jfrog.outputs.token }}@toyotaresearchinstitute.jfrog.io/artifactory/api/pypi/ie-cdk-construct-library-pypi-dev/simple
        run: pip install tri-cdk-construct-library
```

**npm:**

```yaml
      - name: Install
        env:
          JF_TOKEN: ${{ steps.jfrog.outputs.token }}
        run: |
          npm config set //toyotaresearchinstitute.jfrog.io/artifactory/api/npm/ie-cdk-construct-library-npm-dev/:_authToken "$JF_TOKEN"
          npm ci
```

**curl / Terraform:** `~/.netrc` is written by default, so `curl -n` works. Add a cleanup step at the end of the job:

```yaml
      - name: Cleanup credentials
        if: always()
        run: rm -f ~/.netrc
```

### Things to know

- The token expires after 10 minutes by default. Put the step right before the install step. If a later step needs JFrog again, run the action again.
- Every job shares one JFrog user (`ghes-shared-ci`). Logins are still traceable through the CloudTrail session name.
- Moving off a stored token? Replace your SSM, secret, or `.npmrc` login step with this action, then ask the owner of the old credential to retire it.

---

## Troubleshooting

| Error in the log | Cause | Fix |
|------------------|-------|-----|
| `Runner has no usable AWS credentials` or `AccessDenied` on `AssumeRole` | Not a CodeBuild runner, or a runner outside TRI's AWS org | Use a `codebuild-...` runner. Ask IE if the account is new. |
| `JFrog AWS token exchange failed (HTTP 401/404)` | JFrog-side mapping problem | Contact IE |
| 401/403 during `uv sync`, `pip`, or `npm` | Repository not in the table above, or the token expired | Move the token step closer, or request access |
| `No module named venv` or `python3: command not found` | The runner image has no Python 3 with venv | Use a standard CodeBuild image, or set the `python` input |
