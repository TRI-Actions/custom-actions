"""Exchange an AWS IAM role identity for a short-lived JFrog access token.

JFrog cannot reach GHES to verify a GHES OIDC token, but it can reach AWS STS.
This script assumes the shared hub role, signs an STS GetCallerIdentity request
with SigV4a (JFrog rejects plain SigV4) and sends the signed headers to JFrog's
/access/api/v1/aws/token endpoint. JFrog replays the request to STS, maps the
resulting role ARN to a JFrog user and returns a token.

Inputs come from the environment (set by action.yaml):
  JFROG_URL, ROLE_ARN, AWS_REGION_INPUT, EXPIRES_IN, GITHUB_REPOSITORY,
  GITHUB_RUN_ID, GITHUB_OUTPUT
"""

import json
import os
import sys
import urllib.error
import urllib.request

import boto3
from botocore.awsrequest import AWSRequest
from botocore.crt.auth import CrtSigV4AsymAuth

STS_URL = "https://sts.amazonaws.com/?Action=GetCallerIdentity&Version=2011-06-15"


def main() -> int:
    jfrog_url = os.environ["JFROG_URL"].rstrip("/")
    role_arn = os.environ["ROLE_ARN"]
    region = os.environ.get("AWS_REGION_INPUT") or "us-east-1"
    expires_in = int(os.environ.get("EXPIRES_IN") or "600")

    sts_client = boto3.client("sts", region_name=region)
    try:
        runner_arn = sts_client.get_caller_identity()["Arn"]
    except Exception as e:  # noqa: BLE001
        print(f"::error::Runner has no usable AWS credentials: {e}")
        print("Use a CodeBuild runner (runs-on: codebuild-<runner>-...).")
        return 1
    print(f"Runner identity: {runner_arn}")

    # The session name is what CloudTrail records, so it names the repo and run.
    session_name = (
        f"{os.environ.get('GITHUB_REPOSITORY', 'unknown').replace('/', '-')}"
        f"-{os.environ.get('GITHUB_RUN_ID', '0')}"
    )[:64]

    try:
        c = sts_client.assume_role(RoleArn=role_arn, RoleSessionName=session_name)[
            "Credentials"
        ]
    except Exception as e:  # noqa: BLE001 - surface any STS failure clearly
        print(f"::error::Could not assume {role_arn} from {runner_arn}: {e}")
        print(
            "The role's trust policy must allow this runner. On GHES this means "
            "a CodeBuild runner inside TRI's AWS org."
        )
        return 1

    creds = boto3.Session(
        c["AccessKeyId"], c["SecretAccessKey"], c["SessionToken"]
    ).get_credentials()

    sts_req = AWSRequest("GET", STS_URL)
    CrtSigV4AsymAuth(creds, "sts", "*").add_auth(sts_req)
    # Host names STS. JFrog sets it itself when it replays the request.
    headers = {k: v for k, v in sts_req.headers.items() if k.lower() != "host"}
    headers["Content-Type"] = "application/json"

    req = urllib.request.Request(
        f"{jfrog_url}/access/api/v1/aws/token",
        data=json.dumps({"expires_in": expires_in}).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as e:
        print(f"::error::JFrog AWS token exchange failed (HTTP {e.code}).")
        print(e.read().decode(errors="replace"))
        print(
            f"Check that JFrog has an AWS IAM role mapping for {role_arn} "
            "(platform_aws_iam_role in TRI-IE/jfrog-access)."
        )
        return 1

    token = body.get("access_token")
    username = body.get("username")
    if not token or not username:
        print("::error::JFrog response did not contain access_token/username.")
        return 1

    print(f"::add-mask::{token}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write(f"access_token={token}\nusername={username}\n")
    print(f"Got a JFrog token for user '{username}' (expires in {expires_in}s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
