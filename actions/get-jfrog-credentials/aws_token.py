"""Get a short-lived JFrog access token for an AWS IAM role.

Assumes the role with the job's AWS credentials, signs an STS GetCallerIdentity
request as the role (SigV4a) and sends the signed request to JFrog. JFrog replays
it to STS, maps the role to its JFrog user and returns an access token.
The token and the JFrog user name are written to the step outputs, the token also
to JF_ACCESS_TOKEN.
"""

import json
import os
import sys
import urllib.error
import urllib.request

import boto3
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from botocore.crt.auth import CrtSigV4AsymAuth
from botocore.exceptions import BotoCoreError, ClientError

STS_URL = "https://sts.amazonaws.com/?Action=GetCallerIdentity&Version=2011-06-15"
# Seconds. The same as the default of the github.com OIDC mappings.
EXPIRES_IN = 600


def main() -> int:
    role_arn = os.environ["ROLE_ARN"]
    jfrog_url = os.environ["JFROG_URL"].rstrip("/")
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    # CloudTrail records the session name, so it names the repository and the run.
    session_name = f"{os.environ['GITHUB_REPOSITORY'].replace('/', '-')}-{os.environ['GITHUB_RUN_ID']}"[:64]

    sts = boto3.client("sts", region_name=region)
    try:
        role = sts.assume_role(RoleArn=role_arn, RoleSessionName=session_name)["Credentials"]
    except (BotoCoreError, ClientError) as err:
        print(f"::error::Could not assume {role_arn} with the job's AWS credentials: {err}")
        return 1

    # JFrog only accepts SigV4a, which needs awscrt. The region set "*" signs for every region.
    signed = AWSRequest(method="GET", url=STS_URL)
    CrtSigV4AsymAuth(
        Credentials(role["AccessKeyId"], role["SecretAccessKey"], role["SessionToken"]), "sts", "*"
    ).add_auth(signed)
    # The signed Host header names STS; JFrog sets it again when it replays the request.
    headers = {name: value for name, value in signed.headers.items() if name.lower() != "host"}
    headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        f"{jfrog_url}/access/api/v1/aws/token",
        data=json.dumps({"expires_in": EXPIRES_IN}).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.load(response)
    except urllib.error.HTTPError as err:
        print(f"::error::JFrog refused the token request for {role_arn} (HTTP {err.code}).")
        print(err.read().decode(errors="replace"))
        print("JFrog needs a user mapped to this role: platform_aws_iam_role in TRI-IE/jfrog-access.")
        return 1
    except urllib.error.URLError as err:
        print(f"::error::Could not reach {jfrog_url}: {err.reason}")
        return 1

    token, username = body.get("access_token"), body.get("username")
    if not token or not username:
        print("::error::JFrog answered without an access token or user name.")
        return 1

    print(f"::add-mask::{token}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
        outputs.write(f"access_token={token}\nusername={username}\n")
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as env:
        env.write(f"JF_ACCESS_TOKEN={token}\n")
    print(f"Got a JFrog access token for {role_arn} as JFrog user {username}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
